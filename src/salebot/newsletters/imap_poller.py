"""Poll the newsletter inbox, route each email to a brand, extract sales from trusted senders, alert followers."""
import asyncio
import hashlib
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from imap_tools import AND, MailBox
from sqlalchemy import select
from telegram.ext import ContextTypes

from .. import db, notify
from ..bot import admin, texts
from ..config import get_settings
from ..models import (ApprovalStatus, Brand, BrandFollow, BrandStatus, ProcessedEmail, SaleEvent, SenderApproval,
                      User, utcnow)
from .extractor import (GENUINE_KINDS, ExtractionError, Extractor, Refused, SaleInfo, email_to_text, extract_links,
                        parse_end_date)
from .routing import Action, ApprovalState, EmailMeta, Route, recipients_of, route_email

log = logging.getLogger(__name__)

SALE_DEDUPE_WINDOW = timedelta(days=3)
FETCH_LIMIT = 50


@dataclass
class RawEmail:
    uid: str
    message_id: str
    sender: str
    subject: str
    html: str
    text: str
    received: datetime
    from_name: str = ""
    recipients: list[str] = field(default_factory=list)   # Delivered-To first, then To/Cc
    auth_headers: list[str] = field(default_factory=list)  # Authentication-Results, top first

    def meta(self) -> EmailMeta:
        return EmailMeta(self.sender, self.from_name, self.subject, self.recipients, self.auth_headers)


def _fetch_unseen(host: str, user: str, password: str) -> list[RawEmail]:
    out: list[RawEmail] = []
    with MailBox(host).login(user, password) as mb:
        for msg in mb.fetch(AND(seen=False), mark_seen=False, limit=FETCH_LIMIT, bulk=True):
            mid = (msg.headers.get("message-id") or ("",))[0].strip()
            if not mid:
                mid = "sha1:" + hashlib.sha1(f"{msg.from_}|{msg.subject}|{msg.date}".encode()).hexdigest()
            out.append(RawEmail(
                uid=msg.uid, message_id=mid, sender=msg.from_, subject=msg.subject, html=msg.html, text=msg.text,
                received=msg.date if msg.date.tzinfo else msg.date.replace(tzinfo=timezone.utc),
                from_name=msg.from_values.name if msg.from_values else "",
                recipients=recipients_of(msg.headers.get("delivered-to", ()), msg.to, msg.cc),
                auth_headers=list(msg.headers.get("authentication-results", ())),
            ))
    return out


def _mark_seen(host: str, user: str, password: str, uids: list[str]) -> None:
    if not uids:
        return
    with MailBox(host).login(user, password) as mb:
        mb.flag(uids, "\\Seen", True)


async def poll_newsletters(context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = get_settings()
    extractor: Extractor = context.bot_data["extractor"]
    try:
        emails = await asyncio.to_thread(_fetch_unseen, settings.imap_host, settings.imap_user, settings.imap_password)
    except Exception:
        log.exception("IMAP fetch failed")
        return

    done: list[str] = []
    counts: dict[str, int] = {}
    for em in emails:
        try:
            action, finished = await handle_email(context, extractor, em)
            counts[action] = counts.get(action, 0) + 1
            if finished:
                done.append(em.uid)
        except Exception:
            log.exception("handling email %s failed", em.message_id)
    if emails:
        log.info("newsletters: %d fetched, %s; %d marked seen", len(emails), counts, len(done))
    try:
        await asyncio.to_thread(_mark_seen, settings.imap_host, settings.imap_user, settings.imap_password, done)
    except Exception:
        log.exception("IMAP mark-seen failed")


async def _approval_state() -> ApprovalState:
    async with db.session() as s:
        rows = (await s.scalars(select(SenderApproval))).all()
    state = ApprovalState()
    for r in rows:
        if r.status is ApprovalStatus.PENDING:
            state.pending.add((r.sender_domain, r.brand_id))
        elif r.status is ApprovalStatus.REJECTED:
            state.rejected.add((r.sender_domain, r.brand_id))
    return state


async def _record(em: RawEmail, *, is_sale: bool, brand_id: int | None, summary: str) -> None:
    async with db.session() as s:
        s.add(ProcessedEmail(message_id=em.message_id, is_sale=is_sale, brand_id=brand_id, summary=summary))
        await s.commit()


async def handle_email(context, extractor: Extractor, em: RawEmail) -> tuple[str, bool]:
    """Returns (what happened, whether the email is finished with and can be marked seen)."""
    async with db.session() as s:
        if await s.get(ProcessedEmail, em.message_id):
            return "duplicate", True
        brands = (await s.scalars(select(Brand))).all()

    route = route_email(em.meta(), brands, await _approval_state(), get_settings().signup_email)
    brand_id = route.brand.id if route.brand else None

    if route.action is Action.SKIP:
        log.info("skip %s from %s: %s", em.message_id, em.sender, route.reason)
        await _record(em, is_sale=False, brand_id=brand_id, summary=f"skipped: {route.reason}")
        return "skipped", True
    if route.action is Action.WAIT:
        return "waiting for admin", False
    if route.action is Action.ASK_ADMIN:
        log.info("asking admin about %s for %s", route.sender_domain, route.brand.name)
        await admin.request_approval(context.bot, route.brand, route.sender_domain, em.sender, em.subject)
        return "asked admin", False

    if route.newly_trusted:
        await _trust_sender(route)
    finished = await process_email(context, extractor, em, route.brand)
    return "processed", finished


async def _trust_sender(route: Route) -> None:
    async with db.session() as s:
        brand = await s.get(Brand, route.brand.id)
        if route.sender_domain not in (brand.trusted_sender_domains or []):
            brand.trusted_sender_domains = [*(brand.trusted_sender_domains or []), route.sender_domain]
            await s.commit()
            log.info("trusting %s for %s (brand's own domain)", route.sender_domain, brand.name)


async def process_email(context, extractor: Extractor, em: RawEmail, brand: Brand) -> bool:
    """Read a trusted email with the model and act on its kind. False means retry on the next run."""
    links = extract_links(em.html)
    try:
        info = await extractor.extract(sender=em.sender, subject=em.subject, body=email_to_text(em.html, em.text),
                                       received=em.received.date(), brand=brand.name, links=links)
    except Refused as e:
        log.warning("model refused email %s: %s", em.message_id, e)
        await _record(em, is_sale=False, brand_id=brand.id, summary="refused")
        return True
    except ExtractionError as e:
        log.warning("extraction failed for %s, will retry: %s", em.message_id, e)
        return False

    end = parse_end_date(info.end_date)
    is_new_sale = False
    async with db.session() as s:
        s.add(ProcessedEmail(message_id=em.message_id, is_sale=info.is_sale, brand_id=brand.id,
                             summary=info.model_dump_json()))
        if info.is_sale:
            is_new_sale = not await _recent_duplicate(s, brand.id, info.max_discount_pct)
            if is_new_sale:
                s.add(SaleEvent(brand_id=brand.id, discount_max=info.max_discount_pct, categories=info.categories,
                                ends_at=end, email_message_id=em.message_id))
        await s.commit()

    if info.kind in GENUINE_KINDS:
        await _activate(context, brand.id)
    elif info.kind == "confirmation":
        await _relay_confirmation(context, brand.id, info, links, em)
    if is_new_sale:
        await fan_out(context, brand, info.max_discount_pct, info.headline_he, info.categories, end)
    return True


async def _followers(brand_id: int) -> list[int]:
    async with db.session() as s:
        return list((await s.scalars(
            select(BrandFollow.chat_id).join(User, User.chat_id == BrandFollow.chat_id)
            .where(BrandFollow.brand_id == brand_id, User.active.is_(True))
        )).all())


async def _activate(context, brand_id: int) -> None:
    """The first genuine newsletter: the brand becomes active and its followers are told, once."""
    async with db.session() as s:
        brand = await s.get(Brand, brand_id)
        if brand.status is BrandStatus.ACTIVE:
            return
        brand.status = BrandStatus.ACTIVE
        brand.first_email_at = utcnow()
        await s.commit()
    log.info("brand %s is now active", brand.name)
    text = texts.BRAND_ACTIVE.format(brand=texts.escape(brand.name_he))
    for chat_id in await _followers(brand_id):
        await notify.send(context.bot, chat_id, text)


async def _relay_confirmation(context, brand_id: int, info: SaleInfo, links, em: RawEmail) -> None:
    """Pass the confirm button to whoever asked for the brand (the admin for seed brands). Never clicked by us."""
    settings = get_settings()
    async with db.session() as s:
        brand = await s.get(Brand, brand_id)
    name = texts.escape(brand.name_he)
    if info.confirm_link_index is not None:
        link = links[info.confirm_link_index]
        to = brand.requested_by or settings.admin_chat_id
        text = texts.CONFIRM_RELAY.format(brand=name, domain=texts.escape(link.domain))
        buttons = [[(texts.BTN_CONFIRM, link.url)]]
    else:
        to = settings.admin_chat_id  # only the admin can open the inbox
        text = texts.CONFIRM_NO_LINK.format(brand=name, email=texts.escape(settings.signup_email),
                                            subject=texts.escape(em.subject))
        buttons = None
    if not to:
        log.warning("confirmation email for %s but nobody to send it to (set ADMIN_CHAT_ID)", brand.name)
        return
    log.info("relaying %s confirmation to %s", brand.name, to)
    await notify.send(context.bot, to, text, buttons)


async def _recent_duplicate(s, brand_id: int, discount: int | None) -> bool:
    since = utcnow() - SALE_DEDUPE_WINDOW
    recent = (await s.scalars(select(SaleEvent).where(SaleEvent.brand_id == brand_id))).all()
    for ev in recent:
        created = ev.created_at if ev.created_at.tzinfo else ev.created_at.replace(tzinfo=timezone.utc)
        if created >= since and ev.discount_max == discount:
            return True
    return False


async def fan_out(context, brand: Brand, discount: int | None, headline: str, categories: list[str],
                  end: date | None) -> None:
    chat_ids = await _followers(brand.id)
    text = texts.sale_alert(brand.name_he, discount, headline, categories, end, date.today())
    log.info("sale alert for %s -> %d users", brand.name, len(chat_ids))
    for chat_id in chat_ids:
        await notify.send(context.bot, chat_id, text)
