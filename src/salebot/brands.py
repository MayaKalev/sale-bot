"""Seed brands (the newsletters the inbox is already signed up for) and sender lookup.

Any other brand is added by users through the bot. Seed brands start as 'waiting' like every
other brand and become 'active' when their first newsletter arrives.
"""
from dataclasses import dataclass

from .domains import registrable_domain, same_site


@dataclass(frozen=True)
class SeedBrand:
    name: str
    name_he: str
    aliases: tuple[str, ...]
    website_domain: str


SEED_BRANDS: tuple[SeedBrand, ...] = (
    SeedBrand("Zara", "זארה", ("זארה", "זרה", "zara"), "zara.com"),
    SeedBrand("Terminal X", "טרמינל איקס", ("טרמינל איקס", "טרמינל x", "טרמינל", "terminal x", "terminalx"),
              "terminalx.com"),
)


def brand_for_sender(sender: str, brands) -> object | None:
    """The brand whose trusted sender domains or website matches the email's From address.

    Interim rule until sender verification lands: a sender on the brand's own website domain
    (mail.zara.com for zara.com) counts as that brand.
    """
    host = sender.rsplit("@", 1)[-1].strip(" >").lower()
    sender_domain = registrable_domain(host)
    if not sender_domain:
        return None
    for b in brands:
        if sender_domain in (b.trusted_sender_domains or []) or same_site(sender_domain, b.website_domain):
            return b
    return None
