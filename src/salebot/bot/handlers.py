"""Telegram glue: turn updates into calls to the follow flow / product tracking and send the replies."""
import logging
from html import escape

from sqlalchemy import delete, select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from .. import db
from ..config import get_settings
from ..models import Brand, BrandFollow, TrackedProduct, User
from ..prices.fetcher import FetchError, fetch_html, make_client
from ..prices.parser import parse_product
from ..sites import check_site
from . import admin, flow, texts
from .flow import Reply
from .nlu import Intent, extract_url, is_cancel, match_brands, parse_intent

log = logging.getLogger(__name__)
HTML = ParseMode.HTML


def _markup(reply: Reply) -> InlineKeyboardMarkup | None:
    if not reply.buttons:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=data) for label, data in row]
                                 for row in reply.buttons])


async def _send(update: Update, replies: list[Reply]) -> None:
    for r in replies:
        await update.effective_message.reply_text(r.text, parse_mode=HTML, disable_web_page_preview=True,
                                                  reply_markup=_markup(r))


async def _ensure_user(chat_id: int) -> None:
    async with db.session() as s:
        user = await s.get(User, chat_id)
        if user is None:
            s.add(User(chat_id=chat_id))
        elif not user.active:
            user.active = True
        await s.commit()


# ---------- commands ----------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    await _ensure_user(chat_id)
    text = texts.START
    if not get_settings().admin_chat_id:  # setup mode: show the id to put in ADMIN_CHAT_ID
        text += texts.SHOW_CHAT_ID.format(chat_id=chat_id)
    await _send(update, [Reply(text)])


async def follow_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    await _ensure_user(chat_id)
    await _send(update, await flow.follow_text(chat_id, " ".join(context.args), context.user_data, get_settings()))


async def unfollow_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _ensure_user(update.effective_chat.id)
    flow.cancel(context.user_data)
    await unfollow(update, " ".join(context.args))


async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _ensure_user(update.effective_chat.id)
    await _send(update, [await flow.build_list(update.effective_chat.id, get_settings())])


# ---------- free text ----------

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    state = context.user_data
    cfg = get_settings()
    await _ensure_user(chat_id)
    text = update.effective_message.text or ""

    if flow.has_pending(state) and is_cancel(text):
        flow.cancel(state)
        await _send(update, [Reply(texts.CANCELLED)])
        return
    if flow.awaiting_website(state):
        await update.effective_chat.send_action(ChatAction.TYPING)  # checking a site can take ~10 s
        await _send(update, await flow.answer_website(chat_id, text, state, cfg, check_site))
        return

    url = extract_url(text)
    if url:
        await track_product(update, url)
        return
    intent, rest = parse_intent(text)
    if intent is Intent.FOLLOW:
        await _send(update, await flow.follow_text(chat_id, rest, state, cfg))
    elif intent is Intent.UNFOLLOW:
        flow.cancel(state)
        await unfollow(update, rest)
    elif intent is Intent.LIST:
        await _send(update, [await flow.build_list(chat_id, cfg)])
    else:
        # A bare, exactly-known brand name ("זארה") is treated as a follow request.
        m = match_brands(rest, await flow.all_brands())
        if m.brands and not m.unknown and not m.suggestions:
            await _send(update, await flow.follow_text(chat_id, rest, state, cfg))
        else:
            await _send(update, [Reply(texts.DIDNT_UNDERSTAND)])


# ---------- unfollow ----------

async def unfollow(update: Update, text: str) -> None:
    chat_id = update.effective_chat.id
    m = match_brands(text, await flow.all_brands())
    wanted = m.brands + [b for _, b in m.suggestions]
    if not wanted:
        await _send(update, [await flow.build_list(chat_id, get_settings())])  # let them tap ❌ instead
        return
    async with db.session() as s:
        existing = set((await s.scalars(select(BrandFollow.brand_id).where(BrandFollow.chat_id == chat_id))).all())
        removed = [b for b in wanted if b.id in existing]
        await s.execute(delete(BrandFollow).where(BrandFollow.chat_id == chat_id,
                                                  BrandFollow.brand_id.in_([b.id for b in removed])))
        await s.commit()
    names = lambda bs: texts.join_he([f"<b>{escape(b.name_he)}</b>" for b in bs])  # noqa: E731
    parts = []
    if removed:
        parts.append(texts.UNFOLLOWED.format(brands=names(removed)))
    missing = [b for b in wanted if b not in removed]
    if missing:
        parts.append(texts.NOT_FOLLOWING.format(brands=names(missing)))
    await _send(update, [Reply("\n".join(parts))])


# ---------- products ----------

async def track_product(update: Update, url: str) -> None:
    chat_id = update.effective_chat.id
    async with db.session() as s:
        dup = await s.scalar(select(TrackedProduct).where(TrackedProduct.chat_id == chat_id,
                                                          TrackedProduct.url == url,
                                                          TrackedProduct.active.is_(True)))
    if dup:
        await _send(update, [Reply(texts.ALREADY_TRACKING.format(
            price=texts.format_price(dup.last_price, dup.currency)))])
        return

    status = await update.effective_message.reply_text(texts.CHECKING_LINK)
    try:
        async with make_client() as client:
            info = parse_product(await fetch_html(client, url))
    except FetchError as e:
        log.info("could not fetch %s: %s", url, e)
        info = None
    if info is None:
        await status.edit_text(texts.CANT_READ_PRICE, parse_mode=HTML)
        return

    async with db.session() as s:
        s.add(TrackedProduct(chat_id=chat_id, url=url, title=info.title, currency=info.currency,
                             initial_price=info.price, last_price=info.price, lowest_price=info.price))
        await s.commit()
    await status.edit_text(texts.SAVED.format(price=texts.format_price(info.price, info.currency)), parse_mode=HTML)


# ---------- buttons ----------

async def on_did_you_mean(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    await query.edit_message_reply_markup(None)  # one answer per question
    replies = await flow.answer_suggestion(update.effective_chat.id, query.data == "dym:yes", context.user_data,
                                           get_settings())
    await _send(update, replies)


async def on_plain_address(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try:
        brand_id = int(query.data.split(":", 1)[1])
    except ValueError:
        return
    await _send(update, await flow.plain_address(brand_id, get_settings()))


async def on_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chat_id = update.effective_chat.id
    try:
        _, kind, raw_id = query.data.split(":")
        item_id = int(raw_id)
    except ValueError:
        await query.answer()
        return

    note = texts.REMOVED_ALREADY
    async with db.session() as s:
        if kind == "brand":
            res = await s.execute(delete(BrandFollow).where(BrandFollow.chat_id == chat_id,
                                                            BrandFollow.brand_id == item_id))
            if res.rowcount:
                brand = await s.get(Brand, item_id)
                note = texts.REMOVED_BRAND.format(name=brand.name_he if brand else "")
        elif kind == "prod":
            p = await s.get(TrackedProduct, item_id)
            if p and p.chat_id == chat_id and p.active:
                p.active = False
                note = texts.REMOVED_PRODUCT
        await s.commit()

    await query.answer(note)
    reply = await flow.build_list(chat_id, get_settings())
    await query.edit_message_text(reply.text, parse_mode=HTML, reply_markup=_markup(reply),
                                  disable_web_page_preview=True)


async def on_approval(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """ap:yes:<id> | ap:no:<id> | ap:other:<id> | ap:pick:<id>:<brand_id> - admin only."""
    query = update.callback_query
    if update.effective_chat.id != get_settings().admin_chat_id:
        await query.answer(texts.ADMIN_ONLY, show_alert=True)
        return
    await query.answer()
    parts = query.data.split(":")
    try:
        kind, approval_id = parts[1], int(parts[2])
        picked = int(parts[3]) if kind == "pick" else None
    except (IndexError, ValueError):
        return

    if kind == "other":
        reply = await admin.pick_options(approval_id)
        await query.edit_message_reply_markup(_markup(reply))
        await query.message.reply_text(reply.text, parse_mode=HTML)
        return
    if kind == "pick":
        reply = await admin.pick_brand(approval_id, picked)
    else:
        reply = await admin.decide(approval_id, approve=kind == "yes")
    await query.edit_message_reply_markup(None)
    await _send(update, [reply])
    if kind in ("yes", "pick") and "poll_newsletters" in context.bot_data.get("jobs", ()):
        # read the emails that were waiting for this decision now, not in 5 minutes
        context.job_queue.run_once(context.bot_data["jobs"]["poll_newsletters"], 1, name="poll_after_approval")


def register(app: Application) -> None:
    app.add_handler(CommandHandler(["start", "help"], start))
    app.add_handler(CommandHandler("follow", follow_cmd))
    app.add_handler(CommandHandler("unfollow", unfollow_cmd))
    app.add_handler(CommandHandler("list", list_cmd))
    app.add_handler(CallbackQueryHandler(on_remove, pattern=r"^rm:"))
    app.add_handler(CallbackQueryHandler(on_did_you_mean, pattern=r"^dym:"))
    app.add_handler(CallbackQueryHandler(on_plain_address, pattern=r"^plain:"))
    app.add_handler(CallbackQueryHandler(on_approval, pattern=r"^ap:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
