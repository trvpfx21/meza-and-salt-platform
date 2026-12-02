"""Dish pricing: the list price and any owner-set discount.

A discount is a percentage with an optional expiry. Only this module decides
what a customer pays, so the menu, cart, reorder and POS all agree.
"""
from datetime import datetime

from app.models.catalog import Product
from app.services.state_machine import now_utc


def active_discount_percent(product: Product, now: datetime | None = None) -> int:
    """0 when there is no discount, or the sale has ended."""
    pct = int(product.discount_percent or 0)
    if pct <= 0:
        return 0
    ends = product.discount_ends_at
    if ends is not None:
        if ends.tzinfo is None:
            ends = ends.replace(tzinfo=(now or now_utc()).tzinfo)
        if ends <= (now or now_utc()):
            return 0
    return max(0, min(90, pct))


def selling_price(product: Product, now: datetime | None = None) -> int:
    """What the customer is charged for one unit, before options."""
    pct = active_discount_percent(product, now)
    if not pct:
        return int(product.price_ugx)
    # round to the nearest 100 UGX: nobody prices a shawarma at 11,880
    discounted = product.price_ugx * (100 - pct) / 100
    return max(100, int(round(discounted / 100.0)) * 100)
