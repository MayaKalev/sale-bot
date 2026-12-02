"""Which domains really sent an email, according to Gmail's own checks.

Gmail adds an `Authentication-Results: mx.google.com; dkim=pass header.i=@zara.com ...` header at the top of
each email it receives. Senders can add fake Authentication-Results headers of their own further down, so only
the first header whose server id is mx.google.com is read.
"""
import re

from ..domains import registrable_domain

GMAIL_AUTHSERV_ID = "mx.google.com"
_DKIM_PASS = re.compile(r"\bdkim=pass\b[^;]*?\bheader\.(?:i|d)=@?([^\s;]+)", re.IGNORECASE)
_DMARC_PASS = re.compile(r"\bdmarc=pass\b[^;]*?\bheader\.from=([^\s;]+)", re.IGNORECASE)

# Anyone can get a mailbox here, so a signature from these domains proves nothing about a brand.
FREE_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com", "ymail.com",
    "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "walla.co.il", "walla.com",
    "012.net.il", "bezeqint.net", "netvision.net.il",
})


def gmail_auth_header(headers: list[str]) -> str | None:
    for h in headers:
        if h.strip().lower().startswith(GMAIL_AUTHSERV_ID + ";"):
            return h
    return None


def verified_domains(headers: list[str]) -> set[str]:
    """Registrable domains whose DKIM signature (or DMARC alignment) passed, per Gmail. Empty if none."""
    h = gmail_auth_header(headers)
    if not h:
        return set()
    found = {m.group(1) for m in _DKIM_PASS.finditer(h)} | {m.group(1) for m in _DMARC_PASS.finditer(h)}
    return {d for d in (registrable_domain(x) for x in found) if d}
