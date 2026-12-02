# sale-bot

A Telegram bot (Hebrew UI) that sends alerts about:

1. **Brand sales.** Write `תעקוב אחרי זארה וטרמינל איקס`, and when one of those brands sends a sale newsletter you get
   `🔥 זארה – עד 50% הנחה על מעילים וסריגים, עד יום ראשון`.
2. **Price drops.** Send a product link, and the bot replies `נשמר! המחיר הנוכחי הוא ₪399…`. If the price drops later you get
   `📉 המעיל ששמרת ירד מ־₪399 ל־₪249`.

`מה אני עוקב?` (or `/list`) shows everything you follow, with ❌ buttons to remove items.

## Brands

Users can follow **any brand**, named in Hebrew or English:

- **A known brand** is followed right away. A possible typo gets "התכוונת ל…?".
- **A new brand:** the bot asks for its website, checks the site exists, adds the brand and gives the user a
  sign-up address for its newsletter, for example `hanacha.bot+gucci@gmail.com`. If the site rejects `+`, a
  button gives the plain `hanacha.bot@gmail.com`.
- Each brand is **⏳ waiting** until its first real newsletter arrives, then **✅ active**, and its followers are told.
  After 14 days still waiting, whoever added it gets a reminder. After 30 days, all its followers are told it's still waiting.

Starting brands (`src/salebot/brands.py`), the newsletters the inbox is already signed up for:

| Brand | Website | Sign-up address |
|---|---|---|
| Zara (זארה) | zara.com | `hanacha.bot+zara@gmail.com` (signed up with the plain address) |
| Terminal X (טרמינל איקס) | terminalx.com | `hanacha.bot+terminalx@gmail.com` (signed up with the plain address) |

## How it works

**Newsletters.** Every 5 minutes the bot reads unread emails in the inbox over IMAP:
1. **Which brand:** by the `+tag` it was sent to, else by a sender already trusted for a brand, else by a brand
   name in the sender or subject. Emails that name no brand are skipped without calling the AI.
2. **Is the sender real:** only emails that passed Gmail's DKIM/DMARC check go further. A sender on the brand's own
   website domain is trusted automatically. Any other sender gets one "trust this sender?" question to the admin
   in Telegram, and its emails wait unread until the admin answers. Free-mail senders are never trusted.
3. **What kind of email:** an OpenAI model (`gpt-5-mini` by default, set with `LLM_MODEL`) labels it sale,
   newsletter, confirmation, welcome or other, and reads the discount %, categories (in Hebrew) and end date.
   - **Sale:** the brand's followers get one alert. The same sale announced again within 3 days is ignored.
   - **Confirmation:** the confirm button is sent to whoever added the brand (the admin for starting brands). The
     bot never opens links itself.
   - **Sale, newsletter or welcome:** a waiting brand becomes active.

**Prices.** Every 4 hours each tracked link is fetched and its price is read from JSON-LD, then from meta tags,
then from a CSS fallback. A drop of at least 1% triggers an alert. After 5 failed checks in a row the user is told
and tracking stops.

**Reminders.** Once a day at 10:00 (Israel time) for brands still waiting.

Code map: `bot/` (Telegram handlers, the follow conversation in `flow.py`, admin approvals, Hebrew `texts.py`,
Hebrew/English `nlu.py`), `newsletters/` (IMAP, sender checks in `auth.py`, routing rules in `routing.py`, AI reading
in `extractor.py`), `prices/` (fetch, parse, check), `reminders.py`, `domains.py`, `sites.py`, `models.py` (SQLite
through SQLAlchemy). The design and its history are in `docs/plan-any-brand.md`.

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
