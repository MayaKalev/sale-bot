import logging
from datetime import time, timedelta
from zoneinfo import ZoneInfo

import openai
from telegram import BotCommand
from telegram.ext import Application

from . import db
from .bot import handlers
from .config import get_settings
from .newsletters.extractor import Extractor
from .newsletters.imap_poller import poll_newsletters
from .prices.checker import check_prices
from .reminders import send_reminders

log = logging.getLogger("salebot")

BOT_COMMANDS = [
    BotCommand("follow", "עקוב אחרי מותג (למשל: /follow זארה)"),
    BotCommand("unfollow", "הפסק לעקוב אחרי מותג"),
    BotCommand("list", "מה אני עוקב?"),
    BotCommand("help", "עזרה"),
]


async def _post_init(app: Application) -> None:
    settings = get_settings()
    await db.init_db(settings.db_url)
    await app.bot.set_my_commands(BOT_COMMANDS)

    jq = app.job_queue
    jq.run_repeating(check_prices, interval=timedelta(hours=settings.price_check_interval_hours), first=60,
                     name="check_prices")
    # once a day at 10:00 Israel time; sending is idempotent, so a missed day just catches up the next day
    jq.run_daily(send_reminders, time=time(10, 0, tzinfo=ZoneInfo("Asia/Jerusalem")), name="send_reminders")
    if settings.imap_user and settings.imap_password and settings.openai_api_key:
        app.bot_data["extractor"] = Extractor(openai.AsyncOpenAI(api_key=settings.openai_api_key),
                                              settings.llm_model)
        jq.run_repeating(poll_newsletters, interval=timedelta(minutes=settings.newsletter_interval_min), first=10,
                         name="poll_newsletters")
        app.bot_data["jobs"] = {"poll_newsletters": poll_newsletters}
        if not settings.admin_chat_id:
            log.warning("ADMIN_CHAT_ID is not set - new senders can't be approved. Send /start to the bot to see "
                        "your chat id.")
    else:
        log.warning("IMAP or OpenAI credentials missing - newsletter polling disabled")


async def _post_shutdown(app: Application) -> None:
    await db.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    if not settings.telegram_token:
        raise SystemExit("TELEGRAM_TOKEN is not set (see .env.example)")
    app = (Application.builder().token(settings.telegram_token)
           .post_init(_post_init).post_shutdown(_post_shutdown).build())
    handlers.register(app)
    app.run_polling()


if __name__ == "__main__":
    main()
