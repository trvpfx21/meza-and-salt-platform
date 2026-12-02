"""Rider cash (COD) ledger.

Business rule: a rider who collects cash on delivery is holding the company's
money until they hand it over. Every collection and every settlement is an
immutable row, so the rider's balance is always derivable and auditable:

    cash_on_hand = SUM(collected) - SUM(settled)

Riders cannot write settlements themselves — a branch staff member records the
hand-over (that is the control that stops cash walking away).
"""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models.dispatch import RiderCashEntry, RiderProfile


def cash_on_hand(db: Session, rider_id: int) -> int:
    collected = db.scalar(
        select(func.coalesce(func.sum(RiderCashEntry.amount_ugx), 0)).where(
            RiderCashEntry.rider_id == rider_id, RiderCashEntry.kind == "collected"
        )
    ) or 0
    settled = db.scalar(
        select(func.coalesce(func.sum(RiderCashEntry.amount_ugx), 0)).where(
            RiderCashEntry.rider_id == rider_id, RiderCashEntry.kind == "settled"
        )
    ) or 0
    return int(collected) - int(settled)


def record_collected(db: Session, *, rider_id: int, branch_id: int, order_id: int,
                     amount_ugx: int) -> RiderCashEntry:
    """Cash taken at the door — idempotent per order."""
    if amount_ugx <= 0:
        raise ApiError(422, "bad_amount", "Collected amount must be positive.")
    existing = db.scalar(
        select(RiderCashEntry).where(
            RiderCashEntry.order_id == order_id,
            RiderCashEntry.kind == "collected",
        )
    )
    if existing is not None:
        return existing
    entry = RiderCashEntry(
        rider_id=rider_id, branch_id=branch_id, order_id=order_id,
        kind="collected", amount_ugx=amount_ugx,
    )
    db.add(entry)
    db.flush()
    return entry


def record_settlement(db: Session, *, rider_id: int, branch_id: int, amount_ugx: int,
                      actor_id: int, note: str | None = None) -> RiderCashEntry:
    """Staff records cash physically received from the rider."""
    if amount_ugx <= 0:
        raise ApiError(422, "bad_amount", "Settlement amount must be positive.")
    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    if profile is None:
        raise ApiError(404, "not_found", "Rider not found.")
    owed = cash_on_hand(db, rider_id)
    if amount_ugx > owed:
        raise ApiError(
            409, "over_settlement",
            f"Rider is only holding UGX {owed:,}; cannot settle UGX {amount_ugx:,}.",
            {"cash_on_hand_ugx": owed},
        )
    entry = RiderCashEntry(
        rider_id=rider_id, branch_id=branch_id, kind="settled",
        amount_ugx=amount_ugx, recorded_by=actor_id, note=note,
    )
    db.add(entry)
    db.flush()
    return entry


def entries(db: Session, rider_id: int, limit: int = 100) -> list[RiderCashEntry]:
    return db.execute(
        select(RiderCashEntry).where(RiderCashEntry.rider_id == rider_id)
        .order_by(RiderCashEntry.id.desc()).limit(min(limit, 500))
    ).scalars().all()
