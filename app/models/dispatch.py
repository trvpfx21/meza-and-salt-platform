from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.base import JSONType, TimestampMixin, utcnow


class RiderProfile(Base, TimestampMixin):
    __tablename__ = "rider_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True, index=True)
    vehicle_type: Mapped[str] = mapped_column(String(24), default="motorcycle")  # motorcycle|bicycle|car
    approval_status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|approved|suspended
    is_on_duty: Mapped[bool] = mapped_column(Boolean, default=False)
    current_branch_id: Mapped[int | None] = mapped_column(Integer, index=True)  # NULL = unassigned/any
    total_deliveries: Mapped[int] = mapped_column(Integer, default=0)
    rating_avg: Mapped[float] = mapped_column(Float, default=5.0)

    # --- performance (drives dispatch ranking and the manager leaderboard) ---
    offers_received: Mapped[int] = mapped_column(Integer, default=0)     # offers shown to them
    offers_accepted: Mapped[int] = mapped_column(Integer, default=0)
    offers_declined: Mapped[int] = mapped_column(Integer, default=0)
    deliveries_completed: Mapped[int] = mapped_column(Integer, default=0)
    on_time_deliveries: Mapped[int] = mapped_column(Integer, default=0)
    last_offer_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class RiderLocation(Base):
    """Real GPS only. The simulator writes with source='simulated' and is labelled
    everywhere it is displayed — simulated data is never presented as live (brief rule)."""

    __tablename__ = "rider_locations"

    id: Mapped[int] = mapped_column(primary_key=True)
    rider_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(16), default="device")  # device | simulated
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class RiderCashEntry(Base):
    """Immutable cash movement. collected = rider took COD cash at the door,
    settled = rider handed it to the branch. Balance = collected - settled."""

    __tablename__ = "rider_cash_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    rider_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)  # collected | settled
    amount_ugx: Mapped[int] = mapped_column(Integer)
    recorded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class DeliveryOffer(Base):
    """Dispatch round. Expiry drives redispatch; never auto-cancels an accepted order."""

    __tablename__ = "delivery_offers"
    __table_args__ = (UniqueConstraint("order_id", "round"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    round: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # pending | accepted | expired | cancelled
    offered_to: Mapped[list | None] = mapped_column(JSONType, nullable=True)  # rider ids in this round
    declined_by: Mapped[list | None] = mapped_column(JSONType, nullable=True)  # excluded from next round
    expires_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class DeliveryAssignment(Base):
    __tablename__ = "delivery_assignments"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    rider_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    offer_id: Mapped[int | None] = mapped_column(ForeignKey("delivery_offers.id"))
    state: Mapped[str] = mapped_column(String(16), default="active", index=True)
    # active | completed | cancelled (exactly one 'active' per order — enforced in service + partial index)
    accepted_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    picked_up_at: Mapped[datetime | None] = mapped_column(DateTime)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancel_reason: Mapped[str | None] = mapped_column(String(255))
