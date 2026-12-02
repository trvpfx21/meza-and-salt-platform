"""Loyalty: earn on delivery, convert points into checkout coupons.

Awarding happens exactly once per order (unique check on reason+order_id) when the
order is delivered — never on placement, so cancelled orders earn nothing.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.misc import LoyaltyAccount, LoyaltyTransaction, Promotion
from app.models.orders import Order
from app.services.state_machine import now_utc

POINTS_TO_UGX = 100  # 1 point = 100 UGX of discount when converted


def award_loyalty(db: Session, order: Order) -> int:
    if order.loyalty_earned <= 0:
        return 0
    existing = db.scalar(select(LoyaltyTransaction).where(
        LoyaltyTransaction.order_id == order.id,
        LoyaltyTransaction.reason == "order_earn"))
    if existing:
        return 0
    acct = db.scalar(select(LoyaltyAccount).where(LoyaltyAccount.user_id == order.customer_id))
    if acct is None:
        acct = LoyaltyAccount(user_id=order.customer_id, points=0)
        db.add(acct)
        db.flush()
    acct.points += order.loyalty_earned
    db.add(LoyaltyTransaction(
        user_id=order.customer_id, delta=order.loyalty_earned, reason="order_earn",
        order_id=order.id, balance_after=acct.points,
    ))
    db.flush()
    return order.loyalty_earned


def redeem_points(db: Session, user_id: int, points: int) -> Promotion:
    """Convert points into a single-use fixed-amount coupon usable at checkout."""
    if points <= 0:
        raise ValueError("points must be positive")
    acct = db.scalar(select(LoyaltyAccount).where(LoyaltyAccount.user_id == user_id))
    if acct is None or acct.points < points:
        raise ValueError("insufficient points")
    acct.points -= points
    from datetime import timedelta

    promo = Promotion(
        code=f"LOYAL{user_id}{int(now_utc().timestamp()) % 100000}",
        name=f"Loyalty redemption ({points} pts)",
        kind="fixed", value=points * POINTS_TO_UGX,
        active_from=now_utc(), active_to=now_utc() + timedelta(days=30),
        is_active=True, max_redemptions=1, per_user_limit=1,
    )
    db.add(promo)
    db.flush()
    db.add(LoyaltyTransaction(
        user_id=user_id, delta=-points, reason="order_redeem",
        order_id=None, balance_after=acct.points,
    ))
    db.flush()
    return promo
