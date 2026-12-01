"""Email routing and sender trust rules."""
import pytest

from salebot.newsletters.auth import verified_domains
from salebot.newsletters.routing import Action, ApprovalState, EmailMeta, mentioned_brand, route_email

BOT = "hanacha.bot@gmail.com"


def auth(*passing, fail=(), dmarc=None, server="mx.google.com"):
    parts = [f"dkim=pass header.i=@{d} header.s=s1 header.b=x" for d in passing]
    parts += [f"dkim=fail header.i=@{d}" for d in fail]
    if dmarc:
        parts.append(f"dmarc=pass (p=REJECT) header.from={dmarc}")
    return f"{server};\n       " + ";\n       ".join(parts)


class B:
    def __init__(self, i, name, aliases, website, tag, trusted=()):
        self.id, self.name, self.name_he, self.aliases = i, name, name, list(aliases)
        self.website_domain, self.email_tag, self.trusted_sender_domains = website, tag, list(trusted)


ZARA = B(1, "Zara", ["זארה", "zara"], "zara.com", "zara")
TX = B(2, "Terminal X", ["טרמינל איקס", "terminal x", "terminalx"], "terminalx.com", "terminalx",
       trusted=["tx-mail.co.il"])
GUCCI = B(3, "GUCCI", ["גוצ'י", "gucci"], "gucci.com", "gucci")
BRANDS = [ZARA, TX, GUCCI]


def meta(sender="news@zara.com", name="ZARA", subject="New in", to=(BOT,), headers=None):
    return EmailMeta(sender, name, subject, list(to), [auth("zara.com")] if headers is None else headers)


def route(m, approvals=None):
    return route_email(m, BRANDS, approvals or ApprovalState(), BOT)


# ---- Gmail auth header parsing ----

def test_verified_domains_reads_only_gmails_top_header():
    headers = [auth("em.zara.com", fail=["evil.com"]), auth("evil.com", server="evil.example")]
    assert verified_domains(headers) == {"zara.com"}


def test_fake_gmail_header_below_the_real_one_is_ignored():
    assert verified_domains([auth(fail=["zara.com"]), auth("zara.com")]) == set()


def test_dmarc_pass_counts():
    assert verified_domains([auth(dmarc="castro.co.il")]) == {"castro.co.il"}


def test_no_headers():
    assert verified_domains([]) == set()


# ---- routing ----

def test_tagged_and_signed_by_own_domain_is_trusted_on_first_sight():
    r = route(meta(to=["hanacha.bot+zara@gmail.com"], headers=[auth("mail.zara.com")]))
    assert (r.action, r.brand, r.sender_domain, r.newly_trusted) == (Action.PROCESS, ZARA, "zara.com", True)


def test_untagged_own_domain_is_trusted():
    r = route(meta(sender="news@mail.zara.com", headers=[auth("zara.com")]))
    assert (r.action, r.brand, r.newly_trusted) == (Action.PROCESS, ZARA, True)


def test_untagged_from_already_trusted_domain():
    r = route(meta(sender="club@tx-mail.co.il", name="Club", subject="hi", headers=[auth("tx-mail.co.il")]))
    assert (r.action, r.brand, r.newly_trusted) == (Action.PROCESS, TX, False)


def test_unsigned_email_is_skipped_even_with_the_right_tag():
    r = route(meta(to=["hanacha.bot+zara@gmail.com"], headers=[auth(fail=["zara.com"])]))
    assert r.action is Action.SKIP and "not verified" in r.reason


def test_unknown_tag_is_skipped():
    assert route(meta(to=["hanacha.bot+prada@gmail.com"])).action is Action.SKIP


def test_unrelated_newsletter_is_skipped_without_a_brand():
    r = route(meta(sender="deals@ski-shop.co.il", name="Ski Shop", subject="80% off ski gear",
                   headers=[auth("ski-shop.co.il")]))
    assert r.action is Action.SKIP and r.brand is None


def test_tagged_email_via_mailing_service_asks_admin():
    r = route(meta(sender="gucci@esp-mailer.com", to=["hanacha.bot+gucci@gmail.com"],
                   headers=[auth("esp-mailer.com")]))
    assert (r.action, r.brand, r.sender_domain) == (Action.ASK_ADMIN, GUCCI, "esp-mailer.com")


def test_untagged_email_naming_a_brand_asks_admin():
    r = route(meta(sender="news@gucci-boutique.co.il", name="GUCCI Israel", subject="Holiday",
                   headers=[auth("gucci-boutique.co.il")]))
    assert (r.action, r.brand, r.sender_domain) == (Action.ASK_ADMIN, GUCCI, "gucci-boutique.co.il")


def test_untagged_signature_must_match_from_address():
    # an approved mailing service can't claim untagged mail from other senders
    r = route(meta(sender="news@gucci-boutique.co.il", name="GUCCI", headers=[auth("esp-mailer.com")]))
    assert r.action is Action.SKIP and "From" in r.reason


def test_spoofed_brand_name_from_free_mail_is_skipped():
    r = route(meta(sender="zara.sale.il@gmail.com", name="ZARA", subject="ZARA 70%", headers=[auth("gmail.com")]))
    assert r.action is Action.SKIP and "free-mail" in r.reason


def test_spoofed_from_address_with_other_signature():
    # From says zara.com but only evil.com signed: untagged -> not aligned -> skip
    r = route(meta(sender="news@zara.com", name="ZARA", headers=[auth("evil.com")]))
    assert r.action is Action.SKIP


def test_pending_and_rejected_decisions():
    m = meta(sender="gucci@esp-mailer.com", to=["hanacha.bot+gucci@gmail.com"], headers=[auth("esp-mailer.com")])
    assert route(m, ApprovalState(pending={("esp-mailer.com", GUCCI.id)})).action is Action.WAIT
    assert route(m, ApprovalState(rejected={("esp-mailer.com", GUCCI.id)})).action is Action.SKIP


def test_tag_wins_over_sender():
    r = route(meta(sender="club@tx-mail.co.il", to=["hanacha.bot+gucci@gmail.com"], headers=[auth("tx-mail.co.il")]))
    assert (r.action, r.brand) == (Action.ASK_ADMIN, GUCCI)


def test_dots_in_address_dont_matter():
    r = route(meta(to=["hanachabot+zara@gmail.com"], headers=[auth("zara.com")]))
    assert r.brand is ZARA


@pytest.mark.parametrize("name,sender,subject,expected", [
    ("TERMINAL X", "x@y.com", "", TX),
    ("", "news@terminalx-mail.com", "", TX),
    ("", "x@y.com", "מבצע בטרמינל איקס", TX),     # attached Hebrew prefix
    ("", "x@y.com", "סוף עונה בזארה", ZARA),
    ("", "x@y.com", "הזמנה מזארה הגיעה", ZARA),
    ("", "x@y.com", "zarazara", None),               # not a whole word
    ("", "x@y.com", "זארה: סוף עונה", ZARA),
    ("Sunglasses Hut", "x@y.com", "Hat sale", None),
])
def test_mentioned_brand(name, sender, subject, expected):
    assert mentioned_brand(EmailMeta(sender, name, subject, [], []), BRANDS) is expected
