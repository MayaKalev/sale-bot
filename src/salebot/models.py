import enum
from datetime import date, datetime, timezone

from sqlalchemy import JSON, BigInteger, Boolean, Date, DateTime, Enum, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BrandStatus(str, enum.Enum):
    WAITING = "waiting"  # no newsletter has arrived yet
    ACTIVE = "active"    # newsletters arrive from a trusted sender


class Brand(Base):
    __tablename__ = "brands"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    name_he: Mapped[str] = mapped_column(String)
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    website_domain: Mapped[str] = mapped_column(String, unique=True)
    email_tag: Mapped[str] = mapped_column(String, unique=True)
    status: Mapped[BrandStatus] = mapped_column(Enum(BrandStatus, values_callable=lambda e: [m.value for m in e]),
                                                default=BrandStatus.WAITING)
    trusted_sender_domains: Mapped[list] = mapped_column(JSON, default=list)
    requested_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # None for seed brands
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    first_email_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BrandFollow(Base):
    __tablename__ = "brand_follows"
    __table_args__ = (UniqueConstraint("chat_id", "brand_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("users.chat_id", ondelete="CASCADE"))
    brand_id: Mapped[int] = mapped_column(ForeignKey("brands.id", ondelete="CASCADE"))


class TrackedProduct(Base):
    __tablename__ = "tracked_products"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("users.chat_id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    currency: Mapped[str] = mapped_column(String, default="ILS")
    initial_price: Mapped[float] = mapped_column(Float)
    last_price: Mapped[float] = mapped_column(Float)
    lowest_price: Mapped[float] = mapped_column(Float)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PriceHistory(Base):
    __tablename__ = "price_history"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("tracked_products.id", ondelete="CASCADE"))
    price: Mapped[float] = mapped_column(Float)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApprovalStatus(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class SenderApproval(Base):
    """The admin's decision on whether a sender domain may speak for a brand."""
    __tablename__ = "sender_approvals"
    __table_args__ = (UniqueConstraint("sender_domain", "brand_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sender_domain: Mapped[str] = mapped_column(String)
    brand_id: Mapped[int] = mapped_column(ForeignKey("brands.id", ondelete="CASCADE"))
    status: Mapped[ApprovalStatus] = mapped_column(
        Enum(ApprovalStatus, values_callable=lambda e: [m.value for m in e]), default=ApprovalStatus.PENDING)
    example_from: Mapped[str] = mapped_column(Text, default="")
    example_subject: Mapped[str] = mapped_column(Text, default="")
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BrandReminder(Base):
    """Reminders already sent about a brand whose newsletter hasn't arrived (each kind is sent once)."""
    __tablename__ = "brand_reminders"
    __table_args__ = (UniqueConstraint("brand_id", "kind"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    brand_id: Mapped[int] = mapped_column(ForeignKey("brands.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String)  # "day14" | "day30"
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProcessedEmail(Base):
    __tablename__ = "processed_emails"
    message_id: Mapped[str] = mapped_column(String, primary_key=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    is_sale: Mapped[bool] = mapped_column(Boolean, default=False)
    brand_id: Mapped[int | None] = mapped_column(ForeignKey("brands.id"), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)


class SaleEvent(Base):
    __tablename__ = "sale_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    brand_id: Mapped[int] = mapped_column(ForeignKey("brands.id"))
    discount_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    categories: Mapped[list] = mapped_column(JSON, default=list)
    ends_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    email_message_id: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
