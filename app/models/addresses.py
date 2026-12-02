from sqlalchemy import Boolean, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.base import TimestampMixin


class CustomerAddress(Base, TimestampMixin):
    """A customer's saved drop-off.

    Keeping the zone next to the address is what removes the guesswork at
    checkout: picking "Home" fills the street line, the pin and the delivery
    zone in one step.
    """

    __tablename__ = "customer_addresses"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    label: Mapped[str] = mapped_column(String(48), default="Home")
    line_text: Mapped[str] = mapped_column(String(500))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    zone_id: Mapped[int | None] = mapped_column(Integer)  # delivery_zones.id, validated on write
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
