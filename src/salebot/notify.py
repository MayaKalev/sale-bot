"""Sending messages with a global throttle; users who blocked the bot are deactivated."""
import asyncio
import logging

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import Forbidden, RetryAfter, TelegramError

from . import db
from .models import User

log = logging.getLogger(__name__)

_lock = asyncio.Lock()
_MIN_INTERVAL = 1 / 25  # stay under Telegram's ~30 msg/s global limit


def markup_for(buttons: list[list[tuple[str, str]]] | None) -> InlineKeyboardMarkup | None:
    """Rows of (label, data). Data starting with http(s):// becomes a link button, anything else a callback."""
    if not buttons:
        return None
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(label, url=data) if data.startswith(("https://", "http://"))
         else InlineKeyboardButton(label, callback_data=data) for label, data in row]
        for row in buttons])


async def send(bot: Bot, chat_id: int, text: str, buttons: list[list[tuple[str, str]]] | None = None) -> bool:
    markup = markup_for(buttons)
    async with _lock:
        await asyncio.sleep(_MIN_INTERVAL)
    for _ in range(2):
        try:
            await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, disable_web_page_preview=False,
                                   reply_markup=markup)
            return True
        except RetryAfter as e:
            await asyncio.sleep(float(getattr(e.retry_after, "total_seconds", lambda: e.retry_after)()) + 1)
        except Forbidden:
            log.info("chat %s blocked the bot; deactivating", chat_id)
            async with db.session() as s:
                user = await s.get(User, chat_id)
                if user:
                    user.active = False
                    await s.commit()
            return False
        except TelegramError:
            log.exception("failed to send to %s", chat_id)
            return False
    return False
