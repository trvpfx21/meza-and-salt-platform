from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.base import JSONType, TimestampMixin, utcnow


class Cart(Base, TimestampMixin):
    __tablename__ = "carts"
    __table_args__ = (UniqueConstraint("customer_id", "branch_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    delivery_type: Mapped[str] = mapped_column(String(16), default="delivery")  # delivery | pickup
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("delivery_zones.id"))
    note: Mapped[str | None] = mapped_column(String(500))


class CartItem(Base, TimestampMixin):
    __tablename__ = "cart_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    cart_id: Mapped[int] = mapped_column(ForeignKey("carts.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    unit_price_ugx: Mapped[int] = mapped_column(Integer)  # snapshot at add-time; revalidated at quote
    selected_options: Mapped[list | None] = mapped_column(JSONType)  # [{option_id, name, delta}]
    note: Mapped[str | None] = mapped_column(String(255))


class Order(Base, TimestampMixin):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_number: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), unique=True)  # checkout de-dup
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    source: Mapped[str] = mapped_column(String(16), default="web")  # web | pos | kds | api

    status: Mapped[str] = mapped_column(String(24), default="placed", index=True)
    # placed|accepted|preparing|ready|out_for_delivery|delivered|rejected|cancelled
    payment_status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    # pending|paid|failed|refunded|refunding|cash_on_delivery|at_restaurant
    payment_method: Mapped[str | None] = mapped_column(String(24))  # mtn_momo | airtel_money | cash | card

    delivery_type: Mapped[str] = mapped_column(String(16), default="delivery")
    delivery_address: Mapped[str | None] = mapped_column(String(500))
    delivery_lat: Mapped[float | None] = mapped_column(Float)
    delivery_lon: Mapped[float | None] = mapped_column(Float)
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("delivery_zones.id"))
    customer_note: Mapped[str | None] = mapped_column(String(500))

    subtotal_ugx: Mapped[int] = mapped_column(Integer, default=0)
    delivery_fee_ugx: Mapped[int] = mapped_column(Integer, default=0)
    discount_ugx: Mapped[int] = mapped_column(Integer, default=0)
    total_ugx: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="UGX")
    loyalty_earned: Mapped[int] = mapped_column(Integer, default=0)

    version: Mapped[int] = mapped_column(Integer, default=1)  # optimistic concurrency (ADR)
    # kitchen timing
    prep_time_min: Mapped[int | None] = mapped_column(Integer)
    pickup_otp: Mapped[str | None] = mapped_column(String(12))    # shown to staff; rider handover code
    delivery_otp: Mapped[str | None] = mapped_column(String(12))  # shared with customer; rider must enter
    placed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime)
    ready_at: Mapped[datetime | None] = mapped_column(DateTime)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancel_reason: Mapped[str | None] = mapped_column(String(255))

    support_state: Mapped[str] = mapped_column(String(24), default="none")  # none|open|resolved


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    name_snapshot: Mapped[str] = mapped_column(String(255))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price_ugx: Mapped[int] = mapped_column(Integer)
    options_snapshot: Mapped[list | None] = mapped_column(JSONType)
    note: Mapped[str | None] = mapped_column(String(255))


class OrderEvent(Base):
    """Append-only transition log; per-order seq drives WebSocket replay."""

    __tablename__ = "order_events"
    __table_args__ = (UniqueConstraint("order_id", "seq"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    from_status: Mapped[str | None] = mapped_column(String(24))
    to_status: Mapped[str] = mapped_column(String(24))
    actor_role: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(String(500))
    payload: Mapped[dict | None] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SupportTicket(Base, TimestampMixin):
    __tablename__ = "support_tickets"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_number: Mapped[str] = mapped_column(String(32), unique=True, index=True, default="")
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), index=True)
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), index=True)
    opened_by: Mapped[int] = mapped_column(Integer, index=True)
    category: Mapped[str] = mapped_column(String(48))  # missing_item | wrong_order | food_quality | delivery_delay | rider_issue | payment_issue | refund_request | cancellation | other
    priority: Mapped[str] = mapped_column(String(16), default="medium")  # low | medium | high | urgent
    assigned_staff_id: Mapped[int | None] = mapped_column(Integer, index=True)
    message: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(24), default="open", index=True)  # open | assigned | in_progress | awaiting_customer | escalated | resolved | closed
    resolution: Mapped[str | None] = mapped_column(Text)
    internal_notes: Mapped[str | None] = mapped_column(Text)

