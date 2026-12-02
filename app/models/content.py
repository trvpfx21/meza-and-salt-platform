"""Owner-editable content for the storefront.

Only what the owner genuinely controls lives here: the hero carousel slides that
greet a customer on the home page. A slide may point at a product (so the price
and image stay truthful) and carries the seller's own copy and badge.
"""
from sqlalchemy import Boolean, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.base import TimestampMixin


class HeroSlide(Base, TimestampMixin):
    __tablename__ = "hero_slides"

    id: Mapped[int] = mapped_column(primary_key=True)
    # NULL = shown on every branch's storefront; otherwise one branch only
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), index=True)
    title: Mapped[str] = mapped_column(String(120))
    blurb: Mapped[str | None] = mapped_column(String(240))
    badge: Mapped[str | None] = mapped_column(String(40))  # e.g. "20% off", "New"
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"))
    image_url: Mapped[str | None] = mapped_column(String(500))
    sort: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
