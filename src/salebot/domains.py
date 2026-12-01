"""Brand identity helpers: website domains and per-brand email tags.

Domains are reduced to their registrable part using the bundled public-suffix list (no network),
so 'https://www.castro.co.il/he/item' -> 'castro.co.il' and 'mail.zara.com' -> 'zara.com'.
"""
import re
from urllib.parse import urlsplit

import tldextract

_extract = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)
_TAG_UNSAFE = re.compile(r"[^a-z0-9]")
MAX_TAG_LEN = 20


def registrable_domain(text: str) -> str | None:
    """Turn a URL, hostname or bare domain into its registrable domain, or None if it isn't one."""
    text = (text or "").strip().lower()
    if not text or " " in text:
        return None
    host = urlsplit(text if "://" in text else "//" + text).hostname or ""
    result = _extract(host)
    domain = result.top_domain_under_public_suffix
    return domain or None


def same_site(a: str | None, b: str | None) -> bool:
    """True when two hosts/domains share a registrable domain (mail.zara.com ~ zara.com)."""
    da, db = registrable_domain(a or ""), registrable_domain(b or "")
    return bool(da) and da == db


def make_email_tag(domain: str, taken: set[str]) -> str:
    """'terminalx.com' -> 'terminalx', 'castro.co.il' -> 'castro'; adds 2, 3, ... if the tag is taken."""
    label = _extract(domain).domain or domain.split(".")[0]
    base = _TAG_UNSAFE.sub("", label.lower())[:MAX_TAG_LEN] or "brand"
    tag, n = base, 2
    while tag in taken:
        tag = f"{base}{n}"
        n += 1
    return tag


def brand_address(bot_email: str, tag: str) -> str:
    """'hanacha.bot@gmail.com' + 'zara' -> 'hanacha.bot+zara@gmail.com'."""
    local, _, host = bot_email.partition("@")
    return f"{local}+{tag}@{host}"


def tag_from_address(address: str, bot_email: str) -> str | None:
    """Inverse of brand_address. Gmail ignores dots in the local part, so they're ignored here too."""
    address = (address or "").strip().strip("<>").lower()
    local, _, host = address.partition("@")
    bot_local, _, bot_host = bot_email.lower().partition("@")
    if not host or host != bot_host:
        return None
    base, plus, tag = local.partition("+")
    if not plus or base.replace(".", "") != bot_local.replace(".", ""):
        return None
    return tag or None
