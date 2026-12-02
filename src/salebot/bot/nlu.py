"""Lightweight Hebrew/English intent + brand parsing.

Text is first "lightly" normalised (niqqud removed, quote marks unified, punctuation dropped, commas kept as
separators). Matching compares *keys* (lowercase, quote marks removed), so "גוצ'י" and "גוצי" are the same
brand. Unknown names are returned in their lightly-normalised form ("גוצ'י"), ready to show to the user.

Hebrew attaches "and" (ו) to the next word ("זארה ומנגו"), so a token that doesn't match is retried without a
leading ו, and a ו-word that follows another name starts a new name. The first name in a message keeps its ו,
so brands that really start with ו ("ויקטוריה סיקרט") survive.
"""
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol, Sequence

from rapidfuzz import fuzz, process

_NIQQUD = re.compile(r"[֑-ׇ]")
_SINGLE_QUOTES = re.compile(r"[׳’‘`]")
_DOUBLE_QUOTES = re.compile(r"[״“”]")
_QUOTES = re.compile(r"['\"]")
_PUNCT = re.compile(r"[.;:!?()\[\]{}/\\|\-–—_+*#…]")
_URL = re.compile(r"https?://\S+", re.IGNORECASE)

MAX_NGRAM = 3
FUZZ_CUTOFF = 85
SEPARATOR = ","


class Intent(str, Enum):
    FOLLOW = "follow"
    UNFOLLOW = "unfollow"
    LIST = "list"
    UNKNOWN = "unknown"


# Phrases are matched on token keys, longest first. Order matters: list > unfollow > follow.
_LIST_PHRASES = ("מה אני עוקב", "מה אני עוקבת", "אחרי מה אני עוקב", "אחרי מה אני עוקבת", "הרשימה שלי",
                 "רשימה", "what am i following", "my list", "list")
_UNFOLLOW_PHRASES = ("תפסיק לעקוב אחרי", "תפסיקי לעקוב אחרי", "הפסק לעקוב אחרי", "תפסיק לעקוב", "תפסיקי לעקוב",
                     "הפסק לעקוב", "stop following", "unfollow", "תסיר את", "תסירי את", "הסר את", "תסיר",
                     "תסירי", "הסר", "remove")
_FOLLOW_PHRASES = ("תעקוב אחרי", "תעקבי אחרי", "עקוב אחרי", "לעקוב אחרי", "תעקוב אחר", "תעקוב", "תעקבי",
                   "עקוב", "לעקוב", "follow")
_FILLERS = {"את", "אחרי", "אחר", "גם", "בבקשה", "על", "ו", "and", "please", "me", "to", "the", "also"}
CANCEL_WORDS = {"ביטול", "בטל", "תבטל", "cancel", "stop"}


def normalize(text: str) -> str:
    """Light normalisation that keeps names readable: 'זָארָה, גוצ׳י!' -> "זארה , גוצ'י"."""
    text = _NIQQUD.sub("", text)
    text = _SINGLE_QUOTES.sub("'", text)
    text = _DOUBLE_QUOTES.sub('"', text)
    text = re.sub(r"\s*&\s*", "&", text)
    text = re.sub(r"[,،]", f" {SEPARATOR} ", text)
    text = _PUNCT.sub(" ", text)
    return " ".join(text.split())


def key(token: str) -> str:
    """Matching key for a token or phrase: lowercase, no quote marks."""
    return _QUOTES.sub("", token).lower()


def phrase_key(text: str) -> str:
    return " ".join(k for k in (key(t) for t in normalize(text).split()) if k and k != SEPARATOR)


def is_cancel(text: str) -> bool:
    return phrase_key(text) in CANCEL_WORDS


def _remove_phrase(tokens: list[str], phrases: Sequence[str]) -> list[str] | None:
    """If one of the phrases appears as whole tokens, return the tokens without it (longest phrase first)."""
    keys = [key(t) for t in tokens]
    for phrase in sorted(phrases, key=len, reverse=True):
        pk = phrase.split()
        for i in range(len(keys) - len(pk) + 1):
            if keys[i : i + len(pk)] == pk:
                return tokens[:i] + tokens[i + len(pk):]
    return None


def parse_intent(text: str) -> tuple[Intent, str]:
    """Return (intent, remaining text with the trigger words removed, lightly normalised)."""
    tokens = normalize(_URL.sub(" ", text)).split()
    for intent, phrases in ((Intent.LIST, _LIST_PHRASES), (Intent.UNFOLLOW, _UNFOLLOW_PHRASES),
                            (Intent.FOLLOW, _FOLLOW_PHRASES)):
        rest = _remove_phrase(tokens, phrases)
        if rest is None:
            continue
        rest_text = " ".join(rest).strip(f" {SEPARATOR}")
        if intent is Intent.LIST and rest_text:
            continue  # "list" with extra words is probably not a list request
        return intent, rest_text
    return Intent.UNKNOWN, " ".join(tokens)


class BrandLike(Protocol):
    id: int
    name: str
    aliases: list


@dataclass
class BrandMatch:
    brands: list = field(default_factory=list)                 # exact matches
    suggestions: list[tuple[str, object]] = field(default_factory=list)  # (typed, brand) possible typos
    unknown: list[str] = field(default_factory=list)          # names not known at all, as typed


def _alias_index(brands: Sequence[BrandLike]) -> dict[str, BrandLike]:
    index: dict[str, BrandLike] = {}
    for b in brands:
        for alias in (b.name, *b.aliases):
            k = phrase_key(alias)
            if k:
                index.setdefault(k, b)
    return index


def _strip_vav(token: str) -> str | None:
    return token[1:] if key(token).startswith("ו") and len(key(token)) > 2 else None


def match_brands(text: str, brands: Sequence[BrandLike]) -> BrandMatch:
    """Split already-intent-stripped text into exact matches, possible typos and unknown names."""
    index = _alias_index(brands)
    aliases = list(index)
    result = BrandMatch()
    seen: set[int] = set()

    def exact(tokens: list[str]) -> BrandLike | None:
        keys = [key(t) for t in tokens]
        b = index.get(" ".join(keys))
        if b is None and (stripped := _strip_vav(tokens[0])):
            b = index.get(" ".join([key(stripped), *keys[1:]]))
        return b

    def fuzzy(token: str) -> BrandLike | None:
        for cand in filter(None, (key(token), key(_strip_vav(token) or ""))):
            if len(cand) < 3:
                continue
            hit = process.extractOne(cand, aliases, scorer=fuzz.ratio, score_cutoff=FUZZ_CUTOFF)
            if hit:
                return index[hit[0]]
        return None

    segments: list[list[str]] = [[]]
    for t in normalize(text).split():
        if t == SEPARATOR:
            segments.append([])
        else:
            segments[-1].append(t)

    for seg in segments:
        run: list[str] = []
        first_content = True

        def flush() -> None:
            if run:
                name = " ".join(run)
                if name not in result.unknown:
                    result.unknown.append(name)
                run.clear()

        i = 0
        while i < len(seg):
            for n in range(min(MAX_NGRAM, len(seg) - i), 0, -1):
                b = exact(seg[i : i + n])
                if b:
                    flush()
                    if b.id not in seen:
                        seen.add(b.id)
                        result.brands.append(b)
                    i += n
                    first_content = False
                    break
            else:
                token = seg[i]
                i += 1
                if key(token) in _FILLERS:
                    flush()
                    continue
                b = fuzzy(token)
                if b:
                    flush()
                    if b.id not in seen:
                        seen.add(b.id)
                        typed = token if first_content else (_strip_vav(token) or token)
                        result.suggestions.append((typed, b))
                    first_content = False
                    continue
                stripped = _strip_vav(token)
                if stripped and not first_content:
                    flush()  # "גוצ'י ופראדה": ו starts a new name
                    token = stripped
                run.append(token)
                first_content = False
        flush()
    return result


def extract_url(text: str) -> str | None:
    m = _URL.search(text)
    return m.group(0).rstrip(").,") if m else None
