# sale-bot

A Telegram bot (Hebrew UI) that sends alerts about:

1. **Brand sales.** Write `תעקוב אחרי זארה וטרמינל איקס`, and when one of those brands sends a sale newsletter you get
   `🔥 זארה – עד 50% הנחה על מעילים וסריגים, עד יום ראשון`.
2. **Price drops.** Send a product link, and the bot replies `נשמר! המחיר הנוכחי הוא ₪399…`. If the price drops later you get
   `📉 המעיל ששמרת ירד מ־₪399 ל־₪249`.

`מה אני עוקב?` (or `/list`) shows everything you follow, with ❌ buttons to remove items.

Starting brands: Zara and Terminal X, the newsletters the bot's inbox is signed up for (`src/salebot/brands.py`). You can name them in Hebrew or English. Users can follow **any other brand**: the bot asks for its website, then gives a sign-up address such as `hanacha.bot+gucci@gmail.com`. See `docs/plan-any-brand.md`.

## How it works

| | |
|---|---|
| **Newsletters** | A dedicated Gmail inbox is subscribed to brand newsletters. Every 5 minutes the bot reads unseen emails over IMAP. Each email is matched to a brand by its `+tag` address or its sender. Only emails whose sender passed Gmail's DKIM check, from a sender trusted for that brand, go further. A new sender is trusted automatically when it's the brand's own website domain; otherwise the admin is asked once in Telegram. Emails that name no brand are skipped without calling the model. The model also says what kind of email it is: the first real newsletter makes a waiting brand active, and "confirm your subscription" emails are passed to the user who added the brand (the admin for starting brands) as a button. The bot never opens links itself. An OpenAI model (`gpt-5-mini` by default, set with `LLM_MODEL`) extracts `is_sale`, the brand, the discount %, categories (in Hebrew) and the end date. Each sale is sent once to the brand's followers. The same sale announced again within 3 days is ignored. |
| **Prices** | Every 4 hours each tracked link is fetched and its price is read from JSON-LD, then from meta tags, then from a CSS fallback. A drop of at least 1% triggers an alert. After 5 failed checks in a row the user is told and tracking stops. |

Code map: `bot/` (handlers, Hebrew `texts.py`, Hebrew/English `nlu.py`), `newsletters/` (IMAP and extraction), `prices/` (fetch, parse, check), `models.py` (SQLite through SQLAlchemy).

## Setup

1. **Telegram:** create a bot with [@BotFather](https://t.me/BotFather) and copy the token.
2. **Gmail:** create a dedicated account and turn on 2-step verification. Create an **App Password** (Google Account → Security → App passwords). IMAP is on by default in Gmail.
3. **Subscribe the inbox** to each starting brand's newsletter. Use the brand's own address, `<inbox>+<tag>@gmail.com` (for example `hanacha.bot+zara@gmail.com`), so the bot knows which brand each email belongs to. If a site rejects the `+`, use the plain address; the bot then recognises the brand by its sender's domain.
4. **OpenAI API key** from the [OpenAI platform](https://platform.openai.com/api-keys).
5. Configure:
   ```bash
   cp .env.example .env   # fill in TELEGRAM_TOKEN, OPENAI_API_KEY, IMAP_USER, IMAP_PASSWORD (BOT_EMAIL defaults to IMAP_USER)
   ```
6. **Admin:** start the bot and send it `/start`. While `ADMIN_CHAT_ID` is unset, the reply shows your chat id. Put it in
   `.env` as `ADMIN_CHAT_ID=...` and restart. You'll then get a "trust this sender?" question with approve/reject buttons
   whenever a brand's emails come from a domain the bot can't verify on its own (for example `terminalx.co.il` for
   `terminalx.com`).

### Run locally
```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m salebot.main
```

### Run with Docker
```bash
docker build -t salebot .
docker run -d --env-file .env -v salebot-data:/data --restart unless-stopped salebot
```

## Tests
```bash
.venv/bin/pytest
```

## Known limitations
- Sites that render prices only with JavaScript or block bots (often Zara, Mango, Nike) can fail to give a price. The bot then says so and doesn't save the link. A Playwright fetcher could later be added behind `prices/fetcher.py`.
- Brand matching is rule-based (aliases with fuzzy matching). Seed brands are added on startup if missing, and aliases users added are kept.
- When the database format changes, the bot refuses to start on an old database and says so. Move the old file aside (`mv salebot.db salebot.old.db`) and start again. Proper migrations (Alembic) come before real users.
