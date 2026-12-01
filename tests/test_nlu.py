import pytest

from salebot.bot.nlu import Intent, extract_url, match_brands, parse_intent
from salebot.brands import SEED_BRANDS


class B:
    def __init__(self, i, name, aliases):
        self.id, self.name, self.aliases, self.name_he = i, name, list(aliases), name

    def __repr__(self):
        return self.name


# A fixed test catalogue (not the seed list), so matching rules are tested on a realistic mix.
BRANDS = [B(i, name, aliases) for i, (name, aliases) in enumerate([
    ("Zara", ("זארה", "זרה", "zara")),
    ("Mango", ("מנגו", "mango")),
    ("H&M", ("אייץ' אנד אם", "אייץ אנד אם", "h&m", "hm", "h and m", "h & m")),
    ("Nike", ("נייקי", "נייק", "nike")),
    ("Castro", ("קסטרו", "castro")),
    ("Fox", ("פוקס", "fox")),
    ("Terminal X", ("טרמינל איקס", "טרמינל x", "טרמינל", "terminal x", "terminalx")),
], 1)]


def test_seed_aliases_match_their_brand():
    seeds = [B(i, s.name, s.aliases) for i, s in enumerate(SEED_BRANDS, 1)]
    for seed in seeds:
        for alias in seed.aliases:
            assert [b.name for b in match_brands(alias, seeds).brands] == [seed.name], alias


def names(text):
    intent, rest = parse_intent(text)
    m = match_brands(rest, BRANDS)
    return intent, [b.name for b in m.brands], m.unknown


def full(text):
    m = match_brands(parse_intent(text)[1], BRANDS)
    return [b.name for b in m.brands], [(t, b.name) for t, b in m.suggestions], m.unknown


@pytest.mark.parametrize("text,intent,brands", [
    ("תעקוב אחרי זארה ומנגו", Intent.FOLLOW, ["Zara", "Mango"]),
    ("Follow Zara and Mango", Intent.FOLLOW, ["Zara", "Mango"]),
    ("תעקוב אחרי טרמינל איקס, קסטרו ופוקס", Intent.FOLLOW, ["Terminal X", "Castro", "Fox"]),
    ("עקוב אחרי אייץ׳ אנד אם", Intent.FOLLOW, ["H&M"]),
    ("follow H&M", Intent.FOLLOW, ["H&M"]),
    ("follow h & m and nike", Intent.FOLLOW, ["H&M", "Nike"]),
    ("follow nike", Intent.FOLLOW, ["Nike"]),
    ("תעקוב ונייקי", Intent.FOLLOW, ["Nike"]),
    ("תעקבי אחרי זָארָה", Intent.FOLLOW, ["Zara"]),
    ("תעקוב אחרי זרה", Intent.FOLLOW, ["Zara"]),
    ("תעקוב אחרי terminalx", Intent.FOLLOW, ["Terminal X"]),
    ("תפסיק לעקוב אחרי מנגו", Intent.UNFOLLOW, ["Mango"]),
    ("unfollow zara", Intent.UNFOLLOW, ["Zara"]),
])
def test_follow_unfollow(text, intent, brands):
    got_intent, got_brands, unknown = names(text)
    assert got_intent is intent
    assert got_brands == brands
    assert unknown == []


def test_typo_is_a_suggestion_not_a_match():
    assert full("follow castroo") == ([], [("castroo", "Castro")], [])
    assert full("תעקוב אחרי זארה וקסטרוו") == (["Zara"], [("קסטרוו", "Castro")], [])


def test_unknown_brand_keeps_its_spelling():
    intent, brands, unknown = names("תעקוב אחרי גוצ׳י")
    assert intent is Intent.FOLLOW and brands == [] and unknown == ["גוצ'י"]


def test_mixed_known_and_unknown_strips_and():
    assert full("תעקוב אחרי זארה וגוצ'י") == (["Zara"], [], ["גוצ'י"])


@pytest.mark.parametrize("text,unknown", [
    ("תעקוב אחרי מאסימו דוטי", ["מאסימו דוטי"]),                 # multi-word name stays together
    ("תעקוב אחרי גוצ'י ופראדה", ["גוצ'י", "פראדה"]),             # ו splits two names
    ("follow gucci, prada and massimo dutti", ["gucci", "prada", "massimo dutti"]),
    ("תעקוב אחרי ויקטוריה סיקרט", ["ויקטוריה סיקרט"]),           # first name keeps a real leading ו
    ("תעקוב אחרי זארה וויקטוריה סיקרט", ["ויקטוריה סיקרט"]),     # later name loses only the joining ו
    ("תעקוב אחרי גוצ'י, גוצי", ["גוצ'י", "גוצי"]),
])
def test_unknown_names(text, unknown):
    assert full(text)[2] == unknown


def test_quotes_dont_matter_for_known_brands():
    assert names("תעקוב אחרי אייץ' אנד אם")[1] == ["H&M"]
    assert names('תעקוב אחרי אייץ״ אנד אם')[1] == ["H&M"]


def test_is_cancel():
    from salebot.bot.nlu import is_cancel
    assert is_cancel("ביטול") and is_cancel("Cancel!") and not is_cancel("ביטוח")


@pytest.mark.parametrize("text", ["מה אני עוקב?", "מה אני עוקבת", "What am I following?", "רשימה"])
def test_list_intent(text):
    assert parse_intent(text)[0] is Intent.LIST


def test_unknown_intent():
    assert parse_intent("שלום מה נשמע")[0] is Intent.UNKNOWN


def test_extract_url():
    assert extract_url("תראה את זה https://www.zara.com/il/he/coat-p123.html).") == \
        "https://www.zara.com/il/he/coat-p123.html"
    assert extract_url("no link here") is None
