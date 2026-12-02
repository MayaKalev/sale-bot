"""Asking the admin whether a sender domain may speak for a brand, and recording the answer."""
import logging
from html import escape

from sqlalchemy import select
from telegram import Bot

from .. import db, notify
from ..config import get_settings
from ..models import ApprovalStatus, Brand, BrandStatus, SenderApproval, utcnow
from . import texts
from .flow import Reply

log = logging.getLogger(__name__)
MAX_PICK_BRANDS = 12


async def request_approval(bot: Bot, brand: Brand, sender_domain: str, sender: str, subject: str) -> None:
    """Record a pending decision for (sender_domain, brand) and ask the admin. Asks only once per pair."""
    async with db.session() as s:
        if await s.scalar(select(SenderApproval).where(SenderApproval.sender_domain == sender_domain,
                                                       SenderApproval.brand_id == brand.id)):
            return
        approval = SenderApproval(sender_domain=sender_domain, brand_id=brand.id, example_from=sender[:300],
                                  example_subject=subject[:300])
        s.add(approval)
        await s.commit()

    admin = get_settings().admin_chat_id
    if not admin:
        log.warning("sender %s for %s needs approval, but ADMIN_CHAT_ID is not set", sender_domain, brand.name)
        return
    text = texts.ADMIN_APPROVE.format(brand=escape(brand.name_he), sender=escape(sender), subject=escape(subject),
                                      domain=escape(sender_domain))
    await notify.send(bot, admin, text, [[(texts.BTN_APPROVE, f"ap:yes:{approval.id}"),
                                          (texts.BTN_REJECT, f"ap:no:{approval.id}")],
                                         [(texts.BTN_OTHER_BRAND, f"ap:other:{approval.id}")]])


def _trust(brand: Brand, domain: str) -> None:
    if domain not in (brand.trusted_sender_domains or []):
        brand.trusted_sender_domains = [*(brand.trusted_sender_domains or []), domain]


async def decide(approval_id: int, approve: bool) -> Reply:
    async with db.session() as s:
        approval = await s.get(SenderApproval, approval_id)
        if approval is None or approval.status is not ApprovalStatus.PENDING:
            return Reply(texts.ADMIN_ALREADY_DECIDED)
        brand = await s.get(Brand, approval.brand_id)
        approval.status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
        approval.decided_at = utcnow()
        if approve:
            _trust(brand, approval.sender_domain)
        await s.commit()
    log.info("admin %s sender %s for %s", "approved" if approve else "rejected", approval.sender_domain, brand.name)
    template = texts.ADMIN_APPROVED if approve else texts.ADMIN_REJECTED
    return Reply(template.format(domain=escape(approval.sender_domain), brand=escape(brand.name_he)))


async def pick_options(approval_id: int) -> Reply:
    """The admin said it's a different brand: offer waiting brands first, then the rest, newest first."""
    async with db.session() as s:
        approval = await s.get(SenderApproval, approval_id)
        if approval is None or approval.status is not ApprovalStatus.PENDING:
            return Reply(texts.ADMIN_ALREADY_DECIDED)
        brands = (await s.scalars(select(Brand).where(Brand.id != approval.brand_id)
                                  .order_by(Brand.requested_at.desc()))).all()
    brands = sorted(brands, key=lambda b: b.status is not BrandStatus.WAITING)[:MAX_PICK_BRANDS]
    rows = [[(b.name_he, f"ap:pick:{approval_id}:{b.id}")] for b in brands]
    rows.append([(texts.BTN_REJECT, f"ap:no:{approval_id}")])
    return Reply(texts.ADMIN_PICK_BRAND.format(domain=escape(approval.sender_domain)), rows)


async def pick_brand(approval_id: int, brand_id: int) -> Reply:
    """The sender belongs to another brand: reject it for the original brand, approve it for the chosen one."""
    async with db.session() as s:
        approval = await s.get(SenderApproval, approval_id)
        brand = await s.get(Brand, brand_id)
        if approval is None or approval.status is not ApprovalStatus.PENDING or brand is None:
            return Reply(texts.ADMIN_ALREADY_DECIDED)
        approval.status = ApprovalStatus.REJECTED
        approval.decided_at = utcnow()
        other = await s.scalar(select(SenderApproval).where(SenderApproval.sender_domain == approval.sender_domain,
                                                            SenderApproval.brand_id == brand.id))
        if other is None:
            other = SenderApproval(sender_domain=approval.sender_domain, brand_id=brand.id,
                                   example_from=approval.example_from, example_subject=approval.example_subject)
            s.add(other)
        other.status = ApprovalStatus.APPROVED
        other.decided_at = utcnow()
        _trust(brand, approval.sender_domain)
        await s.commit()
    return Reply(texts.ADMIN_APPROVED.format(domain=escape(approval.sender_domain), brand=escape(brand.name_he)))
