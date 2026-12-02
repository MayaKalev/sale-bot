from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from salebot import config, reminders
from salebot.bot import texts
from salebot.models import Brand, BrandFollow, BrandStatus, User, utcnow

ADMIN = 999


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text))

    def to(self, chat_id):
        return [t for c, t in self.sent if c == chat_id]


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    s = config.Settings(bot_email="hanacha.bot@gmail.com", admin_chat_id=ADMIN, _env_file=None)
    monkeypatch.setattr(reminders, "get_settings", lambda: s)
    return s


async def add_brand(db, days_old, requested_by=5, status=BrandStatus.WAITING, followers=(5, 6)):
    async with db.session() as s:
        for chat_id in {*followers, *( [requested_by] if requested_by else [])}:
            if await s.get(User, chat_id) is None:
                s.add(User(chat_id=chat_id))
        b = Brand(name="GUCCI", name_he="גוצ'י", aliases=[], website_domain="gucci.com", email_tag="gucci",
                  requested_by=requested_by, status=status, requested_at=utcnow() - timedelta(days=days_old))
        s.add(b)
        await s.flush()
        for chat_id in followers:
            s.add(BrandFollow(chat_id=chat_id, brand_id=b.id))
        await s.commit()
        return b.id


async def run(bot):
    await reminders.send_reminders(SimpleNamespace(bot=bot))


async def _age_seeds(db, days):
    async with db.session() as s:
        for b in (await s.scalars(select(Brand))).all():
            b.requested_at = utcnow() - timedelta(days=days)
        await s.commit()


async def test_nothing_before_two_weeks(memdb):
    await add_brand(memdb, days_old=13)
    bot = FakeBot()
    await run(bot)
    assert bot.sent == []


async def test_two_week_reminder_goes_to_requester_once(memdb):
    await add_brand(memdb, days_old=15)
    bot = FakeBot()
    await run(bot)
    assert bot.to(5) == [texts.REMINDER_14.format(brand="גוצ&#x27;י", address="hanacha.bot+gucci@gmail.com")]
    assert bot.to(6) == []
    await run(bot)
    assert len(bot.sent) == 1


async def test_thirty_days_tells_all_followers_once(memdb):
    await add_brand(memdb, days_old=15)
    bot = FakeBot()
    await run(bot)  # day 14 reminder
    async with memdb.session() as s:
        (await s.scalar(select(Brand).where(Brand.name == "GUCCI"))).requested_at = utcnow() - timedelta(days=31)
        await s.commit()
    await run(bot)
    await run(bot)
    notice = texts.REMINDER_30.format(brand="גוצ&#x27;י")
    assert bot.to(5).count(notice) == 1 and bot.to(6) == [notice]


async def test_only_thirty_day_notice_when_both_are_due(memdb):
    await add_brand(memdb, days_old=40)
    bot = FakeBot()
    await run(bot)
    await run(bot)
    notice = texts.REMINDER_30.format(brand="גוצ&#x27;י")
    assert bot.to(5) == [notice] and bot.to(6) == [notice]


async def test_active_brand_gets_no_reminders(memdb):
    await add_brand(memdb, days_old=40, status=BrandStatus.ACTIVE)
    bot = FakeBot()
    await run(bot)
    assert bot.sent == []


async def test_starting_brands_remind_the_admin(memdb):
    await _age_seeds(memdb, days=15)
    bot = FakeBot()
    await run(bot)
    assert len(bot.to(ADMIN)) == 2  # Zara and Terminal X
    assert any("hanacha.bot+zara@gmail.com" in t for t in bot.to(ADMIN))


async def test_reminder_waits_until_admin_is_set(memdb, settings):
    settings.admin_chat_id = None
    await _age_seeds(memdb, days=15)
    bot = FakeBot()
    await run(bot)
    assert bot.sent == []
    settings.admin_chat_id = ADMIN
    await run(bot)
    await run(bot)
    assert len(bot.to(ADMIN)) == 2  # sent once the admin exists, and only once


async def test_inactive_followers_are_skipped(memdb):
    bid = await add_brand(memdb, days_old=31)
    async with memdb.session() as s:
        (await s.get(User, 6)).active = False
        await s.commit()
    bot = FakeBot()
    await run(bot)
    assert bot.to(6) == [] and len(bot.to(5)) == 1 and bid
