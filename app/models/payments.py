from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.base import JSONType, TimestampMixin, utcnow


class Payment(Base, TimestampMixin):
    __tablename__ = "payments"
    __table_args__ = (UniqueConstraint("provider", "provider_ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    provider: Mapped[str] = mapped_column(String(24))  # mtn_momo | airtel_money | cash | card | stub
    provider_ref: Mapped[str] = mapped_column(String(64), index=True)  # OUR uuid, stored BEFORE provider call
    state: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # pending | processing | successful | failed | refunded | reversed
    amount_ugx: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8), default="UGX")
    external_id: Mapped[str | None] = mapped_column(String(64))  # order number, echoed by provider
    payer_msisdn: Mapped[str | None] = mapped_column(String(32))
    failure_reason: Mapped[str | None] = mapped_column(String(255))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    # For MTN: X-Reference-Id is provider_ref; GET status endpoint is the source of truth.


class PaymentEvent(Base):
    """Immutable audit of every provider request/callback/verification."""

    __tablename__ = "payment_events"
    __table_args__ = (UniqueConstraint("provider", "event_uid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id"), index=True)
    provider: Mapped[str] = mapped_column(String(24))
    event_uid: Mapped[str] = mapped_column(String(64))  # dedupe key: callback X-Reference-Id + state, or ours
    event_type: Mapped[str] = mapped_column(String(48))  # request_sent | callback | verified | poll | refund
    payload: Mapped[dict | None] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
