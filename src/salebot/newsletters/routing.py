"""Decide what to do with an incoming email: whose it is, and whether its sender can be trusted.

Pure functions, no I/O, so every rule is easy to test. The poller does the actual work.
"""
import enum
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from ..bot.nlu import phrase_key
from ..domains import registrable_domain, same_site, tag_from_address
from .auth import FREE_MAIL_DOMAINS, verified_domains

MIN_MENTION_LEN = 3


class Action(str, enum.Enum):
    PROCESS = "process"      # trusted sender: read it with the model and alert followers
    ASK_ADMIN = "ask_admin"  # brand known, sender not yet trusted: ask the admin, keep the email for later
    WAIT = "wait"            # the admin was already asked and hasn't answered: keep the email for later
    SKIP = "skip"            # not for us, or not trustworthy: mark seen, never send to the model


@dataclass
class EmailMeta:
    sender: str                # From address
    from_name: str             # From display name
    subject: str
    recipients: list[str]      # Delivered-To first, then To/Cc
    auth_headers: list[str]    # all Authentication-Results headers, top first


@dataclass
class Route:
    action: Action
    reason: str
    brand: object | None = None
    sender_domain: str | None = None
    newly_trusted: bool = False  # sender_domain should be added to the brand's trusted senders


@dataclass
class ApprovalState:
    """What the admin already said about (sender_domain, brand_id) pairs."""
    pending: set[tuple[str, int]] = field(default_factory=set)
    rejected: set[tuple[str, int]] = field(default_factory=set)


def _tag(meta: EmailMeta, bot_email: str) -> str | None:
    for address in meta.recipients:
        tag = tag_from_address(address, bot_email)
        if tag:
            return tag
    return None


def _by_sender(aligned: set[str], brands: Sequence) -> object | None:
    for b in brands:
        if aligned & set(b.trusted_sender_domains or []):
            return b
    for b in brands:
        if any(same_site(d, b.website_domain) for d in aligned):
            return b
    return None


_HEBREW_PREFIXES = "בלמהושכ"


def _haystacks(text: str) -> list[str]:
    """The text as whole words, plus a copy with one-letter Hebrew prefixes removed ("בזארה" -> "זארה")."""
    words = phrase_key(text).split()
    stripped = [w[1:] if len(w) > 3 and w[0] in _HEBREW_PREFIXES else w for w in words]
    return [f" {' '.join(words)} ", f" {' '.join(stripped)} "]


def mentioned_brand(meta: EmailMeta, brands: Sequence) -> object | None:
    """A brand whose name or alias appears as whole words in the From name, the sender address or the subject.
    This is the cheap pre-filter: anything that names no brand is skipped without calling the model."""
    host = meta.sender.rsplit("@", 1)[-1]
    local = meta.sender.rsplit("@", 1)[0]
    places = [meta.from_name, " ".join(host.replace("-", ".").split(".")), local.replace(".", " "), meta.subject]
    for place in places:
        haystacks = _haystacks(place)
        for b in brands:
            for alias in (b.name, *b.aliases):
                k = phrase_key(alias)
                if len(k.replace(" ", "")) >= MIN_MENTION_LEN and any(f" {k} " in h for h in haystacks):
                    return b
    return None


def route_email(meta: EmailMeta, brands: Sequence, approvals: ApprovalState, bot_email: str) -> Route:
    """Rules, in order:
    1. A +tag that belongs to no brand: skip.
    2. No passing DKIM/DMARC signature (per Gmail): skip. Nothing unverified ever reaches users.
    3. Find the brand: by +tag, else by a trusted/website sender domain, else by a brand name in From/subject.
       No brand: skip (this is the cheap pre-filter for unrelated newsletters).
    4. Untagged emails must be signed by their own From domain ("aligned"). Otherwise a mailing service's
       domain, approved once, would claim every email that service sends. Tagged emails already say whose they
       are, so any verified signer can be checked.
    5. Signer trusted for the brand: process. Signer on the brand's own website domain: trust it and process.
       Free-mail signer: skip. Otherwise ask the admin once, then wait for the answer (or skip if rejected).
    """
    verified = verified_domains(meta.auth_headers)
    tag = _tag(meta, bot_email)
    by_tag = {b.email_tag: b for b in brands}

    if tag and tag not in by_tag:
        return Route(Action.SKIP, f"unknown tag +{tag}")
    if not verified:
        return Route(Action.SKIP, "sender not verified (no passing DKIM/DMARC)")

    from_domain = registrable_domain(meta.sender.rsplit("@", 1)[-1])
    aligned = {from_domain} & verified if from_domain else set()

    brand = by_tag.get(tag) if tag else None
    if brand is None:
        brand = _by_sender(aligned, brands)
    if brand is None:
        brand = mentioned_brand(meta, brands)
    if brand is None:
        return Route(Action.SKIP, "unknown sender, no brand mentioned")

    signers = verified if tag else aligned
    if not signers:
        return Route(Action.SKIP, "signature does not match the From address", brand)

    trusted = signers & set(brand.trusted_sender_domains or [])
    if trusted:
        return Route(Action.PROCESS, "trusted sender", brand, sorted(trusted)[0])
    own = sorted(d for d in signers if same_site(d, brand.website_domain))
    if own:
        return Route(Action.PROCESS, "signed by the brand's own website domain", brand, own[0], newly_trusted=True)

    signer = from_domain if from_domain in signers else sorted(signers)[0]
    if signer in FREE_MAIL_DOMAINS:
        return Route(Action.SKIP, f"free-mail sender {signer}", brand, signer)
    pair = (signer, brand.id)
    if pair in approvals.rejected:
        return Route(Action.SKIP, f"admin rejected {signer}", brand, signer)
    if pair in approvals.pending:
        return Route(Action.WAIT, f"waiting for admin about {signer}", brand, signer)
    return Route(Action.ASK_ADMIN, f"new sender {signer}", brand, signer)


def recipients_of(delivered_to: Iterable[str], to: Iterable[str], cc: Iterable[str]) -> list[str]:
    return [a for a in (*delivered_to, *to, *cc) if a]
