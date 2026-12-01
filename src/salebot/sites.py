"""Check that a brand's website exists and read its display name."""
import logging
from dataclasses import dataclass

import httpx
from bs4 import BeautifulSoup

from .prices.fetcher import make_client

log = logging.getLogger(__name__)
MAX_SITE_NAME = 40


@dataclass
class SiteInfo:
    domain: str
    site_name: str | None


def site_name_from_html(html: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    tag = soup.find("meta", attrs={"property": "og:site_name"})
    name = (tag.get("content") or "").strip() if tag else ""
    return name if 0 < len(name) <= MAX_SITE_NAME else None


async def check_site(domain: str) -> SiteInfo | None:
    """Does the site exist? Any HTTP answer counts, even a 403 from a bot-blocking shop. So does a server that
    accepts the connection and then stalls (some shops' bot protection, e.g. gucci.com). Only failing to
    connect at all (no such domain, connection refused) means it doesn't exist."""
    async with make_client() as client:
        for url in (f"https://{domain}/", f"https://www.{domain}/"):
            try:
                resp = await client.get(url, timeout=10)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol) as e:
                log.info("site check %s: cannot connect (%s)", url, e)
                continue
            except httpx.HTTPError as e:
                log.info("site check %s: connected but no proper answer (%s); counting it as existing", url, e)
                return SiteInfo(domain, None)
            name = None
            if resp.status_code == 200 and "html" in resp.headers.get("content-type", ""):
                name = site_name_from_html(resp.text)
            return SiteInfo(domain, name)
    return None
