import pytest

from salebot.brands import brand_for_sender
from salebot.domains import brand_address, make_email_tag, registrable_domain, same_site, tag_from_address


@pytest.mark.parametrize("text,expected", [
    ("gucci.com", "gucci.com"),
    ("Gucci.COM", "gucci.com"),
    ("www.zara.com", "zara.com"),
    ("https://www.castro.co.il/he/item?x=1", "castro.co.il"),
    ("http://news.fox.co.il/", "fox.co.il"),
    ("https://www.terminalx.com/women/coats", "terminalx.com"),
    ("  zara.com/il/he  ", "zara.com"),
    ("גוצ'י", None),
    ("not a site", None),
    ("localhost", None),
    ("1.2.3.4", None),
    ("", None),
])
def test_registrable_domain(text, expected):
    assert registrable_domain(text) == expected


def test_same_site():
    assert same_site("mail.zara.com", "zara.com")
    assert same_site("em.castro.co.il", "www.castro.co.il")
    assert not same_site("zara.com.evil.io", "zara.com")
    assert not same_site("castro.co.il", "castro.com")
    assert not same_site(None, "zara.com")


def test_make_email_tag():
    assert make_email_tag("terminalx.com", set()) == "terminalx"
    assert make_email_tag("castro.co.il", set()) == "castro"
    assert make_email_tag("h-and-m.com", set()) == "handm"
    assert make_email_tag("castro.com", {"castro"}) == "castro2"
    assert make_email_tag("castro.net", {"castro", "castro2"}) == "castro3"


def test_brand_address_roundtrip():
    bot = "hanacha.bot@gmail.com"
    assert brand_address(bot, "zara") == "hanacha.bot+zara@gmail.com"
    assert tag_from_address("hanacha.bot+zara@gmail.com", bot) == "zara"
    assert tag_from_address("<Hanacha.Bot+Zara@gmail.com>", bot) == "zara"
    assert tag_from_address("hanachabot+zara@gmail.com", bot) == "zara"  # Gmail ignores dots
    assert tag_from_address("hanacha.bot@gmail.com", bot) is None        # plain address: no tag
    assert tag_from_address("someone+zara@gmail.com", bot) is None
    assert tag_from_address("hanacha.bot+zara@other.com", bot) is None


class _B:
    def __init__(self, name, website, trusted=()):
        self.name, self.website_domain, self.trusted_sender_domains = name, website, list(trusted)


def test_brand_for_sender():
    brands = [_B("Zara", "zara.com"), _B("Castro", "castro.com", trusted=["castro.co.il"])]
    assert brand_for_sender("Zara <news@mail.zara.com>", brands).name == "Zara"
    assert brand_for_sender("club@em.castro.co.il", brands).name == "Castro"
    assert brand_for_sender("deals@ski-shop.co.il", brands) is None
    assert brand_for_sender("not-an-address", brands) is None
