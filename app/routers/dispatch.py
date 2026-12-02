"""Rider console + staff dispatch endpoints.

One-active-delivery invariant, offer rounds, expiry/escalation (never auto-cancel)
live in app.services.dispatch — this file is the HTTP surface.
"""
from datetime import UTC, datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.errors import ApiError
from app.models.auth import User
from app.models.branch import Branch
from app.models.dispatch import (
    DeliveryAssignment,
    DeliveryOffer,
    RiderCashEntry,
    RiderLocation,
    RiderProfile,
)
from app.models.orders import Order
from app.routers.orders import load_order_scoped
from app.security import Role, get_current_user, require_roles
from app.services import cash as cash_svc
from app.utils import iso_utc
from app.services import dispatch as svc

router = APIRouter(prefix="/api", tags=["dispatch"])

# Uganda has no DST, so a fixed +03:00 offset is exact and needs no tz database.
EAT = timezone(timedelta(hours=3), "EAT")


def _naive_utc(dt: datetime) -> datetime:
    """DB columns are naive UTC; compare like with like."""
    return (dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)).replace(tzinfo=None)


def rider_pay_ugx(order: Order) -> int:
    """What the rider earns for this delivery.

    Riders are paid a share of the delivery fee the customer was charged, with a
    floor so a short hop is still worth taking. The rule lives in config so the
    owner can tune it without touching code.
    """
    s = get_settings()
    fee = order.delivery_fee_ugx or 0
    return max(s.rider_pay_min_ugx, round(fee * s.rider_pay_share))


class DutyIn(BaseModel):
    on_duty: bool


class GpsIn(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    source: str = Field(default="device", pattern="^(device|simulated)$")


class ManualAssignIn(BaseModel):
    rider_id: int


class RiderBranchIn(BaseModel):
    branch_id: int


class CashSettleIn(BaseModel):
    amount_ugx: int = Field(gt=0, le=10_000_000)
    note: str | None = Field(default=None, max_length=255)


def _entry_out(e: RiderCashEntry) -> dict:
    return {
        "id": e.id, "kind": e.kind, "amount_ugx": e.amount_ugx,
        "order_id": e.order_id, "branch_id": e.branch_id, "note": e.note,
        "recorded_by": e.recorded_by,
        "at": iso_utc(e.created_at),
    }


def _latest_fix(db: Session, rider_id: int) -> RiderLocation | None:
    return db.scalar(
        select(RiderLocation).where(RiderLocation.rider_id == rider_id)
        .order_by(RiderLocation.recorded_at.desc(), RiderLocation.id.desc()).limit(1)
    )


def _rider_or_404(db: Session, user: User) -> RiderProfile:
    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == user.id))
    if profile is None:
        raise ApiError(404, "no_profile", "Rider profile not found.")
    return profile


@router.post("/rider/duty")
def set_duty(payload: DutyIn, db: Session = Depends(get_db), user=Depends(require_roles(Role.RIDER))):
    profile = _rider_or_404(db, user)
    if profile.approval_status != "approved" and payload.on_duty:
        raise ApiError(403, "not_approved", "Rider is not approved yet.")
    profile.is_on_duty = payload.on_duty
    db.flush()
    picked = 0
    if payload.on_duty and profile.current_branch_id:
        # coming online should not wait for the next sweep
        picked = svc.redispatch_waiting(db, profile.current_branch_id)
    db.commit()
    return {"on_duty": profile.is_on_duty, "approval_status": profile.approval_status,
            "redispatch_started": picked}


@router.post("/rider/location")
def push_location(payload: GpsIn, db: Session = Depends(get_db),
                  user=Depends(require_roles(Role.RIDER))):
    """Real device GPS, or an explicitly labelled simulator.

    source='simulated' is stored and surfaced as simulated everywhere (brief rule:
    never present simulated GPS as live)."""
    svc.record_gps(db, user.id, payload.latitude, payload.longitude, source=payload.source)
    db.commit()
    return {"ok": True, "source": payload.source,
            "note": "simulated — not live" if payload.source == "simulated" else "device fix"}


@router.get("/rider/offers")
def my_offers(db: Session = Depends(get_db), user=Depends(require_roles(Role.RIDER))):
    if svc.active_assignment(db, user.id):
        raise ApiError(409, "rider_busy", "Finish your active delivery first.")
    rows = db.execute(select(DeliveryOffer).where(DeliveryOffer.state == "pending")
                      .order_by(DeliveryOffer.id.desc()).limit(50)).scalars().all()
    branches = {b.id: b for b in db.scalars(select(Branch)).all()}
    out = []
    for offer in rows:
        offered = offer.offered_to or []
        # decline entries are {id, at} dicts (older rows were plain ids)
        declined = {(e["id"] if isinstance(e, dict) else e) for e in (offer.declined_by or [])}
        if offered and user.id not in offered:
            continue
        if user.id in declined:
            continue
        order = db.get(Order, offer.order_id)
        # offers now open at acceptance, so preparing orders are offered too
        if order is None or order.status not in svc.DISPATCHABLE:
            continue
        out.append({
            "offer_id": offer.id, "round": offer.round, "order_id": order.id,
            "order_number": order.order_number, "branch_id": order.branch_id,
            "total_ugx": order.total_ugx, "expires_at": iso_utc(offer.expires_at),
            "delivery_address": order.delivery_address,
            "delivery_fee_ugx": order.delivery_fee_ugx,
            "pay_ugx": rider_pay_ugx(order),
            "distance_m": svc.trip_distance_m(order, branches.get(order.branch_id)),
        })
    return out


@router.post("/rider/offers/{offer_id}/accept")
def accept_offer(offer_id: int, db: Session = Depends(get_db),
                 user=Depends(require_roles(Role.RIDER))):
    assignment = svc.claim_offer(db, offer_id, user.id)
    db.commit()
    return {"assignment_id": assignment.id, "order_id": assignment.order_id,
            "state": assignment.state}


@router.post("/rider/offers/{offer_id}/reject")
def reject_offer(offer_id: int, db: Session = Depends(get_db),
                 user=Depends(require_roles(Role.RIDER))):
    svc.reject_offer(db, offer_id, user.id)
    db.commit()
    return {"ok": True, "note": "excluded from the next round; order unaffected"}


@router.get("/rider/active")
def active_delivery(db: Session = Depends(get_db), user=Depends(require_roles(Role.RIDER))):
    profile = _rider_or_404(db, user)
    assignment = svc.active_assignment(db, user.id)
    if assignment is None:
        return {"assignment": None, "is_on_duty": profile.is_on_duty,
                "branch_id": profile.current_branch_id}
    order = db.get(Order, assignment.order_id)
    fix = _latest_fix(db, user.id)
    return {
        "is_on_duty": profile.is_on_duty,
        "branch_id": profile.current_branch_id,
        "last_fix": {
            "latitude": fix.latitude, "longitude": fix.longitude, "source": fix.source,
            "recorded_at": iso_utc(fix.recorded_at),
        } if fix else None,
        "assignment": {
            "id": assignment.id, "state": assignment.state, "order_id": assignment.order_id,
            "accepted_at": iso_utc(assignment.accepted_at),
        },
        "order": {
            "id": order.id, "order_number": order.order_number, "status": order.status,
            "branch_id": order.branch_id, "delivery_address": order.delivery_address,
            "total_ugx": order.total_ugx, "payment_status": order.payment_status,
            "delivery_type": order.delivery_type,
            "delivery_fee_ugx": order.delivery_fee_ugx, "pay_ugx": rider_pay_ugx(order),
            "distance_m": svc.trip_distance_m(order, db.get(Branch, order.branch_id)),
            "delivery_lat": order.delivery_lat, "delivery_lon": order.delivery_lon,
            "prep_time_min": order.prep_time_min,
            "ready_eta": iso_utc(order.accepted_at + timedelta(
                minutes=order.prep_time_min))
            if (order.accepted_at and order.prep_time_min) else None
        } if order else None,
        "pickup_otp": order.pickup_otp if order else None,
    }


@router.post("/rider/assignments/{assignment_id}/release")
def release_assignment(assignment_id: int, payload: dict, db: Session = Depends(get_db),
                       user=Depends(require_roles(Role.RIDER))):
    assignment = db.get(DeliveryAssignment, assignment_id)
    if assignment is None or assignment.rider_id != user.id:
        raise ApiError(404, "not_found", "Assignment not found.")
    svc.cancel_assignment(db, assignment, reason=str(payload.get("reason", "rider released")),
                          actor_id=user.id)
    db.commit()
    return {"ok": True, "note": "order returned to dispatch; order status unchanged"}


# --- rider cash wallet --------------------------------------------------------
@router.get("/rider/cash")
def my_cash(db: Session = Depends(get_db), user=Depends(require_roles(Role.RIDER))):
    """What the rider is currently holding in cash (COD), and its history."""
    profile = _rider_or_404(db, user)
    rows = cash_svc.entries(db, user.id)
    return {
        "cash_on_hand_ugx": cash_svc.cash_on_hand(db, user.id),
        "branch_id": profile.current_branch_id,
        "entries": [_entry_out(e) for e in rows],
    }


@router.get("/rider/stats")
def my_stats(db: Session = Depends(get_db), user=Depends(require_roles(Role.RIDER))):
    """The rider's own dashboard: deliveries, earnings, history, standing.

    Earnings are derived from the completed deliveries assigned to this rider —
    never from client input. "Today" is the Kampala (EAT) calendar day.
    """
    profile = _rider_or_404(db, user)
    now_local = datetime.now(EAT)
    day_start = _naive_utc(now_local.replace(hour=0, minute=0, second=0, microsecond=0))
    week_start = day_start - timedelta(days=now_local.weekday())

    rows = db.execute(
        select(DeliveryAssignment, Order)
        .join(Order, Order.id == DeliveryAssignment.order_id)
        .where(DeliveryAssignment.rider_id == user.id)
        .order_by(DeliveryAssignment.accepted_at.desc())
    ).all()

    branches = {b.id: b for b in db.scalars(select(Branch)).all()}
    history, totals = [], {"today": 0, "week": 0, "all": 0}
    count_today = count_week = 0
    ledger: list[tuple[datetime, int]] = []

    for a, order in rows:
        if order.status != "delivered":
            continue
        done = a.delivered_at or order.delivered_at
        done_naive = _naive_utc(done) if done else None
        pay = rider_pay_ugx(order)
        branch = branches.get(order.branch_id)
        distance = None
        if branch and order.delivery_lat is not None and order.delivery_lon is not None:
            distance = round(svc.haversine_m(branch.latitude, branch.longitude,
                                             order.delivery_lat, order.delivery_lon))
        totals["all"] += pay
        if done_naive:
            ledger.append((done_naive, pay))
            if done_naive >= day_start:
                totals["today"] += pay
                count_today += 1
            if done_naive >= week_start:
                totals["week"] += pay
                count_week += 1
        history.append({
            "order_id": order.id, "order_number": order.order_number,
            "completed_at": iso_utc(done), "address": order.delivery_address,
            "pay_ugx": pay, "payment_method": order.payment_method,
            "payment_status": order.payment_status,
            "distance_m": distance,
            "branch_name": branch.name if branch else None,
        })

    # last seven Kampala days, oldest first — the bar chart on the earnings screen
    daily = []
    for offset in range(6, -1, -1):
        day_local = (now_local - timedelta(days=offset)).replace(hour=0, minute=0, second=0, microsecond=0)
        day_start = _naive_utc(day_local)
        day_end = day_start + timedelta(days=1)
        rows_today = [(done, pay) for done, pay in ledger if day_start <= done < day_end]
        daily.append({
            "date": day_local.date().isoformat(),
            "label": day_local.strftime("%a"),
            "earnings_ugx": sum(pay for _, pay in rows_today),
            "deliveries": len(rows_today),
        })

    fleet = fleet_rows(db, profile.current_branch_id) if profile.current_branch_id else []
    mine = next((r for r in fleet if r["user_id"] == user.id), None)

    perf = svc.rider_performance_stats(db, user.id)

    return {
        "is_on_duty": profile.is_on_duty,
        "branch_id": profile.current_branch_id,
        "deliveries_total": profile.deliveries_completed,
        "deliveries_today": count_today,
        "deliveries_week": count_week,
        "earnings_today_ugx": totals["today"],
        "earnings_week_ugx": totals["week"],
        "earnings_total_ugx": totals["all"],
        "cash_on_hand_ugx": cash_svc.cash_on_hand(db, user.id),
        "offers_received": profile.offers_received,
        "offers_accepted": profile.offers_accepted,
        "offers_declined": profile.offers_declined,
        "acceptance_rate": mine["acceptance_rate"] if mine else svc.acceptance_rate(profile),
        "on_time_rate": mine["on_time_rate"] if mine else None,
        "avg_delivery_time_min": perf.get("avg_delivery_time_min"),
        "score": mine["score"] if mine else 0.0,
        "rank": mine["rank"] if mine else None,
        "fleet_size": len(fleet),
        "pay_rule": {
            "share": get_settings().rider_pay_share,
            "min_ugx": get_settings().rider_pay_min_ugx,
        },
        "daily": daily,
        "history": history[:30],
    }


@router.put("/rider/branch")
def set_my_branch(payload: RiderBranchIn, db: Session = Depends(get_db),
                  user=Depends(require_roles(Role.RIDER))):
    """A new rider claims their home branch once; after that a manager owns it."""
    profile = _rider_or_404(db, user)
    if db.get(Branch, payload.branch_id) is None:
        raise ApiError(404, "not_found", "Branch not found.")
    if profile.current_branch_id and profile.current_branch_id != payload.branch_id:
        raise ApiError(409, "assigned_by_manager",
                       "Your branch is assigned by the branch manager.")
    profile.current_branch_id = payload.branch_id
    db.commit()
    return {"branch_id": profile.current_branch_id}


# --- live tracking ------------------------------------------------------------
@router.get("/orders/{order_id}/track")
def track(order_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Map payload for the tracking screen. Coordinates are only ever real data:
    a rider fix carries its source and age so the UI can label a simulator."""
    order = load_order_scoped(db, order_id, user)
    branch = db.get(Branch, order.branch_id)
    assignment = svc.active_assignment_for_order(db, order.id)
    rider = db.get(User, assignment.rider_id) if assignment else None
    fix = _latest_fix(db, rider.id) if rider else None
    now = svc.now_utc()
    age = None
    if fix is not None:
        rec = fix.recorded_at if fix.recorded_at.tzinfo else fix.recorded_at.replace(tzinfo=now.tzinfo)
        age = int((now - rec).total_seconds())
    return {
        "order_id": order.id,
        "order_number": order.order_number,
        "status": order.status,
        "payment_status": order.payment_status,
        "branch": {"id": branch.id, "name": branch.name, "latitude": branch.latitude,
                   "longitude": branch.longitude, "address": branch.address} if branch else None,
        "dropoff": {"address": order.delivery_address, "latitude": order.delivery_lat,
                    "longitude": order.delivery_lon},
        "rider": {"id": rider.id, "name": rider.full_name.split(" ")[0]} if rider else None,
        "rider_location": {
            "latitude": fix.latitude, "longitude": fix.longitude,
            "source": fix.source, "age_seconds": age,
        } if fix else None,
    }


# --- staff dispatch -----------------------------------------------------------
@router.get("/orders/{order_id}/dispatch")
def dispatch_status(order_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    order = load_order_scoped(db, order_id, user)
    offers = db.execute(select(DeliveryOffer).where(DeliveryOffer.order_id == order.id)
                        .order_by(DeliveryOffer.round)).scalars().all()
    assignment = db.scalar(select(DeliveryAssignment).where(
        DeliveryAssignment.order_id == order.id, DeliveryAssignment.state == "active"))
    return {
        "order_id": order.id, "status": order.status,
        "offers": [{"id": o.id, "round": o.round, "state": o.state,
                    "offered_to": o.offered_to or [], "declined_by": o.declined_by or [],
                    "expires_at": iso_utc(o.expires_at)} for o in offers],
        "active_assignment": {"id": assignment.id, "rider_id": assignment.rider_id} if assignment else None,
    }


@router.post("/orders/{order_id}/dispatch/start")
def start(order_id: int, db: Session = Depends(get_db),
          user=Depends(require_roles(Role.BRANCH_STAFF, Role.BRANCH_MANAGER, Role.OWNER))):
    order = load_order_scoped(db, order_id, user)
    offer = svc.start_dispatch(db, order)
    db.commit()
    return {"offer_id": offer.id, "round": offer.round, "offered_to": offer.offered_to or []}


@router.post("/orders/{order_id}/dispatch/manual")
def manual(order_id: int, payload: ManualAssignIn, db: Session = Depends(get_db),
           user=Depends(require_roles(Role.BRANCH_STAFF, Role.BRANCH_MANAGER, Role.OWNER))):
    """Force-assign a specific rider (bypasses offer rounds)."""
    order = load_order_scoped(db, order_id, user)
    assignment = svc.manual_assign(db, order, payload.rider_id)
    db.commit()
    return {"assignment_id": assignment.id, "rider_id": payload.rider_id}


@router.post("/internal/dispatch/tick")
def tick(order_id: int, db: Session = Depends(get_db),
         user=Depends(require_roles(Role.BRANCH_STAFF, Role.BRANCH_MANAGER, Role.OWNER))):
    """Expiry/escalation sweep. In production a beat job calls the service directly."""
    order = load_order_scoped(db, order_id, user)
    result = svc.tick(db, order.id)
    db.commit()
    return {"order_id": order.id, "result": result}


@router.get("/riders")
def list_riders(db: Session = Depends(get_db),
                user=Depends(require_roles(Role.BRANCH_STAFF, Role.BRANCH_MANAGER, Role.OWNER))):
    rows = db.execute(select(RiderProfile)).scalars().all()
    out = []
    for r in rows:
        u = db.get(User, r.user_id)
        out.append({
            "user_id": r.user_id, "name": u.full_name if u else "?",
            "approval_status": r.approval_status, "is_on_duty": r.is_on_duty,
            "current_branch_id": r.current_branch_id, "total_deliveries": r.total_deliveries,
            "rating_avg": r.rating_avg,
        })
    return out


@router.get("/branches/{branch_id}/riders")
def branch_riders(branch_id: int, db: Session = Depends(get_db),
                  user=Depends(require_roles(Role.BRANCH_STAFF, Role.BRANCH_MANAGER, Role.OWNER))):
    """Riders registered to this branch, with the cash each one is holding."""
    from app.security import assert_branch_scope

    assert_branch_scope(user, branch_id)
    profiles = db.execute(
        select(RiderProfile).where(RiderProfile.current_branch_id == branch_id)
    ).scalars().all()
    out = []
    for p in profiles:
        u = db.get(User, p.user_id)
        out.append({
            "user_id": p.user_id, "name": u.full_name if u else "?", "phone": u.phone if u else None,
            "approval_status": p.approval_status, "is_on_duty": p.is_on_duty,
            "total_deliveries": p.total_deliveries,
            "cash_on_hand_ugx": cash_svc.cash_on_hand(db, p.user_id),
        })
    return out


@router.post("/branches/{branch_id}/riders/{rider_id}/cash/settle")
def settle_cash(branch_id: int, rider_id: int, payload: CashSettleIn,
                db: Session = Depends(get_db),
                user=Depends(require_roles(Role.BRANCH_STAFF, Role.BRANCH_MANAGER, Role.OWNER))):
    """Staff confirm they physically received cash from the rider."""
    from app.security import assert_branch_scope

    assert_branch_scope(user, branch_id)
    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    if profile is None or profile.current_branch_id != branch_id:
        raise ApiError(404, "not_found", "Rider does not work at this branch.")
    entry = cash_svc.record_settlement(
        db, rider_id=rider_id, branch_id=branch_id, amount_ugx=payload.amount_ugx,
        actor_id=user.id, note=payload.note,
    )
    db.commit()
    return {"entry": _entry_out(entry), "cash_on_hand_ugx": cash_svc.cash_on_hand(db, rider_id)}


@router.post("/branches/{branch_id}/riders/{rider_id}/branch")
def assign_rider_branch(branch_id: int, rider_id: int, db: Session = Depends(get_db),
                        user=Depends(require_roles(Role.BRANCH_MANAGER, Role.OWNER))):
    """Manager moves a rider to this branch. Dispatch follows this assignment."""
    from app.security import assert_branch_scope

    assert_branch_scope(user, branch_id)
    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    if profile is None:
        raise ApiError(404, "not_found", "Rider not found.")
    profile.current_branch_id = branch_id
    db.commit()
    return {"rider_id": rider_id, "branch_id": branch_id}


def fleet_rows(db: Session, branch_id: int) -> list[dict]:
    """Ranked fleet for one branch. Shared by the manager leaderboard and the
    rider's own dashboard, so a rider always sees the same rank their manager does."""
    profiles = db.execute(
        select(RiderProfile).where(RiderProfile.current_branch_id == branch_id)
    ).scalars().all()

    rows = []
    for p in profiles:
        u = db.get(User, p.user_id)
        acc = svc.acceptance_rate(p)
        on_time = round(p.on_time_deliveries / p.deliveries_completed, 3) if p.deliveries_completed else None
        volume = min(p.deliveries_completed / 20, 1.0)
        score = round(0.60 * acc + 0.25 * (on_time if on_time is not None else acc) + 0.15 * volume, 4)
        rows.append({
            "user_id": p.user_id,
            "name": u.full_name if u else "?",
            "phone": u.phone if u else None,
            "is_on_duty": p.is_on_duty,
            "offers_received": p.offers_received,
            "offers_accepted": p.offers_accepted,
            "offers_declined": p.offers_declined,
            "acceptance_rate": acc,
            "deliveries_completed": p.deliveries_completed,
            "on_time_deliveries": p.on_time_deliveries,
            "on_time_rate": on_time,
            "cash_on_hand_ugx": cash_svc.cash_on_hand(db, p.user_id),
            "score": score,
        })
    rows.sort(key=lambda r: (r["score"], r["deliveries_completed"]), reverse=True)
    for i, r in enumerate(rows, start=1):
        r["rank"] = i
    return rows


@router.get("/branches/{branch_id}/riders/leaderboard")
def riders_leaderboard(branch_id: int, db: Session = Depends(get_db),
                       user=Depends(require_roles(Role.BRANCH_STAFF, Role.BRANCH_MANAGER,
                                                  Role.OWNER))):
    """Performance ranking for this branch's fleet.

    score = 60% acceptance rate + 25% on-time rate + 15% volume (capped at 20
    deliveries) so behaviour dominates but a busy rider is not penalised.
    Recomputed on every read, so the order moves as riders work.
    """
    from app.security import assert_branch_scope

    assert_branch_scope(user, branch_id)
    return fleet_rows(db, branch_id)


@router.get("/branches/{branch_id}/fleet-map")
def fleet_map(branch_id: int, db: Session = Depends(get_db),
              user=Depends(require_roles(Role.BRANCH_STAFF, Role.BRANCH_MANAGER, Role.OWNER))):
    """Live picture of the branch: where each online rider is, and every drop
    still in flight. The dashboard redraws this on `rider.location` events."""
    from app.security import assert_branch_scope

    assert_branch_scope(user, branch_id)
    now = datetime.now(UTC)
    riders = []
    for profile in db.execute(
        select(RiderProfile).where(RiderProfile.current_branch_id == branch_id)
    ).scalars().all():
        u = db.get(User, profile.user_id)
        fix = _latest_fix(db, profile.user_id)
        age = None
        if fix is not None:
            recorded = fix.recorded_at if fix.recorded_at.tzinfo else fix.recorded_at.replace(tzinfo=UTC)
            age = int((now - recorded).total_seconds())
        assignment = svc.active_assignment(db, profile.user_id)
        riders.append({
            "user_id": profile.user_id,
            "name": u.full_name if u else "?",
            "is_on_duty": profile.is_on_duty,
            "busy": assignment is not None,
            "order_id": assignment.order_id if assignment else None,
            "latitude": fix.latitude if fix else None,
            "longitude": fix.longitude if fix else None,
            "source": fix.source if fix else None,
            "age_seconds": age,
            "stale": age is None or age > svc.GPS_STALE_SECONDS,
        })

    branch = db.get(Branch, branch_id)
    drops = []
    for order, assignment in db.execute(
        select(Order, DeliveryAssignment)
        .join(DeliveryAssignment, DeliveryAssignment.order_id == Order.id)
        .where(Order.branch_id == branch_id,
               DeliveryAssignment.state == "active",
               Order.status.in_(["accepted", "preparing", "ready", "out_for_delivery"]))
    ).all():
        rider_fix = _latest_fix(db, assignment.rider_id)
        drops.append({
            "order_id": order.id, "order_number": order.order_number,
            "status": order.status, "rider_id": assignment.rider_id,
            "latitude": order.delivery_lat, "longitude": order.delivery_lon,
            "address": order.delivery_address,
            # kitchen → drop, and rider → drop for the live "x km to go" on the board
            "distance_m": svc.trip_distance_m(order, branch),
            "remaining_m": (svc.remaining_distance_m(order, rider_fix.latitude,
                                                     rider_fix.longitude)
                            if rider_fix else None),
        })
    return {
        "branch": {"id": branch_id, "name": branch.name if branch else None,
                   "latitude": branch.latitude if branch else None,
                   "longitude": branch.longitude if branch else None},
        "riders": riders,
        "drops": drops,
    }


@router.get("/branches/{branch_id}/dispatch/available-riders")
def available_riders(branch_id: int, db: Session = Depends(get_db),
                     user=Depends(require_roles(Role.BRANCH_STAFF, Role.BRANCH_MANAGER,
                                                Role.OWNER))):
    """Riders a dispatcher may pick from right now (online, free, this branch),
    best first, with distance from the kitchen and their acceptance rate."""
    from app.security import assert_branch_scope

    assert_branch_scope(user, branch_id)
    out = []
    for c in svc.candidate_riders(db, branch_id):
        u = db.get(User, c["user_id"])
        out.append({**c, "name": u.full_name if u else "?", "phone": u.phone if u else None})
    return out
