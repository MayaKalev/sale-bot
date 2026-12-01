"""The follow conversation, independent of Telegram so it can be tested directly.

Each function takes the user's chat id and their per-user `state` dict (Telegram's `context.user_data`) and
returns the replies to send. A follow request can contain several names. Known brands are followed at once;
possible typos ("did you mean?") and new brands ("what's their website?") are queued and asked one at a time.
"""
import logging
from dataclasses import dataclass
from datetime import timedelta
from html import escape
from typing import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .. import db
from ..config import Settings
from ..domains import brand_address, make_email_tag, registrable_domain
from ..models import Brand, BrandFollow, BrandStatus, TrackedProduct, utcnow
from ..sites import SiteInfo
from . import texts
from .nlu import extract_url, match_brands, phrase_key

log = logging.getLogger(__name__)

QUEUE, CURRENT = "follow_queue", "follow_current"
NEW_BRANDS_PER_DAY = 5
_HEBREW = range(0x05D0, 0x05EB)

SiteCheck = Callable[[str], Awaitable[SiteInfo | None]]


@dataclass
class Reply:
    text: str
    buttons: list[list[tuple[str, str]]] | None = None  # rows of (label, callback_data)


# ---------- state ----------

def has_pending(state: dict) -> bool:
    return bool(state.get(CURRENT) or state.get(QUEUE))


def awaiting_website(state: dict) -> bool:
    current = state.get(CURRENT)
    return bool(current) and current["kind"] == "new"


def cancel(state: dict) -> None:
    state.pop(QUEUE, None)
    state.pop(CURRENT, None)


# ---------- helpers ----------

async def all_brands() -> list[Brand]:
    async with db.session() as s:
        return list((await s.scalars(select(Brand).order_by(Brand.id))).all())


def _names(brands) -> str:
    return texts.join_he([f"<b>{escape(b.name_he)}</b>" for b in brands])


def _address(cfg: Settings, brand: Brand) -> str:
    return escape(brand_address(cfg.signup_email, brand.email_tag))


def _with_alias(aliases: list, name: str, typed: str) -> list:
    known = {phrase_key(a) for a in (name, *aliases)}
    return aliases if phrase_key(typed) in known else [*aliases, typed]


def _has_hebrew(text: str) -> bool:
    return any(ord(c) in _HEBREW for c in text)


async def _new_brands_today(chat_id: int) -> int:
    since = utcnow() - timedelta(days=1)
    async with db.session() as s:
        times = (await s.scalars(select(Brand.requested_at).where(Brand.requested_by == chat_id))).all()
    return sum(1 for t in times if (t if t.tzinfo else t.replace(tzinfo=since.tzinfo)) >= since)


async def _follow(chat_id: int, brands: list[Brand], cfg: Settings) -> list[Reply]:
    async with db.session() as s:
        existing = set((await s.scalars(select(BrandFollow.brand_id).where(BrandFollow.chat_id == chat_id))).all())
        new = [b for b in brands if b.id not in existing]
        for b in new:
            s.add(BrandFollow(chat_id=chat_id, brand_id=b.id))
        await s.commit()
    already = [b for b in brands if b.id in existing]
    parts = []
    if new:
        parts.append(texts.FOLLOWED.format(brands=_names(new)))
    if already:
        parts.append(texts.ALREADY_FOLLOWING.format(brands=_names(already)))
    for b in new:
        if b.status is BrandStatus.WAITING:
            parts.append(texts.WAITING_NOTE.format(name=escape(b.name_he), address=_address(cfg, b)))
    return [Reply("\n\n".join(parts))] if parts else []


async def _next_question(chat_id: int, state: dict, cfg: Settings) -> list[Reply]:
    queue = state.get(QUEUE) or []
    while queue:
        item = queue.pop(0)
        if item["kind"] == "suggest":
            async with db.session() as s:
                brand = await s.get(Brand, item["brand_id"])
            if brand is None:
                continue
            state[CURRENT] = item
            return [Reply(texts.DID_YOU_MEAN.format(name=escape(brand.name_he)),
                          [[(texts.BTN_YES, "dym:yes"), (texts.BTN_NO_OTHER, "dym:no")]])]
        if await _new_brands_today(chat_id) >= NEW_BRANDS_PER_DAY:
            cancel(state)
            return [Reply(texts.DAILY_LIMIT.format(limit=NEW_BRANDS_PER_DAY))]
        state[CURRENT] = item
        return [Reply(texts.ASK_WEBSITE.format(name=escape(item["typed"])))]
    cancel(state)
    return []


# ---------- entry points ----------

async def follow_text(chat_id: int, text: str, state: dict, cfg: Settings) -> list[Reply]:
    """Handle 'follow <names>'. Replaces any unfinished follow conversation."""
    cancel(state)
    m = match_brands(text, await all_brands())
    if not (m.brands or m.suggestions or m.unknown):
        return [Reply(texts.NO_BRANDS_GIVEN)]
    replies = await _follow(chat_id, m.brands, cfg) if m.brands else []
    state[QUEUE] = ([{"kind": "suggest", "typed": t, "brand_id": b.id} for t, b in m.suggestions]
                    + [{"kind": "new", "typed": name} for name in m.unknown])
    return replies + await _next_question(chat_id, state, cfg)


async def answer_suggestion(chat_id: int, accepted: bool, state: dict, cfg: Settings) -> list[Reply]:
    """The user tapped 'yes' or 'no, another brand' on a did-you-mean question."""
    current = state.get(CURRENT)
    if not current or current["kind"] != "suggest":
        return []  # an old button
    state.pop(CURRENT)
    replies: list[Reply] = []
    if accepted:
        async with db.session() as s:
            brand = await s.get(Brand, current["brand_id"])
            if brand is not None:
                brand.aliases = _with_alias(brand.aliases, brand.name, current["typed"])
                await s.commit()
        if brand is not None:
            replies = await _follow(chat_id, [brand], cfg)
    else:
        state.setdefault(QUEUE, []).insert(0, {"kind": "new", "typed": current["typed"]})
    return replies + await _next_question(chat_id, state, cfg)


async def answer_website(chat_id: int, text: str, state: dict, cfg: Settings, site_check: SiteCheck) -> list[Reply]:
    """The user answered 'what's their website?' with a domain or a link."""
    typed = state[CURRENT]["typed"]
    domain = registrable_domain(extract_url(text) or text.strip())
    if not domain:
        return [Reply(texts.BAD_WEBSITE)]

    async with db.session() as s:
        existing = await s.scalar(select(Brand).where(Brand.website_domain == domain))
        if existing is not None:
            existing.aliases = _with_alias(existing.aliases, existing.name, typed)
            await s.commit()
    if existing is not None:
        state.pop(CURRENT)
        note = Reply(texts.DOMAIN_KNOWN.format(domain=escape(domain), name=escape(existing.name_he),
                                               typed=escape(typed)))
        return [note, *await _follow(chat_id, [existing], cfg), *await _next_question(chat_id, state, cfg)]

    info = await site_check(domain)
    if info is None:
        return [Reply(texts.SITE_UNREACHABLE.format(domain=escape(domain)))]

    display = typed if _has_hebrew(typed) or not info.site_name else info.site_name
    aliases = [typed]
    for extra in (info.site_name, display):
        if extra:
            aliases = _with_alias(aliases, typed, extra)
    async with db.session() as s:
        taken = set((await s.scalars(select(Brand.email_tag))).all())
        brand = Brand(name=info.site_name or display, name_he=display, aliases=aliases, website_domain=domain,
                      email_tag=make_email_tag(domain, taken), requested_by=chat_id)
        s.add(brand)
        try:
            await s.commit()
        except IntegrityError:  # someone added the same site a moment ago
            await s.rollback()
            brand = await s.scalar(select(Brand).where(Brand.website_domain == domain))
            state.pop(CURRENT)
            return [*await _follow(chat_id, [brand], cfg), *await _next_question(chat_id, state, cfg)]

    log.info("new brand %s (%s) requested by %s", brand.name, domain, chat_id)
    state.pop(CURRENT)
    async with db.session() as s:
        s.add(BrandFollow(chat_id=chat_id, brand_id=brand.id))
        await s.commit()
    added = Reply(texts.NEW_BRAND_ADDED.format(name=escape(brand.name_he), address=_address(cfg, brand)),
                  [[(texts.BTN_PLUS_REJECTED, f"plain:{brand.id}")]])
    return [added, *await _next_question(chat_id, state, cfg)]


async def plain_address(brand_id: int, cfg: Settings) -> list[Reply]:
    """The user said the brand's site rejects the +tag address."""
    async with db.session() as s:
        brand = await s.get(Brand, brand_id)
    if brand is None:
        return []
    return [Reply(texts.PLAIN_ADDRESS.format(address=escape(cfg.signup_email), name=escape(brand.name_he)))]


# ---------- list ----------

async def build_list(chat_id: int, cfg: Settings) -> Reply:
    async with db.session() as s:
        brands = (await s.scalars(select(Brand).join(BrandFollow, BrandFollow.brand_id == Brand.id)
                                  .where(BrandFollow.chat_id == chat_id).order_by(Brand.id))).all()
        products = (await s.scalars(select(TrackedProduct).where(TrackedProduct.chat_id == chat_id,
                                                                 TrackedProduct.active.is_(True))
                                    .order_by(TrackedProduct.id))).all()
    if not brands and not products:
        return Reply(texts.LIST_EMPTY)

    lines = [texts.LIST_HEADER]
    buttons: list[list[tuple[str, str]]] = []
    if brands:
        lines.append(texts.LIST_BRANDS)
        for b in brands:
            if b.status is BrandStatus.ACTIVE:
                lines.append(texts.LIST_BRAND_ACTIVE.format(name=escape(b.name_he)))
            else:
                lines.append(texts.LIST_BRAND_WAITING.format(name=escape(b.name_he), address=_address(cfg, b)))
        row = [(f"❌ {b.name_he}", f"rm:brand:{b.id}") for b in brands]
        buttons += [row[i:i + 3] for i in range(0, len(row), 3)]
    if products:
        lines.append(texts.LIST_PRODUCTS)
        prow = []
        for i, p in enumerate(products, 1):
            title = escape(texts.shorten(p.title or texts.DEFAULT_PRODUCT_TITLE, 45))
            lines.append(texts.LIST_PRODUCT_LINE.format(
                i=i, title=f'<a href="{escape(p.url)}">{title}</a>',
                price=texts.format_price(p.last_price, p.currency)))
            prow.append((f"❌ {i}", f"rm:prod:{p.id}"))
        buttons += [prow[i:i + 5] for i in range(0, len(prow), 5)]
    return Reply("\n".join(lines), buttons)
