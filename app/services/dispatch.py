"""Dispatch — offer rounds that start when the BRANCH ACCEPTS and never give up.

Industry shape (KFC/Deliveroo/DoorDash class systems, docs/09):
1. filter  — approved, on duty, registered to this branch, not already busy
2. score   — acceptance rate, then distance to the kitchen, then idle time
3. offer   — one round to the ranked candidates, with an expiry
4. retry   — decline/timeout re-offers immediately; a rider who declined can be
             tried again after DECLINE_COOLDOWN_MIN minutes
5. escalate — after ALERT_AFTER_ROUNDS the branch is alerted every round, but the
             search CONTINUES. An unassigned order is never cancelled and is never
             secretly handed to a rider of another branch.

The order itself is never cancelled by this module.
"""
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models.branch import Branch
from app.models.dispatch import DeliveryAssignment, DeliveryOffer, RiderLocation, RiderProfile
from app.models.orders import Order
from app.services.bus import bus
from app.services.state_machine import now_utc

# An order may be dispatched as soon as the branch accepts it (owner rule): the
# rider is reserved while the kitchen cooks and picks up the moment it is ready.
DISPATCHABLE = {"accepted", "preparing", "ready"}

OFFER_TIMEOUT_SECONDS = 20
DECLINE_COOLDOWN_MIN = 3
ALERT_AFTER_ROUNDS = 3
GPS_STALE_SECONDS = 120


# --- geo ----------------------------------------------------------------------
def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    from math import asin, cos, radians, sin, sqrt

    r = 6371000.0
    p1, p2 = radians(lat1), radians(lat2)
    dp = radians(lat2 - lat1)
    dl = radians(lon2 - lon1)
    a = sin(dp / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2
    return 2 * r * asin(sqrt(a))


def trip_distance_m(order, branch) -> int | None:
    """Straight-line kitchen → drop-off distance, in metres.

    Lives in the service so the offer sheet, the job card, the customer's order
    page and the branch board all read the same number. None when either pin is
    missing — callers say "unknown" rather than inventing a distance.
    """
    if branch is None or order.delivery_lat is None or order.delivery_lon is None:
        return None
    return round(haversine_m(branch.latitude, branch.longitude,
                             order.delivery_lat, order.delivery_lon))


def remaining_distance_m(order, latitude, longitude) -> int | None:
    """How far the rider's current fix still is from the drop-off (straight line)."""
    if latitude is None or longitude is None:
        return None
    if order.delivery_lat is None or order.delivery_lon is None:
        return None
    return round(haversine_m(latitude, longitude,
                             order.delivery_lat, order.delivery_lon))


def _latest_fix(db: Session, rider_id: int) -> RiderLocation | None:
    return db.scalar(
        select(RiderLocation).where(RiderLocation.rider_id == rider_id)
        .order_by(RiderLocation.recorded_at.desc(), RiderLocation.id.desc()).limit(1)
    )


def _fix_age_seconds(fix: RiderLocation) -> int:
    rec = fix.recorded_at if fix.recorded_at.tzinfo else fix.recorded_at.replace(tzinfo=UTC)
    return int((now_utc() - rec).total_seconds())


def acceptance_rate(profile: RiderProfile) -> float:
    """New riders start at 1.0 so they are not buried before their first offer."""
    if profile.offers_received <= 0:
        return 1.0
    return round(profile.offers_accepted / profile.offers_received, 3)


def rider_score(profile: RiderProfile, distance_m: float | None, radius_m: int) -> float:
    """0..1 blend used to order candidates: behaviour (60%) + proximity (40%)."""
    closeness = 0.5
    if distance_m is not None and radius_m:
        closeness = max(0.0, 1.0 - min(distance_m / radius_m, 1.0))
    return round(0.6 * acceptance_rate(profile) + 0.4 * closeness, 4)


# --- state --------------------------------------------------------------------
def active_assignment(db: Session, rider_id: int) -> DeliveryAssignment | None:
    return db.scalar(
        select(DeliveryAssignment).where(
            DeliveryAssignment.rider_id == rider_id,
            DeliveryAssignment.state == "active",
        )
    )


def active_assignment_for_order(db: Session, order_id: int) -> DeliveryAssignment | None:
    return db.scalar(
        select(DeliveryAssignment).where(
            DeliveryAssignment.order_id == order_id,
            DeliveryAssignment.state == "active",
        )
    )


def offer_is_live(offer: DeliveryOffer | None) -> bool:
    """A round is live only while it is pending AND has not passed its deadline."""
    if offer is None or offer.state != "pending":
        return False
    exp = offer.expires_at if offer.expires_at.tzinfo else offer.expires_at.replace(tzinfo=UTC)
    return exp > now_utc()


def _latest_offer(db: Session, order_id: int) -> DeliveryOffer | None:
    return db.scalar(
        select(DeliveryOffer).where(DeliveryOffer.order_id == order_id)
        .order_by(DeliveryOffer.round.desc(), DeliveryOffer.id.desc())
    )


def _busy_rider_ids(db: Session) -> set[int]:
    return set(
        db.execute(
            select(DeliveryAssignment.rider_id).where(DeliveryAssignment.state == "active")
        ).scalars()
    )


def _cooldown_excludes(offer: DeliveryOffer | None) -> set[int]:
    """Riders who declined recently are skipped; after the cooldown they are fair game."""
    if offer is None:
        return set()
    cutoff = now_utc() - timedelta(minutes=DECLINE_COOLDOWN_MIN)
    out = set()
    for entry in (offer.declined_by or []):
        # entries are plain ids (older rows) or {id, at} dicts
        if isinstance(entry, dict):
            at = entry.get("at")
            if at:
                ts = datetime.fromisoformat(at)
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
                if ts > cutoff:
                    out.add(int(entry["id"]))
            else:
                out.add(int(entry["id"]))
        else:
            out.add(int(entry))
    return out


def candidate_riders(db: Session, branch_id: int, exclude: set[int] | None = None) -> list[dict]:
    """Eligible riders for this branch, best first. Used by offers AND manual assignment."""
    branch = db.get(Branch, branch_id)
    radius = (branch.delivery_radius_m if branch else 6000) or 6000
    exclude = exclude or set()
    busy = _busy_rider_ids(db)

    profiles = db.execute(
        select(RiderProfile).where(
            RiderProfile.approval_status == "approved",
            RiderProfile.is_on_duty.is_(True),
            RiderProfile.current_branch_id == branch_id,
        )
    ).scalars().all()

    out = []
    for p in profiles:
        if p.user_id in busy or p.user_id in exclude:
            continue
        fix = _latest_fix(db, p.user_id)
        distance = None
        stale = True
        if fix is not None:
            stale = _fix_age_seconds(fix) > GPS_STALE_SECONDS
            if branch is not None:
                distance = haversine_m(branch.latitude, branch.longitude,
                                       fix.latitude, fix.longitude)
        out.append({
            "user_id": p.user_id,
            "distance_m": round(distance) if distance is not None else None,
            "acceptance_rate": acceptance_rate(p),
            "deliveries": p.deliveries_completed,
            "gps_stale": stale,
            "score": rider_score(p, distance, radius),
        })
    out.sort(key=lambda r: (r["score"], r["deliveries"]), reverse=True)
    return out


# --- dispatch -----------------------------------------------------------------
def start_dispatch(db: Session, order: Order) -> DeliveryOffer:
    """Open (or reopen) an offer round. Idempotent while a round is pending."""
    if order.status not in DISPATCHABLE:
        raise ApiError(409, "not_dispatchable",
                       f"Order is {order.status}; dispatch starts once the branch accepts.")
    if active_assignment_for_order(db, order.id):
        raise ApiError(409, "already_assigned", "Order already has an active delivery.")

    existing = _latest_offer(db, order.id)
    if offer_is_live(existing):
        return existing

    rnd = (existing.round + 1) if existing else 1
    exclude = _cooldown_excludes(existing)
    candidates = candidate_riders(db, order.branch_id, exclude=exclude)

    # An offer counts as "received" once per rider per ORDER, not once per round:
    # re-offering the same job after a quiet kitchen minute must not inflate the
    # denominator and quietly wreck a good rider's acceptance rate. Collect the
    # earlier rounds BEFORE inserting this one, otherwise everyone looks "seen".
    seen_before: set[int] = set()
    for prior in db.execute(
        select(DeliveryOffer).where(DeliveryOffer.order_id == order.id)
    ).scalars():
        seen_before |= set(prior.offered_to or [])

    offer = DeliveryOffer(
        order_id=order.id, round=rnd, state="pending",
        offered_to=[c["user_id"] for c in candidates],
        declined_by=list((existing.declined_by if existing else []) or []),
        expires_at=now_utc() + timedelta(seconds=OFFER_TIMEOUT_SECONDS),
    )
    db.add(offer)
    db.flush()

    for c in candidates:
        profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == c["user_id"]))
        if profile is not None:
            if c["user_id"] not in seen_before:
                profile.offers_received += 1
            profile.last_offer_at = now_utc()

    bus.publish(f"order:{order.id}", "dispatch.started",
                {"offer_id": offer.id, "round": rnd, "candidates": len(candidates)})
    bus.publish(f"branch:{order.branch_id}", "dispatch.searching",
                {"order_id": order.id, "round": rnd, "candidates": len(candidates)})
    from app.services.notify import notify_user

    for rider_id in offer.offered_to:
        bus.publish(f"rider:{rider_id}", "dispatch.offer",
                    {"offer_id": offer.id, "order_id": order.id,
                     "order_number": order.order_number, "total_ugx": order.total_ugx,
                     "address": order.delivery_address})
        # A rider with the app closed still needs to see the offer on return.
        notify_user(db, rider_id, "dispatch", "New delivery offer",
                    f"{order.order_number} · UGX {order.total_ugx:,} · "
                    f"{order.delivery_address or 'pickup'}",
                    {"order_id": order.id, "offer_id": offer.id})

    if not candidates and rnd >= ALERT_AFTER_ROUNDS:
        _alert_branch(db, order, rnd)
    return offer


def _alert_branch(db: Session, order: Order, rnd: int) -> None:
    from app.models.misc import Notification

    # The search keeps running, but a dispatcher does not need the same order
    # shouting every round: one alert per order per 10 minutes.
    recent = db.scalar(
        select(Notification.id).where(
            Notification.branch_id == order.branch_id,
            Notification.topic == "dispatch",
            Notification.created_at > now_utc() - timedelta(minutes=10),
            Notification.body.contains(order.order_number),
        ).limit(1)
    )
    if recent:
        return

    db.add(Notification(
        user_id=None, branch_id=order.branch_id, topic="dispatch", channel="in_app",
        title="No rider available",
        body=(f"Order {order.order_number} has had {rnd} rounds with no rider. "
              f"Search continues — assign manually if it is urgent."),
        data={"order_id": order.id},
    ))
    bus.publish(f"branch:{order.branch_id}", "dispatch.escalated",
                {"order_id": order.id, "round": rnd})


def claim_offer(db: Session, offer_id: int, rider_id: int) -> DeliveryAssignment:
    """Atomic claim: one rider per order, one active delivery per rider."""
    offer = db.get(DeliveryOffer, offer_id)
    if offer is None:
        raise ApiError(404, "not_found", "Offer not found.")
    if offer.state != "pending":
        raise ApiError(409, "offer_closed", "Offer is no longer available.")
    exp = offer.expires_at if offer.expires_at.tzinfo else offer.expires_at.replace(tzinfo=UTC)
    if exp <= now_utc():
        offer.state = "expired"
        db.flush()
        raise ApiError(409, "offer_expired", "Offer expired.")

    order = db.scalar(select(Order).where(Order.id == offer.order_id).with_for_update())
    if order is None:
        raise ApiError(404, "not_found", "Order not found.")
    if order.status not in DISPATCHABLE:
        raise ApiError(409, "wrong_state", "Order is not available for pickup.")
    if active_assignment_for_order(db, order.id):
        raise ApiError(409, "already_assigned", "Another rider already holds this delivery.")
    if active_assignment(db, rider_id):
        raise ApiError(409, "rider_busy", "You already have an active delivery.")

    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    if profile is None or profile.approval_status != "approved":
        raise ApiError(403, "not_approved", "Rider is not approved.")
    if profile.current_branch_id != order.branch_id:
        raise ApiError(403, "wrong_branch", "This order belongs to another branch.")

    assignment = DeliveryAssignment(order_id=order.id, rider_id=rider_id, offer_id=offer.id)
    offer.state = "accepted"
    db.add(assignment)
    profile.offers_accepted += 1
    db.flush()

    for other in db.execute(
        select(DeliveryOffer).where(DeliveryOffer.order_id == order.id,
                                    DeliveryOffer.state == "pending")
    ).scalars():
        other.state = "cancelled"

    bus.publish(f"order:{order.id}", "dispatch.assigned",
                {"rider_id": rider_id, "assignment_id": assignment.id})
    bus.publish(f"rider:{rider_id}", "dispatch.yours",
                {"assignment_id": assignment.id, "order_id": order.id})
    bus.publish(f"branch:{order.branch_id}", "dispatch.assigned",
                {"order_id": order.id, "rider_id": rider_id})
    bus.publish(f"user:{order.customer_id}", "dispatch.assigned",
                {"order_id": order.id, "rider_id": rider_id})
    from app.services.notify import notify_user

    notify_user(db, rider_id, "dispatch", "Delivery assigned",
                f"{order.order_number} is yours — collect it from the kitchen.",
                {"order_id": order.id, "assignment_id": assignment.id})
    return assignment


def reject_offer(db: Session, offer_id: int, rider_id: int) -> None:
    """Decline: recorded against the rider's acceptance rate; the search goes on.

    A rider who is offered the same order again after the cooldown keeps the
    incentive to accept, and the order is never cancelled.
    """
    offer = db.get(DeliveryOffer, offer_id)
    if offer is None:
        raise ApiError(404, "not_found", "Offer not found.")
    if offer.state != "pending":
        raise ApiError(409, "offer_closed", "Offer is no longer available.")

    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    if profile is not None:
        profile.offers_declined += 1

    declined = list(offer.declined_by or [])
    declined.append({"id": rider_id, "at": now_utc().isoformat()})
    offer.declined_by = declined
    offer.state = "declined" if len(offer.offered_to or []) <= 1 else offer.state
    db.flush()

    order = db.get(Order, offer.order_id)
    if order is None or order.status not in DISPATCHABLE or active_assignment_for_order(db, order.id):
        return

    # hand straight to the next ranked rider instead of waiting for the clock
    offer.state = "expired"
    db.flush()
    start_dispatch(db, order)


def tick(db: Session, order_id: int) -> str:
    """Expiry sweep — called by the dispatch worker and by tests.

    Returns: 'pending' | 'redispatched' | 'alerted' | 'assigned' | 'missing' | 'inactive'
    The order is never cancelled and the search never stops.
    """
    order = db.get(Order, order_id)
    if order is None:
        return "missing"
    if order.status not in DISPATCHABLE:
        return "inactive"
    if active_assignment_for_order(db, order.id):
        return "assigned"

    offer = _latest_offer(db, order.id)
    if offer is not None and offer.state == "pending":
        exp = offer.expires_at if offer.expires_at.tzinfo else offer.expires_at.replace(tzinfo=UTC)
        if exp > now_utc():
            return "pending"
        offer.state = "expired"
        db.flush()

    new_offer = start_dispatch(db, order)
    if new_offer.round >= ALERT_AFTER_ROUNDS and not new_offer.offered_to:
        _alert_branch(db, order, new_offer.round)
        return "alerted"
    return "redispatched"


def redispatch_waiting(db: Session, branch_id: int, limit: int = 5) -> int:
    """A rider just became free/online: hand them the branch's waiting orders.

    This is what keeps the loop alive without a human touching anything.
    """
    rows = db.execute(
        select(Order).where(
            Order.branch_id == branch_id,
            Order.status.in_(list(DISPATCHABLE)),
        ).order_by(Order.accepted_at, Order.id).limit(limit)
    ).scalars().all()
    started = 0
    for order in rows:
        if active_assignment_for_order(db, order.id):
            continue
        if offer_is_live(_latest_offer(db, order.id)):
            continue
        start_dispatch(db, order)
        started += 1
    return started


def manual_assign(db: Session, order: Order, rider_id: int) -> DeliveryAssignment:
    """Dispatcher override (bypasses the offer round, keeps the audit trail)."""
    if order.status not in DISPATCHABLE:
        raise ApiError(409, "not_dispatchable",
                       f"Order is {order.status}; dispatch starts once the branch accepts.")
    if active_assignment_for_order(db, order.id):
        raise ApiError(409, "already_assigned", "Order already has an active delivery.")
    if active_assignment(db, rider_id):
        raise ApiError(409, "rider_busy", "Rider already has an active delivery.")
    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    if profile is None or profile.approval_status != "approved":
        raise ApiError(403, "not_approved", "Rider is not approved.")
    if profile.current_branch_id != order.branch_id:
        raise ApiError(403, "wrong_branch", "Rider is registered to another branch.")

    offer = _latest_offer(db, order.id)
    assignment = DeliveryAssignment(order_id=order.id, rider_id=rider_id,
                                    offer_id=offer.id if offer else None)
    db.add(assignment)
    for o in db.execute(
        select(DeliveryOffer).where(DeliveryOffer.order_id == order.id,
                                    DeliveryOffer.state == "pending")
    ).scalars():
        o.state = "cancelled"
    db.flush()
    bus.publish(f"order:{order.id}", "dispatch.assigned",
                {"rider_id": rider_id, "manual": True})
    bus.publish(f"user:{order.customer_id}", "dispatch.assigned",
                {"order_id": order.id, "rider_id": rider_id, "manual": True})
    bus.publish(f"rider:{rider_id}", "dispatch.yours",
                {"assignment_id": assignment.id, "order_id": order.id})
    return assignment


def record_delivery(db: Session, order: Order, rider_id: int) -> None:
    """Update the rider's track record when a delivery completes."""
    from app.config import get_settings

    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    if profile is None:
        return
    profile.deliveries_completed += 1
    budget = get_settings().on_time_minutes
    if order.ready_at and order.delivered_at:
        ready = order.ready_at if order.ready_at.tzinfo else order.ready_at.replace(tzinfo=UTC)
        done = (order.delivered_at if order.delivered_at.tzinfo
                else order.delivered_at.replace(tzinfo=UTC))
        if (done - ready) <= timedelta(minutes=budget):
            profile.on_time_deliveries += 1


def record_gps(db: Session, rider_id: int, lat: float, lon: float, source: str = "device") -> None:
    if source not in {"device", "simulated"}:
        raise ApiError(422, "invalid_source", "source must be 'device' or 'simulated'.")
    if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        raise ApiError(422, "invalid_coordinates", "Latitude/longitude out of range.")

    last = _latest_fix(db, rider_id)
    if last is not None and source == "device":
        last_time = last.recorded_at.replace(tzinfo=UTC) if last.recorded_at.tzinfo is None else last.recorded_at
        dt = (now_utc() - last_time).total_seconds()
        dt_effective = max(dt, 0.1)  # floor at 0.1s to prevent div-by-zero or bypassing instant jumps
        dist = haversine_m(last.latitude, last.longitude, lat, lon)
        speed_m_s = dist / dt_effective
        if speed_m_s > 41.67:  # > 150 km/h noise jump threshold
            raise ApiError(422, "gps_noise_spike", "Unrealistic GPS location jump detected.")

    db.add(RiderLocation(rider_id=rider_id, latitude=lat, longitude=lon,
                         source=source, recorded_at=now_utc()))
    assignment = active_assignment(db, rider_id)
    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    payload = {"lat": lat, "lon": lon, "source": source, "rider_id": rider_id,
               "recorded_at": now_utc().isoformat()}
    if assignment:
        bus.publish(f"order:{assignment.order_id}", "rider.location", payload)
    if profile and profile.current_branch_id:
        bus.publish(f"branch:{profile.current_branch_id}", "rider.location", payload)
    db.flush()


def rider_performance_stats(db: Session, rider_id: int) -> dict:
    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    if profile is None:
        return {}

    completed = profile.deliveries_completed
    on_time = profile.on_time_deliveries
    rate = round(on_time / completed, 3) if completed > 0 else 1.0

    assignments = db.execute(
        select(DeliveryAssignment).where(
            DeliveryAssignment.rider_id == rider_id,
            DeliveryAssignment.state == "completed",
        )
    ).scalars().all()

    durations = []
    for a in assignments:
        order = db.get(Order, a.order_id)
        if order and order.ready_at and order.delivered_at:
            ready = order.ready_at.replace(tzinfo=UTC) if order.ready_at.tzinfo is None else order.ready_at
            deliv = order.delivered_at.replace(tzinfo=UTC) if order.delivered_at.tzinfo is None else order.delivered_at
            durations.append((deliv - ready).total_seconds() / 60.0)

    avg_deliv_min = round(sum(durations) / len(durations), 1) if durations else None

    return {
        "rider_id": rider_id,
        "deliveries_completed": completed,
        "on_time_deliveries": on_time,
        "on_time_rate": rate,
        "avg_delivery_time_min": avg_deliv_min,
        "offers_received": profile.offers_received,
        "offers_accepted": profile.offers_accepted,
        "acceptance_rate": acceptance_rate(profile),
    }


def cancel_assignment(db: Session, assignment: DeliveryAssignment, reason: str,
                      actor_id: int) -> None:
    if assignment.state != "active":
        raise ApiError(409, "not_active", "Assignment is not active.")
    assignment.state = "cancelled"
    assignment.cancelled_at = now_utc()
    assignment.cancel_reason = reason
    db.flush()
    bus.publish(f"order:{assignment.order_id}", "dispatch.released",
                {"reason": reason, "by": actor_id})
    released = db.get(Order, assignment.order_id)
    if released is not None:
        bus.publish(f"user:{released.customer_id}", "dispatch.released",
                    {"order_id": released.id, "reason": reason})
    # put the order back in the pool immediately
    order = db.get(Order, assignment.order_id)
    if order is not None and order.status in DISPATCHABLE:
        start_dispatch(db, order)
