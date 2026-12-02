"""The follow conversation, end to end against an in-memory database."""
from datetime import timedelta
from html import escape

import pytest
from sqlalchemy import select

from salebot.bot import flow, texts
from salebot.config import Settings
from salebot.models import Brand, BrandFollow, BrandStatus, User, utcnow
from salebot.sites import SiteInfo

CFG = Settings(bot_email="hanacha.bot@gmail.com", _env_file=None)
CHAT = 42


class Sites:
    """Fake site check: every domain exists unless listed as down."""

    def __init__(self, names=None, down=()):
        self.names, self.down, self.calls = names or {}, set(down), []

    async def __call__(self, domain):
        self.calls.append(domain)
        return None if domain in self.down else SiteInfo(domain, self.names.get(domain))


@pytest.fixture
async def user(memdb):
    async with memdb.session() as s:
        s.add(User(chat_id=CHAT))
        await s.commit()
    return CHAT


async def brand_by_domain(db, domain):
    async with db.session() as s:
        return await s.scalar(select(Brand).where(Brand.website_domain == domain))


async def followed(db):
    async with db.session() as s:
        return sorted((await s.scalars(select(Brand.name).join(BrandFollow, BrandFollow.brand_id == Brand.id)
                                       .where(BrandFollow.chat_id == CHAT))).all())


def text_of(replies):
    return "\n".join(r.text for r in replies)


async def test_known_waiting_brand_is_followed_with_signup_address(memdb, user):
    state = {}
    replies = await flow.follow_text(CHAT, "זארה", state, CFG)
    assert await followed(memdb) == ["Zara"]
    assert "hanacha.bot+zara@gmail.com" in text_of(replies) and "⏳" in text_of(replies)
    assert not flow.has_pending(state)

    again = await flow.follow_text(CHAT, "זארה", state, CFG)
    assert text_of(again) == texts.ALREADY_FOLLOWING.format(brands="<b>זארה</b>")


async def test_active_brand_has_no_waiting_note(memdb, user):
    async with memdb.session() as s:
        (await s.scalar(select(Brand).where(Brand.name == "Zara"))).status = BrandStatus.ACTIVE
        await s.commit()
    replies = await flow.follow_text(CHAT, "זארה", {}, CFG)
    assert "⏳" not in text_of(replies)


async def test_typo_yes_follows_and_learns_alias(memdb, user):
    state = {}
    replies = await flow.follow_text(CHAT, "זארהה", state, CFG)
    assert replies[-1].text == texts.DID_YOU_MEAN.format(name="זארה")
    assert replies[-1].buttons == [[(texts.BTN_YES, "dym:yes"), (texts.BTN_NO_OTHER, "dym:no")]]
    await flow.answer_suggestion(CHAT, True, state, CFG)
    assert await followed(memdb) == ["Zara"]
    assert "זארהה" in (await brand_by_domain(memdb, "zara.com")).aliases
    assert not flow.has_pending(state)


async def test_typo_no_asks_for_website(memdb, user):
    state = {}
    await flow.follow_text(CHAT, "זארהה", state, CFG)
    replies = await flow.answer_suggestion(CHAT, False, state, CFG)
    assert replies[-1].text == texts.ASK_WEBSITE.format(name="זארהה")
    assert flow.awaiting_website(state)
    assert await followed(memdb) == []


async def test_stale_suggestion_button_does_nothing(memdb, user):
    assert await flow.answer_suggestion(CHAT, True, {}, CFG) == []


async def test_new_brand_full_flow(memdb, user):
    state, sites = {}, Sites(names={"gucci.com": "GUCCI"})
    replies = await flow.follow_text(CHAT, "גוצ׳י", state, CFG)
    assert replies[-1].text == texts.ASK_WEBSITE.format(name=escape("גוצ'י"))

    assert (await flow.answer_website(CHAT, "לא יודעת", state, CFG, sites))[0].text == texts.BAD_WEBSITE
    assert flow.awaiting_website(state) and sites.calls == []

    replies = await flow.answer_website(CHAT, "https://www.gucci.com/il/he/st/women", state, CFG, sites)
    brand = await brand_by_domain(memdb, "gucci.com")
    assert (brand.name, brand.name_he, brand.email_tag) == ("GUCCI", "גוצ'י", "gucci")
    assert brand.status is BrandStatus.WAITING and brand.requested_by == CHAT
    assert "GUCCI" in brand.aliases and "גוצ'י" in brand.aliases
    assert await followed(memdb) == ["GUCCI"]
    assert "hanacha.bot+gucci@gmail.com" in replies[0].text
    assert replies[0].buttons == [[(texts.BTN_PLUS_REJECTED, f"plain:{brand.id}")]]
    assert not flow.has_pending(state)

    # the next person who types the Hebrew name gets it straight away
    other = {}
    await flow.follow_text(CHAT + 1, "גוצי", other, CFG)
    assert not flow.has_pending(other)


async def test_latin_name_uses_site_name_for_display(memdb, user):
    state = {}
    await flow.follow_text(CHAT, "massimo dutti", state, CFG)
    await flow.answer_website(CHAT, "massimodutti.com", state, CFG, Sites(names={"massimodutti.com": "Massimo Dutti"}))
    brand = await brand_by_domain(memdb, "massimodutti.com")
    assert brand.name_he == "Massimo Dutti" and "massimo dutti" in [a.lower() for a in brand.aliases]


async def test_website_of_existing_brand_becomes_alias(memdb, user):
    state = {}
    await flow.follow_text(CHAT, "אינדיטקס", state, CFG)
    replies = await flow.answer_website(CHAT, "www.zara.com", state, CFG, Sites())
    assert texts.DOMAIN_KNOWN.format(domain="zara.com", name="זארה", typed="אינדיטקס") == replies[0].text
    assert await followed(memdb) == ["Zara"]
    async with memdb.session() as s:
        assert len((await s.scalars(select(Brand))).all()) == 2  # no duplicate
    assert "אינדיטקס" in (await brand_by_domain(memdb, "zara.com")).aliases


async def test_unreachable_site_keeps_asking(memdb, user):
    state = {}
    await flow.follow_text(CHAT, "גוצי", state, CFG)
    replies = await flow.answer_website(CHAT, "guci.com", state, CFG, Sites(down={"guci.com"}))
    assert replies[0].text == texts.SITE_UNREACHABLE.format(domain="guci.com")
    assert flow.awaiting_website(state) and await brand_by_domain(memdb, "guci.com") is None


async def test_several_names_are_handled_one_at_a_time(memdb, user):
    state, sites = {}, Sites()
    replies = await flow.follow_text(CHAT, "זארה, גוצ'י ופראדה", state, CFG)
    assert await followed(memdb) == ["Zara"]
    assert replies[-1].text == texts.ASK_WEBSITE.format(name=escape("גוצ'י"))
    replies = await flow.answer_website(CHAT, "gucci.com", state, CFG, sites)
    assert replies[-1].text == texts.ASK_WEBSITE.format(name="פראדה")
    await flow.answer_website(CHAT, "prada.com", state, CFG, sites)
    assert len(await followed(memdb)) == 3 and not flow.has_pending(state)


async def test_new_request_replaces_unfinished_one(memdb, user):
    state = {}
    await flow.follow_text(CHAT, "גוצי", state, CFG)
    await flow.follow_text(CHAT, "זארה", state, CFG)
    assert not flow.has_pending(state)


async def test_cancel(memdb, user):
    state = {}
    await flow.follow_text(CHAT, "גוצי ופראדה", state, CFG)
    assert flow.has_pending(state)
    flow.cancel(state)
    assert not flow.has_pending(state)


async def test_daily_limit(memdb, user):
    async with memdb.session() as s:
        for i in range(flow.NEW_BRANDS_PER_DAY):
            s.add(Brand(name=f"b{i}", name_he=f"b{i}", aliases=[], website_domain=f"b{i}.com", email_tag=f"b{i}",
                        requested_by=CHAT))
        s.add(Brand(name="old", name_he="old", aliases=[], website_domain="old.com", email_tag="old",
                    requested_by=CHAT, requested_at=utcnow() - timedelta(days=2)))
        await s.commit()
    state = {}
    replies = await flow.follow_text(CHAT, "גוצי", state, CFG)
    assert replies[-1].text == texts.DAILY_LIMIT.format(limit=flow.NEW_BRANDS_PER_DAY)
    assert not flow.has_pending(state)
    # other users aren't affected
    assert (await flow.follow_text(CHAT + 1, "גוצי", {}, CFG))[-1].text.startswith("אני עוד לא מכיר")


async def test_plain_address(memdb, user):
    zara = await brand_by_domain(memdb, "zara.com")
    replies = await flow.plain_address(zara.id, CFG)
    assert "<code>hanacha.bot@gmail.com</code>" in replies[0].text
    assert await flow.plain_address(9999, CFG) == []


async def test_list_shows_status_and_address(memdb, user):
    async with memdb.session() as s:
        (await s.scalar(select(Brand).where(Brand.name == "Zara"))).status = BrandStatus.ACTIVE
        await s.commit()
    await flow.follow_text(CHAT, "זארה וטרמינל איקס", {}, CFG)
    reply = await flow.build_list(CHAT, CFG)
    assert "✅ זארה" in reply.text
    assert "⏳ טרמינל איקס – מחכה לניוזלטר (<code>hanacha.bot+terminalx@gmail.com</code>)" in reply.text
    assert [label for label, _ in reply.buttons[0]] == ["❌ זארה", "❌ טרמינל איקס"]


async def test_empty_list(memdb, user):
    assert (await flow.build_list(CHAT, CFG)).text == texts.LIST_EMPTY
