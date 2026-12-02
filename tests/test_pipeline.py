"""The newsletter pipeline (routing -> trust -> extraction -> alerts) and price checks, on an in-memory DB."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from salebot.bot import admin
from salebot.models import (ApprovalStatus, Brand, BrandFollow, BrandStatus, PriceHistory, ProcessedEmail, SaleEvent,
                            SenderApproval, TrackedProduct, User)
from salebot.newsletters import imap_poller
from salebot.newsletters.extractor import ExtractionError, SaleInfo
from salebot.prices import checker

ADMIN = 999


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw.get("reply_markup")))

    def buttons_to(self, chat_id):
        return [[(b.text, b.url or b.callback_data) for row in m.inline_keyboard for b in row]
                for c, _, m in self.sent if c == chat_id and m]

    def texts_to(self, chat_id):
        return [t for c, t, _ in self.sent if c == chat_id]


class FakeExtractor:
    def __init__(self, result):
        self.result, self.calls = result, 0

    async def extract(self, **kw):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def auth(*domains):
    return "mx.google.com;\n       " + ";\n       ".join(f"dkim=pass header.i=@{d} header.b=x" for d in domains)


def email(mid="<1@zara>", sender="news@email.zara.com", to="hanacha.bot@gmail.com", signed=("zara.com",),
          name="ZARA", subject="SALE", html="<p>50% off</p>"):
    return imap_poller.RawEmail("1", mid, sender, subject, html, "", datetime.now(timezone.utc),
                                from_name=name, recipients=[to], auth_headers=[auth(*signed)] if signed else [])


SALE = SaleInfo(kind="sale", confirm_link_index=None, max_discount_pct=50, categories=["מעילים", "סריגים"], end_date=None,
                headline_he="סוף עונה")
NOT_SALE = SaleInfo(kind="newsletter", confirm_link_index=None, max_discount_pct=None, categories=[], end_date=None, headline_he="")


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    from salebot import config
    s = config.Settings(bot_email="hanacha.bot@gmail.com", admin_chat_id=ADMIN, _env_file=None)
    monkeypatch.setattr(config, "get_settings", lambda: s)
    for mod in (imap_poller, admin):
        monkeypatch.setattr(mod, "get_settings", lambda: s)
    return s


async def _setup_followers(db, brand_name="Zara"):
    async with db.session() as s:
        brand = await s.scalar(select(Brand).where(Brand.name == brand_name))
        s.add_all([User(chat_id=1), User(chat_id=2), User(chat_id=3, active=False)])
        s.add_all([BrandFollow(chat_id=1, brand_id=brand.id), BrandFollow(chat_id=3, brand_id=brand.id)])
        await s.commit()
        return brand.id


async def _brand(db, name):
    async with db.session() as s:
        return await s.scalar(select(Brand).where(Brand.name == name))


async def _add_gucci(db):
    async with db.session() as s:
        s.add(Brand(name="GUCCI", name_he="גוצ'י", aliases=["גוצ'י", "gucci"], website_domain="gucci.com",
                    email_tag="gucci", requested_by=1))
        s.add(User(chat_id=7))
        await s.commit()
        gucci = await s.scalar(select(Brand).where(Brand.name == "GUCCI"))
        s.add(BrandFollow(chat_id=7, brand_id=gucci.id))
        await s.commit()
        return gucci.id


# ---------- seeding ----------

async def test_seed_brands(memdb):
    async with memdb.session() as s:
        brands = {b.name: b for b in (await s.scalars(select(Brand))).all()}
    assert set(brands) == {"Zara", "Terminal X"}
    assert (brands["Zara"].website_domain, brands["Zara"].email_tag) == ("zara.com", "zara")
    assert (brands["Terminal X"].website_domain, brands["Terminal X"].email_tag) == ("terminalx.com", "terminalx")
    assert all(b.status is BrandStatus.WAITING and b.requested_by is None for b in brands.values())


async def test_seed_is_idempotent_and_keeps_user_data(memdb):
    async with memdb.session() as s:
        zara = await s.scalar(select(Brand).where(Brand.website_domain == "zara.com"))
        zara.aliases = zara.aliases + ["זארע"]
        zara.status = BrandStatus.ACTIVE
        zara.trusted_sender_domains = ["zara.net"]
        s.add(Brand(name="Gucci", name_he="גוצ'י", aliases=["gucci"], website_domain="gucci.com",
                    email_tag="gucci", requested_by=5))
        await s.commit()
    await memdb.seed_brands()
    async with memdb.session() as s:
        assert await s.scalar(select(func.count()).select_from(Brand)) == 3
        zara = await s.scalar(select(Brand).where(Brand.website_domain == "zara.com"))
    assert "זארע" in zara.aliases and zara.status is BrandStatus.ACTIVE and zara.trusted_sender_domains == ["zara.net"]


# ---------- newsletters ----------

async def test_sale_from_own_domain_alerts_active_followers_once(memdb):
    await _setup_followers(memdb)
    bot, ex = FakeBot(), FakeExtractor(SALE)
    ctx = SimpleNamespace(bot=bot)
    assert await imap_poller.handle_email(ctx, ex, email()) == ("processed", True)
    assert bot.texts_to(1) == [imap_poller.texts.BRAND_ACTIVE.format(brand="זארה"),
                               "🔥 <b>זארה – עד 50% הנחה</b> על מעילים וסריגים"]
    assert bot.texts_to(3) == []
    assert (await _brand(memdb, "Zara")).trusted_sender_domains == ["zara.com"]

    # same email again -> idempotent; another email about the same sale -> deduped
    assert await imap_poller.handle_email(ctx, ex, email()) == ("duplicate", True)
    await imap_poller.handle_email(ctx, ex, email(mid="<2@zara>"))
    assert len(bot.texts_to(1)) == 2  # the activation notice and one sale alert, nothing more
    async with memdb.session() as s:
        assert await s.scalar(select(func.count()).select_from(SaleEvent)) == 1


async def test_unrelated_newsletter_is_skipped_without_calling_the_model(memdb):
    ex = FakeExtractor(SALE)
    result = await imap_poller.handle_email(SimpleNamespace(bot=FakeBot()), ex,
                                            email(sender="deals@ski-shop.co.il", name="Ski Shop",
                                                  subject="80% off", signed=("ski-shop.co.il",)))
    assert result == ("skipped", True) and ex.calls == 0
    async with memdb.session() as s:
        row = await s.get(ProcessedEmail, "<1@zara>")
    assert row.summary.startswith("skipped: unknown sender")


async def test_unsigned_email_never_alerts(memdb):
    await _setup_followers(memdb)
    bot, ex = FakeBot(), FakeExtractor(SALE)
    result = await imap_poller.handle_email(SimpleNamespace(bot=bot), ex,
                                            email(to="hanacha.bot+zara@gmail.com", signed=()))
    assert result == ("skipped", True) and ex.calls == 0 and bot.sent == []


async def test_new_sender_waits_for_admin_then_approval_releases_it(memdb):
    gucci_id = await _add_gucci(memdb)
    bot, ex = FakeBot(), FakeExtractor(SALE)
    ctx = SimpleNamespace(bot=bot)
    em = email(mid="<g1>", sender="gucci@esp-mailer.com", to="hanacha.bot+gucci@gmail.com",
               signed=("esp-mailer.com",), name="GUCCI", subject="Holiday sale")

    assert await imap_poller.handle_email(ctx, ex, em) == ("asked admin", False)
    question = bot.texts_to(ADMIN)
    assert len(question) == 1 and "esp-mailer.com" in question[0] and "Holiday sale" in question[0]
    assert ex.calls == 0 and bot.texts_to(7) == []

    # next poll: still waiting, the admin isn't asked twice
    assert await imap_poller.handle_email(ctx, ex, em) == ("waiting for admin", False)
    assert len(bot.texts_to(ADMIN)) == 1

    async with memdb.session() as s:
        approval = await s.scalar(select(SenderApproval))
    reply = await admin.decide(approval.id, approve=True)
    assert "✅" in reply.text
    assert (await admin.decide(approval.id, approve=True)).text == admin.texts.ADMIN_ALREADY_DECIDED

    assert await imap_poller.handle_email(ctx, ex, em) == ("processed", True)
    assert bot.texts_to(7)[-1] == "🔥 <b>גוצ&#x27;י – עד 50% הנחה</b> על מעילים וסריגים"
    async with memdb.session() as s:
        assert (await s.get(Brand, gucci_id)).trusted_sender_domains == ["esp-mailer.com"]


async def test_rejected_sender_is_skipped(memdb):
    await _add_gucci(memdb)
    bot, ex = FakeBot(), FakeExtractor(SALE)
    em = email(mid="<g1>", sender="gucci@esp-mailer.com", to="hanacha.bot+gucci@gmail.com", signed=("esp-mailer.com",))
    await imap_poller.handle_email(SimpleNamespace(bot=bot), ex, em)
    async with memdb.session() as s:
        approval = await s.scalar(select(SenderApproval))
    assert "🚫" in (await admin.decide(approval.id, approve=False)).text
    assert await imap_poller.handle_email(SimpleNamespace(bot=bot), ex, em) == ("skipped", True)
    assert ex.calls == 0 and bot.texts_to(7) == []


async def test_admin_picks_another_brand(memdb):
    gucci_id = await _add_gucci(memdb)
    bot = FakeBot()
    em = email(mid="<x1>", sender="news@gucci-outlet.co.il", name="GUCCI outlet", signed=("gucci-outlet.co.il",))
    await imap_poller.handle_email(SimpleNamespace(bot=bot), FakeExtractor(SALE), em)
    async with memdb.session() as s:
        approval = await s.scalar(select(SenderApproval))
    assert approval.brand_id == gucci_id
    zara = await _brand(memdb, "Zara")
    options = await admin.pick_options(approval.id)
    assert any(data == f"ap:pick:{approval.id}:{zara.id}" for row in options.buttons for _, data in row)

    await admin.pick_brand(approval.id, zara.id)
    async with memdb.session() as s:
        rows = {(r.brand_id, r.status) for r in (await s.scalars(select(SenderApproval))).all()}
    assert rows == {(gucci_id, ApprovalStatus.REJECTED), (zara.id, ApprovalStatus.APPROVED)}
    assert "gucci-outlet.co.il" in (await _brand(memdb, "Zara")).trusted_sender_domains


async def test_no_admin_configured_still_records_pending(memdb, settings):
    settings.admin_chat_id = None
    await _add_gucci(memdb)
    bot = FakeBot()
    em = email(mid="<g1>", sender="gucci@esp-mailer.com", to="hanacha.bot+gucci@gmail.com", signed=("esp-mailer.com",))
    assert await imap_poller.handle_email(SimpleNamespace(bot=bot), FakeExtractor(SALE), em) == ("asked admin", False)
    assert bot.sent == []
    async with memdb.session() as s:
        assert (await s.scalar(select(SenderApproval))).status is ApprovalStatus.PENDING


async def test_non_sale_is_recorded_without_alert(memdb):
    await _setup_followers(memdb)
    bot = FakeBot()
    assert await imap_poller.handle_email(SimpleNamespace(bot=bot), FakeExtractor(NOT_SALE), email()) == \
        ("processed", True)
    assert bot.texts_to(1) == [imap_poller.texts.BRAND_ACTIVE.format(brand="זארה")]  # no sale alert


async def test_extraction_error_leaves_email_for_retry(memdb):
    assert await imap_poller.handle_email(SimpleNamespace(bot=FakeBot()), FakeExtractor(ExtractionError("x")),
                                          email()) == ("processed", False)
    async with memdb.session() as s:
        assert await s.get(ProcessedEmail, "<1@zara>") is None


# ---------- brand lifecycle ----------

CONFIRM_HTML = '<a href="https://zara.com/il">ZARA</a> <a href="https://click.mailjet.com/c?x=1">אשרו הרשמה</a>'


def info(kind, link=None):
    return SaleInfo(kind=kind, confirm_link_index=link, max_discount_pct=None, categories=[], end_date=None,
                    headline_he="")


async def test_first_newsletter_activates_brand_once(memdb):
    await _setup_followers(memdb)
    bot = FakeBot()
    ctx = SimpleNamespace(bot=bot)
    await imap_poller.handle_email(ctx, FakeExtractor(info("newsletter")), email(mid="<n1>"))
    zara = await _brand(memdb, "Zara")
    assert zara.status is BrandStatus.ACTIVE and zara.first_email_at is not None
    assert bot.texts_to(1) == [imap_poller.texts.BRAND_ACTIVE.format(brand="זארה")]
    await imap_poller.handle_email(ctx, FakeExtractor(info("newsletter")), email(mid="<n2>"))
    assert len(bot.texts_to(1)) == 1  # told once


async def test_welcome_email_activates_without_sale_alert(memdb):
    await _setup_followers(memdb)
    bot = FakeBot()
    welcome = info("welcome").model_copy(update={"max_discount_pct": 10})
    await imap_poller.handle_email(SimpleNamespace(bot=bot), FakeExtractor(welcome), email())
    assert (await _brand(memdb, "Zara")).status is BrandStatus.ACTIVE
    assert bot.texts_to(1) == [imap_poller.texts.BRAND_ACTIVE.format(brand="זארה")]


@pytest.mark.parametrize("kind", ["confirmation", "other"])
async def test_confirmation_and_other_dont_activate(memdb, kind):
    await imap_poller.handle_email(SimpleNamespace(bot=FakeBot()), FakeExtractor(info(kind)), email())
    assert (await _brand(memdb, "Zara")).status is BrandStatus.WAITING


async def test_confirmation_goes_to_the_requester_as_a_link_button(memdb):
    gucci_id = await _add_gucci(memdb)  # requested_by=1
    async with memdb.session() as s:
        (await s.get(Brand, gucci_id)).trusted_sender_domains = ["gucci.com"]
        await s.commit()
    bot = FakeBot()
    em = email(sender="news@gucci.com", to="hanacha.bot+gucci@gmail.com", signed=("gucci.com",), html=CONFIRM_HTML,
               subject="Please confirm")
    assert await imap_poller.handle_email(SimpleNamespace(bot=bot), FakeExtractor(info("confirmation", 1)), em) == \
        ("processed", True)
    assert len(bot.texts_to(1)) == 1 and "click.mailjet.com" in bot.texts_to(1)[0]
    assert bot.buttons_to(1) == [[(imap_poller.texts.BTN_CONFIRM, "https://click.mailjet.com/c?x=1")]]
    assert bot.texts_to(ADMIN) == []


async def test_seed_brand_confirmation_goes_to_admin(memdb):
    bot = FakeBot()
    em = email(html=CONFIRM_HTML)
    await imap_poller.handle_email(SimpleNamespace(bot=bot), FakeExtractor(info("confirmation", 1)), em)
    assert bot.buttons_to(ADMIN) == [[(imap_poller.texts.BTN_CONFIRM, "https://click.mailjet.com/c?x=1")]]


async def test_confirmation_without_link_tells_admin_to_check_inbox(memdb):
    await _add_gucci(memdb)
    bot = FakeBot()
    em = email(sender="news@gucci.com", to="hanacha.bot+gucci@gmail.com", signed=("gucci.com",),
               subject="Confirm please")
    await imap_poller.handle_email(SimpleNamespace(bot=bot), FakeExtractor(info("confirmation")), em)
    assert bot.texts_to(1) == []
    assert "hanacha.bot@gmail.com" in bot.texts_to(ADMIN)[0] and "Confirm please" in bot.texts_to(ADMIN)[0]


# ---------- prices ----------

def test_is_drop():
    assert checker.is_drop(399, 249, 1.0)
    assert not checker.is_drop(399, 399, 1.0)
    assert not checker.is_drop(399, 400, 1.0)
    assert not checker.is_drop(100, 99.5, 1.0)  # 0.5% is noise


async def _add_product(db, price=399.0):
    async with db.session() as s:
        s.add(User(chat_id=10))
        p = TrackedProduct(chat_id=10, url="https://shop.example/coat", title="מעיל", initial_price=price,
                           last_price=price, lowest_price=price)
        s.add(p)
        await s.commit()
        return p.id


async def test_check_one_price_drop(memdb, monkeypatch, fixture_text):
    pid = await _add_product(memdb, 499.0)

    async def fake_fetch(client, url):
        return fixture_text("product_jsonld.html")  # ₪399
    monkeypatch.setattr(checker, "fetch_html", fake_fetch)
    bot = FakeBot()
    await checker.check_one(SimpleNamespace(bot=bot), None, pid)
    assert bot.texts_to(10) == ["📉 <b>מעיל ירד מ־₪499 ל־₪399</b>\nhttps://shop.example/coat"]
    async with memdb.session() as s:
        p = await s.get(TrackedProduct, pid)
        assert p.last_price == 399 and p.lowest_price == 399
        assert await s.scalar(select(func.count()).select_from(PriceHistory)) == 1


async def test_check_one_failures_deactivate(memdb, monkeypatch, fixture_text):
    pid = await _add_product(memdb)

    async def fake_fetch(client, url):
        return fixture_text("product_none.html")
    monkeypatch.setattr(checker, "fetch_html", fake_fetch)
    bot = FakeBot()
    for _ in range(5):
        await checker.check_one(SimpleNamespace(bot=bot), None, pid)
    async with memdb.session() as s:
        assert not (await s.get(TrackedProduct, pid)).active
    assert len(bot.sent) == 1 and "הפסקתי לעקוב" in bot.sent[0][1]
