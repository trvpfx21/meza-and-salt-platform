from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.base import JSONType, TimestampMixin


class Branch(Base, TimestampMixin):
    __tablename__ = "branches"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)  # kisementi / ktl-kyanja / palm-village
    name: Mapped[str] = mapped_column(String(120))
    address: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(32))
    latitude: Mapped[float] = mapped_column(Float)      # see docs/08 — approximate until field-verified
    longitude: Mapped[float] = mapped_column(Float)
    coordinate_source: Mapped[str] = mapped_column(String(32), default="approximate_osm_anchor")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    # Operating state machine (ADR: open/paused/scheduled/emergency)
    operating_state: Mapped[str] = mapped_column(String(24), default="open")
    # open | paused | scheduled | emergency_closed
    operating_reason: Mapped[str | None] = mapped_column(String(255))
    state_expires_at: Mapped[datetime | None] = mapped_column(DateTime)  # scheduled reopen / pause lift
    state_changed_at: Mapped[datetime | None] = mapped_column(DateTime)

    delivery_radius_m: Mapped[int] = mapped_column(default=6000)
    timezone: Mapped[str] = mapped_column(String(64), default="Africa/Kampala")


class DeliveryZone(Base):
    __tablename__ = "delivery_zones"
    __table_args__ = (UniqueConstraint("branch_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    fee_ugx: Mapped[int] = mapped_column(default=0)
    min_order_ugx: Mapped[int] = mapped_column(default=0)
    polygon: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class BranchHour(Base, TimestampMixin):
    """One opening window per weekday, in the branch's own clock.

    Minutes since midnight keep the math trivial (and 1440 means midnight).
    A closes value below opens means the window runs past midnight.
    """

    __tablename__ = "branch_hours"
    __table_args__ = (UniqueConstraint("branch_id", "weekday"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    weekday: Mapped[int] = mapped_column(Integer)  # 0 = Monday .. 6 = Sunday
    opens_minute: Mapped[int] = mapped_column(Integer, default=540)   # 09:00
    closes_minute: Mapped[int] = mapped_column(Integer, default=1320)  # 22:00
    is_closed: Mapped[bool] = mapped_column(Boolean, default=False)
