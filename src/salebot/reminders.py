"""Daily nudges for brands whose newsletter hasn't arrived.

- After 14 days: whoever added the brand (the admin for starting brands) gets the sign-up address again.
- After 30 days: every follower is told the brand is still waiting. It stays in their list.
Each reminder is sent once per brand. If both are due (the bot was off), only the 30-day one is sent.
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from telegram.ext import ContextTypes

from . import db, notify
from .bot import texts
from .config import get_settings
from .domains import brand_address
from .models import Brand, BrandFollow, BrandReminder, BrandStatus, User, utcnow

log = logging.getLogger(__name__)

FIRST_REMINDER = timedelta(days=14)
FOLLOWERS_NOTICE = timedelta(days=30)


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


async def send_reminders(context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = get_settings()
    now = utcnow()
    async with db.session() as s:
        brands = (await s.scalars(select(Brand).where(Brand.status == BrandStatus.WAITING))).all()
        sent = {(r.brand_id, r.kind) for r in (await s.scalars(select(BrandReminder))).all()}

    for brand in brands:
        age = now - _aware(brand.requested_at)
        due = None
        if age >= FOLLOWERS_NOTICE and (brand.id, "day30") not in sent:
            due = "day30"
        elif age >= FIRST_REMINDER and (brand.id, "day14") not in sent and (brand.id, "day30") not in sent:
            due = "day14"
        if due is None:
            continue

        name = texts.escape(brand.name_he)
        if due == "day14":
            to = brand.requested_by or settings.admin_chat_id
            if not to:
                continue  # starting brand and no ADMIN_CHAT_ID yet: send it once the admin is set
            address = texts.escape(brand_address(settings.signup_email, brand.email_tag))
            await notify.send(context.bot, to, texts.REMINDER_14.format(brand=name, address=address),
                              [[(texts.BTN_PLUS_REJECTED, f"plain:{brand.id}")]])
        else:
            async with db.session() as s:
                chat_ids = (await s.scalars(
                    select(BrandFollow.chat_id).join(User, User.chat_id == BrandFollow.chat_id)
                    .where(BrandFollow.brand_id == brand.id, User.active.is_(True)))).all()
            for chat_id in chat_ids:
                await notify.send(context.bot, chat_id, texts.REMINDER_30.format(brand=name))

        async with db.session() as s:
            s.add(BrandReminder(brand_id=brand.id, kind=due))
            await s.commit()
        log.info("sent %s reminder for %s", due, brand.name)
