"""Seed brands (the newsletters the inbox is already signed up for) and sender lookup.

Any other brand is added by users through the bot. Seed brands start as 'waiting' like every
other brand and become 'active' when their first newsletter arrives.
"""
from dataclasses import dataclass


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

