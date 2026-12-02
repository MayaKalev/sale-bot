# Plan: follow any brand

Any user can follow any brand. A brand the bot doesn't know yet starts as **waiting**. A user signs the inbox up for
its newsletter, and when the first genuine newsletter arrives the brand becomes **active** and followers get alerts.

A brand is identified by **its website domain** (`gucci.com`) and, once known, by **who sends its emails** (trusted
sender domains). The per-brand address `hanacha.bot+<tag>@gmail.com` only helps with the first email. Many sites
(Zara among them) reject `+`, so the plain address `hanacha.bot@gmail.com` must work just as well.

## User flow
- **Known brand:** followed right away. If it's still waiting, the bot says so and shows the sign-up address.
- **Near match (possible typo):** "התכוונת לקסטרו?" [כן] [לא, מותג אחר]
- **New brand:**
  1. "מה האתר שלהם?" The user answers with a domain or any link from the site. "ביטול" cancels.
  2. The bot replies with "הירשמו עם `hanacha.bot+<tag>@gmail.com`" and a button [האתר לא מקבל את הכתובת].
     The button shows the plain address and marks the brand as expecting untagged email.
  3. A "confirm subscription" email is passed to the requester as a button. The bot never clicks links itself.
  4. The first genuine newsletter tells every follower "✅ הניוזלטר של <brand> מתחיל להגיע".
  5. After 14 days with no email, the requester gets one reminder. After 30 days, the bot tells all followers.
- `/list` shows each brand's status: ✅ פעיל / ⏳ מחכה לניוזלטר.

## Steps
1. **Brand identity** (done): brand fields `website_domain`, `email_tag`, `status`, `trusted_sender_domains`,
   `requested_by`, `requested_at`, `first_email_at`; domain normalisation with `tldextract` (offline); tags made
   from the domain; seed brands are only Zara and Terminal X, both waiting; a guard against old-format databases;
   the `BOT_EMAIL` setting.
2. **Follow flow** (done): three-way matching (exact, near match with "did you mean", new); the website question,
   which checks the site exists and turns an existing domain into an alias instead of a duplicate; a limit of 5 new
   brands per user per day; the sign-up address with the "site rejected it" button; `/list` with statuses.
   - "The site rejected it" only shows the plain address. No flag is stored, because step 3's pre-filter already
     looks for every waiting brand in untagged mail.
   - A site "exists" if anything answers, even a 403 or a server that stalls (gucci.com's bot protection). Only
     failing to connect at all counts as "no such site".
3. **Email routing and trust** (done):
   - Find the brand from the `Delivered-To`/`To` `+tag`, otherwise from a trusted sender domain.
   - Ignore emails whose DKIM check (Gmail's `Authentication-Results`) fails.
   - First email for a waiting brand: if it's signed by the brand's own website domain, trust it automatically.
     Otherwise ask the admin "Trust sender X for <brand>?" [אשר] [דחה] [מותג אחר…] (`ADMIN_CHAT_ID`).
   - Pre-filter before calling the model. The inbox already gets much unrelated mail (654 emails in the first
     hour, mostly travel and ski-gear newsletters). An untagged email from an unknown sender only reaches the
     model, and the admin, if a waiting brand's name or alias appears in the From name or subject. Everything
     else is marked seen and skipped, which costs nothing and sends no admin message.
   - As built: names count after a one-letter Hebrew prefix ("בזארה"), and in the sender address.
   - Untagged emails must be signed by their own From domain (DMARC alignment, which Gmail requires of bulk
     senders), so an approved mailing service can't claim other senders' mail. Free-mail signers (gmail.com,
     walla.co.il, ...) are never trusted, so forwarding an email to the inbox no longer works as a test.
   - Emails waiting for the admin stay unread in the inbox and are read again right after an approval.
   - Dry run on the real inbox (8 emails): Zara (`zara.com`) and Terminal X (`terminalx.com`) are trusted
     automatically, Terminal X's `terminalx.co.il` asks the admin once, and Google account emails are skipped.
4. **Email kinds** (done): the model classifies `sale`, `newsletter`, `confirmation`, `welcome` or `other`. For a
   confirmation it picks the confirm link **by index** from links taken out of the email, so it can't make up a
   URL, and only for DKIM-passing emails. First genuine email: brand becomes active, `first_email_at` is set,
   followers are told.
   - As built: `sale`, `newsletter` and `welcome` count as genuine. A welcome coupon for a first order is
     `welcome`, not a sale, so it never alerts followers. Seed brands have no requester, so their confirmations
     go to the admin. A confirmation with no recognisable button tells the admin to open the inbox.
   - The confirm button is a Telegram link button: the user's browser opens it, and the bot never does.
   - Real inbox check: Zara's and Terminal X's confirmation emails have the confirm link where expected ("הרשמה"
     / "להרשמה"). Both were already marked read by the earlier run, so they have to be confirmed by hand.
5. **Reminders and docs** (done): a daily job sends the 14-day and 30-day reminders. The README lists the starting
   brands' sign-up addresses.
   - As built: runs daily at 10:00 Israel time. Sent reminders are kept in a new `brand_reminders` table, so the
     existing database keeps working. If both reminders are due at once, only the 30-day one is sent. A starting
     brand's 14-day reminder waits until `ADMIN_CHAT_ID` is set, rather than being lost.
   - The old-database check now covers every table's columns, not just brands.

## Later
- Own domain with catch-all forwarding (`zara@hanacha.co.il`), which no site rejects.
- Alembic migrations, before real users.
