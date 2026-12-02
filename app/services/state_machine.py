"""Order and branch operating-state machines (docs/04 ADRs).

Rules enforced here:
* exactly ONE owner class per transition (who may do it)
* terminal states never transition
* optimistic concurrency: caller passes expected_version; mismatch => Conflict
* branch pause/schedule/emergency NEVER cancels active orders — it only gates NEW orders
"""
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models.branch import Branch
from app.models.orders import Order, OrderEvent

# --- order state machine ------------------------------------------------------
TERMINAL = {"delivered", "cancelled", "rejected"}

# (from, to) -> allowed actor roles
TRANSITIONS: dict[tuple[str, str], set[str]] = {
    ("placed", "accepted"): {"branch_staff", "branch_manager", "owner"},
    ("placed", "rejected"): {"branch_staff", "branch_manager", "owner"},
    ("placed", "cancelled"): {"customer", "branch_staff", "branch_manager", "owner"},
    ("accepted", "preparing"): {"branch_staff", "branch_manager", "owner"},
    ("accepted", "cancelled"): {"customer", "branch_staff", "branch_manager", "owner"},
    ("accepted", "rejected"): {"branch_staff", "branch_manager", "owner"},
    ("preparing", "ready"): {"branch_staff", "branch_manager", "owner"},
    ("preparing", "cancelled"): {"branch_staff", "branch_manager", "owner"},
    ("ready", "cancelled"): {"branch_manager", "owner"},
    ("ready", "out_for_delivery"): {"rider", "branch_staff", "branch_manager", "owner"},
    ("out_for_delivery", "delivered"): {"rider", "branch_staff", "branch_manager", "owner"},
    ("ready", "delivered"): {"branch_staff", "branch_manager", "owner"},  # pickup orders / POS handover
}

# Customer may cancel only while the kitchen has not accepted work.
CUSTOMER_CANCEL_STATES = {"placed"}

ALLOWED_CUSTOMER_TRANSITIONS = {
    ("placed", "cancelled"),
    ("accepted", "cancelled"),  # spec: before preparing starts
}


def now_utc() -> datetime:
    return datetime.now(UTC)


def next_order_number(db: Session) -> str:
    count = db.scalar(select(Order.id).order_by(Order.id.desc()).limit(1)) or 0
    return f"MS{count + 1:06d}"


def validate_transition(
    order: Order,
    to_status: str,
    actor_role: str,
    expected_version: int | None = None,
) -> None:
    """Dry-run the matrix WITHOUT mutating — callers gate (payment/OTP) between
    validation and transition so illegal moves are reported as illegal first."""
    if order.status in TERMINAL:
        raise ApiError(409, "order_terminal", f"Order is already {order.status}.")
    if actor_role == "customer" and (order.status, to_status) not in ALLOWED_CUSTOMER_TRANSITIONS:
        raise ApiError(403, "not_allowed", "Customers cannot perform this transition.")
    allowed = TRANSITIONS.get((order.status, to_status))
    if allowed is None:
        raise ApiError(409, "invalid_transition", f"Cannot go from {order.status} to {to_status}.")
    if actor_role not in allowed:
        raise ApiError(403, "not_allowed", f"{actor_role}s cannot move an order to {to_status}.")
    if expected_version is not None and expected_version != order.version:
        raise ApiError(409, "version_conflict", "Order changed since you loaded it.", {"current": order.version})


def transition(
    db: Session,
    order: Order,
    to_status: str,
    actor_role: str,
    actor_id: int | None,
    expected_version: int | None = None,
    note: str | None = None,
    payload: dict | None = None,
) -> Order:
    validate_transition(order, to_status, actor_role, expected_version)

    prev = order.status
    order.status = to_status
    order.version += 1
    ts = now_utc()
    if to_status == "accepted":
        order.accepted_at = ts
    elif to_status == "ready":
        order.ready_at = ts
    elif to_status == "delivered":
        order.delivered_at = ts
    elif to_status in {"cancelled", "rejected"}:
        order.cancelled_at = ts
        order.cancel_reason = note

    if to_status in {"accepted", "preparing"}:
        from app.services.inventory import deduct_inventory_for_order
        deduct_inventory_for_order(db, order)

    seq = (db.scalar(
        select(OrderEvent.seq).where(OrderEvent.order_id == order.id).order_by(OrderEvent.seq.desc()).limit(1)
    ) or 0) + 1
    db.add(
        OrderEvent(
            order_id=order.id, seq=seq, from_status=prev, to_status=to_status,
            actor_role=actor_role, actor_id=actor_id, note=note, payload=payload, created_at=ts,
        )
    )
    db.flush()
    return order


# --- branch operating state machine ------------------------------------------
BRANCH_STATES = {"open", "paused", "scheduled", "emergency_closed"}


def effective_state(branch: Branch, hours=None) -> str:
    """Scheduled/paused states with a past expiry resolve back to 'open' at read time —
    automatic reactivation without a cron job (same idea as product availability).

    With a schedule (`hours` rows), an 'open' branch outside its opening window
    reads as 'closed' — the kitchen closes itself at 22:00 without anybody
    pressing a button. Manual pauses/emergency closes still win, and a branch
    with no schedule behaves exactly as before.
    """
    state = branch.operating_state
    if branch.operating_state in {"scheduled", "paused"} and branch.state_expires_at:
        exp = branch.state_expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        if exp <= now_utc():
            state = "open"
    if hours and state == "open":
        from app.services.hours import is_open_at

        if is_open_at(hours, branch) is False:
            return "closed"
    return state


def is_orderable(branch: Branch, hours=None) -> bool:
    return branch.is_active and effective_state(branch, hours) == "open"


def set_branch_state(
    db: Session,
    branch: Branch,
    state: str,
    reason: str | None,
    expires_at: datetime | None,
    actor_id: int,
) -> Branch:
    if state not in BRANCH_STATES:
        raise ApiError(422, "invalid_state", f"Unknown branch state {state}.")
    if state == "scheduled" and not expires_at:
        raise ApiError(422, "expiry_required", "Scheduled state requires a reopen time.")
    if state in {"open", "paused"} and expires_at is None and state == "paused":
        expires_at = None  # manual resume required

    # NOTE: we deliberately do NOT touch orders here — pausing never cancels (brief rule).
    branch.operating_state = state
    branch.operating_reason = reason
    branch.state_expires_at = expires_at
    branch.state_changed_at = now_utc()
    db.flush()
    return branch
