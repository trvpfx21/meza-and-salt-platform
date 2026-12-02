"""Order listing, detail, state transitions, cancellation, support, POS.

Access control (branch isolation + ownership) is applied by load_order_scoped():
customers see only their own orders, staff only their branch, riders only the
orders they are assigned to, owners see everything.
"""
from datetime import timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import ApiError
from app.models.auth import User
from app.models.dispatch import DeliveryAssignment, RiderProfile
from app.models.misc import OrderChatMessage, SupportMessage
from app.models.orders import Order, OrderEvent, OrderItem, SupportTicket
from app.security import Role, assert_branch_scope, get_current_user, require_roles
from app.services import dispatch as dispatch_svc
from app.services.bus import bus
from app.services.pricing import selling_price
from app.utils import iso_utc
from app.services.state_machine import effective_state, now_utc, transition, validate_transition
from app.models.branch import Branch

router = APIRouter(prefix="/api", tags=["orders"])

CASH_METHODS = {"cash", "card"}


def load_order_scoped(db: Session, order_id: int, user: User) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise ApiError(404, "not_found", "Order not found.")
    if user.role == Role.OWNER:
        return order
    if user.role == Role.CUSTOMER:
        if order.customer_id != user.id:
            raise ApiError(403, "not_yours", "Not your order.")
        return order
    if user.role == Role.RIDER:
        if not db.scalar(select(DeliveryAssignment).where(
                DeliveryAssignment.order_id == order.id,
                DeliveryAssignment.rider_id == user.id)):
            raise ApiError(403, "not_assigned", "You are not assigned to this order.")
        return order
    # staff roles: strict branch isolation
    if order.branch_id != user.branch_id:
        raise ApiError(403, "branch_scope", "Cross-branch access denied.")
    return order


def _publish(db: Session, order: Order, event: str, extra: dict | None = None) -> None:
    data = {"order_id": order.id, "order_number": order.order_number,
            "status": order.status, "version": order.version,
            "payment_status": order.payment_status}
    if extra:
        data.update(extra)
    bus.publish(f"order:{order.id}", event, data)
    bus.publish(f"branch:{order.branch_id}", event, data)
    bus.publish(f"user:{order.customer_id}", event, data)
    # The assigned rider must hear about status changes too — otherwise the app
    # only learns "food is ready" on its next manual refresh.
    rider_id = db.scalar(select(DeliveryAssignment.rider_id).where(
        DeliveryAssignment.order_id == order.id,
        DeliveryAssignment.state == "active"))
    if rider_id:
        bus.publish(f"rider:{rider_id}", event, data)


STATUS_LINES = {
    "accepted": "The kitchen accepted your order and started cooking.",
    "preparing": "Your food is being prepared.",
    "ready": "Your order is ready.",
    "out_for_delivery": "A rider picked up your order and is on the way.",
    "delivered": "Delivered — enjoy your meal.",
    "rejected": "The kitchen could not accept this order.",
    "cancelled": "This order was cancelled.",
}


def _customer_line(status: str) -> str:
    return STATUS_LINES.get(status, "Your order was updated.")


class TransitionIn(BaseModel):
    to_status: str
    note: str | None = Field(default=None, max_length=500)
    expected_version: int | None = None
    otp: str | None = None  # pickup/delivery codes


class CancelIn(BaseModel):
    reason: str = Field(min_length=3, max_length=255)


class SupportIn(BaseModel):
    category: str = Field(pattern="^(missing_item|wrong_item|late|payment|other)$")
    message: str = Field(min_length=5, max_length=2000)


class PosOrderItemIn(BaseModel):
    product_id: int
    quantity: int = Field(ge=1, le=99)
    note: str | None = None


class PosOrderIn(BaseModel):
    branch_id: int | None = None  # required when the operator is the owner
    items: list[PosOrderItemIn] = Field(min_length=1)
    payment_method: str = Field(default="cash", pattern="^(cash|card|mtn_momo|at_restaurant)$")
    customer_name: str | None = Field(default=None, max_length=120)


@router.get("/orders")
def list_orders(db: Session = Depends(get_db), user=Depends(get_current_user),
                branch_id: int | None = None, status: str | None = None,
                mine: bool = False):
    q = select(Order).order_by(Order.id.desc()).limit(200)
    if user.role == Role.CUSTOMER or mine:
        q = q.where(Order.customer_id == user.id)
    elif user.role in {Role.BRANCH_STAFF, Role.BRANCH_MANAGER}:
        q = q.where(Order.branch_id == (branch_id or user.branch_id))
        assert_branch_scope(user, branch_id or user.branch_id)
    elif user.role == Role.RIDER:
        assigned = select(DeliveryAssignment.order_id).where(
            DeliveryAssignment.rider_id == user.id, DeliveryAssignment.state.in_(["active", "completed"]))
        q = q.where(Order.id.in_(assigned))
    elif branch_id:
        q = q.where(Order.branch_id == branch_id)
    if status:
        q = q.where(Order.status == status)
    rows = db.execute(q).scalars().all()

    # one query for the whole page: who is riding what right now
    ids = [o.id for o in rows]
    riders: dict[int, int] = {}
    if ids:
        for order_id, rider_id in db.execute(
            select(DeliveryAssignment.order_id, DeliveryAssignment.rider_id).where(
                DeliveryAssignment.order_id.in_(ids),
                DeliveryAssignment.state == "active",
            )
        ):
            riders[order_id] = rider_id
    out = []
    for o in rows:
        item = _summary(o)
        item["assigned_rider_id"] = riders.get(o.id)
        out.append(item)
    return out


@router.get("/branches/{branch_id}/kds/metrics")
def get_kds_metrics(branch_id: int, db: Session = Depends(get_db),
                     user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF))):
    assert_branch_scope(user, branch_id)
    now = now_utc()
    active_orders = db.execute(
        select(Order).where(Order.branch_id == branch_id, Order.status.in_(["placed", "accepted", "preparing"]))
    ).scalars().all()

    preparing_orders = [o for o in active_orders if o.status == "preparing"]
    ready_count = db.scalar(
        select(func.count(Order.id)).where(Order.branch_id == branch_id, Order.status == "ready")
    ) or 0

    delayed_count = 0
    active_order_ids = [o.id for o in active_orders]
    total_items_in_prep = 0
    if active_order_ids:
        total_items_in_prep = db.scalar(
            select(func.sum(OrderItem.quantity)).where(OrderItem.order_id.in_(active_order_ids))
        ) or 0

    for o in active_orders:
        if o.accepted_at and o.prep_time_min:
            acc_at = o.accepted_at.replace(tzinfo=now.tzinfo) if o.accepted_at.tzinfo is None else o.accepted_at
            if now > acc_at + timedelta(minutes=o.prep_time_min):
                delayed_count += 1

    return {
        "branch_id": branch_id,
        "active_orders_count": len(active_orders),
        "preparing_orders_count": len(preparing_orders),
        "ready_orders_count": ready_count,
        "delayed_orders_count": delayed_count,
        "total_items_in_prep": total_items_in_prep,
    }



def _summary(o: Order) -> dict:
    now = now_utc()
    ready_eta = None
    elapsed_prep_min = None
    remaining_prep_min = None
    is_delayed = False

    if o.accepted_at and o.prep_time_min:
        acc_at = o.accepted_at.replace(tzinfo=now.tzinfo) if o.accepted_at.tzinfo is None else o.accepted_at
        eta_dt = acc_at + timedelta(minutes=o.prep_time_min)
        ready_eta = iso_utc(eta_dt)
        if o.status in {"accepted", "preparing"}:
            elapsed_prep_min = round((now - acc_at).total_seconds() / 60.0, 1)
            remaining_prep_min = round((eta_dt - now).total_seconds() / 60.0, 1)
            if now > eta_dt:
                is_delayed = True

    return {
        "id": o.id, "order_number": o.order_number, "branch_id": o.branch_id,
        "status": o.status, "payment_status": o.payment_status,
        "payment_method": o.payment_method, "delivery_type": o.delivery_type,
        "total_ugx": o.total_ugx, "source": o.source, "version": o.version,
        "placed_at": iso_utc(o.placed_at),
        "accepted_at": iso_utc(o.accepted_at),
        "ready_at": iso_utc(o.ready_at),
        "delivered_at": iso_utc(o.delivered_at),
        "prep_time_min": o.prep_time_min,
        "ready_eta": ready_eta,
        "elapsed_prep_min": elapsed_prep_min,
        "remaining_prep_min": remaining_prep_min,
        "is_delayed": is_delayed,
        "customer_note": o.customer_note,
    }


@router.get("/orders/{order_id}")
def get_order(order_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    order = load_order_scoped(db, order_id, user)
    items = db.execute(select(OrderItem).where(OrderItem.order_id == order.id)).scalars().all()
    events = db.execute(select(OrderEvent).where(OrderEvent.order_id == order.id)
                        .order_by(OrderEvent.seq)).scalars().all()
    assignment = db.scalar(select(DeliveryAssignment).where(
        DeliveryAssignment.order_id == order.id, DeliveryAssignment.state == "active"))
    out = _summary(order)
    out.update({
        "items": [{"id": i.id, "product_id": i.product_id, "name": i.name_snapshot,
                   "quantity": i.quantity, "unit_price_ugx": i.unit_price_ugx,
                   "options": i.options_snapshot or [], "note": i.note} for i in items],
        "events": [{"seq": e.seq, "from": e.from_status, "to": e.to_status,
                    "actor_role": e.actor_role, "note": e.note,
                    "at": iso_utc(e.created_at)} for e in events],
        "subtotal_ugx": order.subtotal_ugx, "delivery_fee_ugx": order.delivery_fee_ugx,
        "discount_ugx": order.discount_ugx, "loyalty_earned": order.loyalty_earned,
        "delivery_address": order.delivery_address,
        # straight-line kitchen → drop; the tracking map adds the road route on top
        "distance_m": dispatch_svc.trip_distance_m(order, db.get(Branch, order.branch_id)),
        "assigned_rider_id": assignment.rider_id if assignment else None,
        "pickup_otp": order.pickup_otp if user.role in {Role.BRANCH_STAFF, Role.BRANCH_MANAGER,
                                                        Role.OWNER, Role.RIDER} else None,
        "delivery_otp": order.delivery_otp if order.customer_id == user.id or user.role == Role.RIDER
        else None,
    })
    return out


@router.post("/orders/{order_id}/transition")
def do_transition(order_id: int, payload: TransitionIn, db: Session = Depends(get_db),
                  user=Depends(get_current_user)):
    order = load_order_scoped(db, order_id, user)

    # 1) transition matrix first: an illegal move must be reported as illegal,
    #    not masked by a payment/OTP gate.
    validate_transition(order, payload.to_status, user.role, payload.expected_version)

    # payment gate: goods leave only after verified payment (or cash flow)
    if payload.to_status in {"out_for_delivery", "delivered"}:
        if order.payment_method in {"mtn_momo", "airtel_money", "stub"} and order.payment_status != "paid":
            raise ApiError(409, "payment_required",
                           "Payment must be verified before handover/delivery.")
        if user.role == Role.RIDER:
            assignment = db.scalar(select(DeliveryAssignment).where(
                DeliveryAssignment.order_id == order.id,
                DeliveryAssignment.rider_id == user.id,
                DeliveryAssignment.state == "active"))
            if assignment is None:
                raise ApiError(403, "not_assigned", "You are not assigned to this order.")
            if payload.to_status == "out_for_delivery" and payload.otp != order.pickup_otp:
                raise ApiError(403, "bad_otp", "Pickup code does not match.")
            if payload.to_status == "delivered":
                if payload.otp:
                    if payload.otp != order.delivery_otp:
                        raise ApiError(403, "bad_otp", "Delivery code does not match.")
                elif not (payload.note and len(payload.note.strip()) >= 5):
                    # The rider is the one at the door: they may confirm without the
                    # customer's code, but only by recording why. That keeps a
                    # signed audit trail instead of a silent "delivered".
                    raise ApiError(
                        403, "code_or_reason_required",
                        "Enter the customer's 6-digit code, or record why it could not be provided.",
                    )

    before_status = order.status
    transition(db, order, payload.to_status, user.role, user.id,
               expected_version=payload.expected_version, note=payload.note)

    # COD: cash is collected at the door (same uniform payment_state as paid orders)
    if payload.to_status == "delivered" and order.payment_method == "cash" and order.delivery_type == "delivery":
        order.payment_status = "paid"
        # The rider is now holding company cash until they settle at the branch.
        from app.services.cash import record_collected

        cash_assignment = db.scalar(select(DeliveryAssignment).where(
            DeliveryAssignment.order_id == order.id,
            DeliveryAssignment.state == "active",
        ))
        collector = None
        if cash_assignment is not None:
            collector = cash_assignment.rider_id
        elif user.role == Role.RIDER:
            collector = user.id
        if collector is not None:
            record_collected(db, rider_id=collector, branch_id=order.branch_id,
                             order_id=order.id, amount_ugx=order.total_ugx)
        db.add(OrderEvent(order_id=order.id, seq=(db.scalar(
            select(OrderEvent.seq).where(OrderEvent.order_id == order.id)
            .order_by(OrderEvent.seq.desc()).limit(1)) or 0) + 1,
            from_status="delivered", to_status="delivered", actor_role=user.role,
            actor_id=user.id, note="cash_collected_on_delivery"))

    # side effects
    # Dispatch starts as soon as the branch accepts: the rider is reserved while
    # the kitchen cooks, and picks up the moment the order is ready.
    if payload.to_status == "accepted" and order.delivery_type == "delivery":
        if order.prep_time_min is None:
            from app.config import get_settings

            order.prep_time_min = get_settings().prep_minutes
        if not db.scalar(select(DeliveryAssignment).where(
                DeliveryAssignment.order_id == order.id,
                DeliveryAssignment.state == "active")):
            dispatch_svc.start_dispatch(db, order)

    # `ready` re-opens the search if earlier rounds found nobody
    if payload.to_status == "ready" and order.delivery_type == "delivery":
        if not db.scalar(select(DeliveryAssignment).where(
                DeliveryAssignment.order_id == order.id,
                DeliveryAssignment.state == "active")):
            dispatch_svc.start_dispatch(db, order)
    if payload.to_status == "delivered":
        assignment = db.scalar(select(DeliveryAssignment).where(
            DeliveryAssignment.order_id == order.id, DeliveryAssignment.state == "active"))
        rider_id = assignment.rider_id if assignment else None
        if assignment:
            assignment.state = "completed"
            assignment.delivered_at = now_utc()
            profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == assignment.rider_id))
            if profile:
                profile.total_deliveries += 1
            # acceptance rate, on-time rate, ranking inputs
            dispatch_svc.record_delivery(db, order, assignment.rider_id)
        from app.services.loyalty import award_loyalty

        award_loyalty(db, order)
        # the rider is free again: give them the branch's next waiting order
        if rider_id:
            dispatch_svc.redispatch_waiting(db, order.branch_id)

    # Accountability: who moved this order, from where, and why.
    from app.services import audit as audit_svc
    from app.services import notify

    audit_svc.record(db, user, f"order.{order.status}", "order", order.id, order.branch_id,
                     {"from": before_status, "to": order.status, "note": payload.note,
                      "actor_role": user.role})
    if order.customer_id:
        notify.notify_user(
            db, order.customer_id, "order",
            f"{order.order_number} · {order.status.replace('_', ' ').title()}",
            _customer_line(order.status),
            {"order_id": order.id, "status": order.status},
        )

    db.commit()
    db.refresh(order)
    _publish(db, order, f"order.{order.status}")
    return _summary(order)


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: int, payload: CancelIn, db: Session = Depends(get_db),
                 user=Depends(get_current_user)):
    order = load_order_scoped(db, order_id, user)
    transition(db, order, "cancelled", user.role, user.id, note=payload.reason)
    # release any dispatch work; NEVER touch accepted orders from branch pause logic
    assignment = db.scalar(select(DeliveryAssignment).where(
        DeliveryAssignment.order_id == order.id, DeliveryAssignment.state == "active"))
    if assignment:
        dispatch_svc.cancel_assignment(db, assignment, reason=payload.reason, actor_id=user.id)
    from app.services import audit as audit_svc
    from app.services import notify

    audit_svc.record(db, user, "order.cancelled", "order", order.id, order.branch_id,
                     {"reason": payload.reason, "actor_role": user.role})
    if order.customer_id and order.customer_id != user.id:
        notify.notify_user(db, order.customer_id, "order",
                           f"{order.order_number} · Cancelled",
                           f"The kitchen cancelled this order: {payload.reason}",
                           {"order_id": order.id, "status": "cancelled"})
    db.commit()
    db.refresh(order)
    _publish(db, order, "order.cancelled", {"reason": payload.reason})
    return _summary(order)


@router.post("/orders/{order_id}/support", status_code=201)
def open_support(order_id: int, payload: SupportIn, db: Session = Depends(get_db),
                 user=Depends(get_current_user)):
    order = load_order_scoped(db, order_id, user)
    t = SupportTicket(order_id=order.id, opened_by=user.id, category=payload.category,
                      message=payload.message)
    order.support_state = "open"
    db.add(t)
    db.commit()
    db.refresh(t)
    bus.publish(f"branch:{order.branch_id}", "support.opened",
                {"ticket_id": t.id, "order_id": order.id, "category": t.category})
    return {"id": t.id, "state": t.state}


# --- Customer Support & Care System ----------------------------------------
class TicketCreateIn(BaseModel):
    order_id: int | None = None
    branch_id: int | None = None
    category: str = Field(default="other", pattern="^(missing_item|wrong_order|food_quality|delivery_delay|rider_issue|payment_issue|refund_request|cancellation|other)$")
    message: str = Field(min_length=3, max_length=2000)
    priority: str = Field(default="medium", pattern="^(low|medium|high|urgent)$")


class TicketMessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    is_internal: bool = False


class TicketUpdateIn(BaseModel):
    state: str | None = Field(default=None, pattern="^(open|assigned|in_progress|awaiting_customer|escalated|resolved|closed)$")
    assigned_staff_id: int | None = None
    priority: str | None = Field(default=None, pattern="^(low|medium|high|urgent)$")
    resolution: str | None = None
    internal_notes: str | None = None


class ChatMessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    is_quick_msg: bool = False


@router.get("/support/tickets")
def list_my_tickets(db: Session = Depends(get_db), user=Depends(get_current_user)):
    rows = db.execute(
        select(SupportTicket).where(SupportTicket.opened_by == user.id).order_by(SupportTicket.id.desc())
    ).scalars().all()
    return [{"id": t.id, "ticket_number": t.ticket_number or f"TK{t.id:05d}", "order_id": t.order_id,
             "branch_id": t.branch_id, "category": t.category, "priority": t.priority,
             "state": t.state, "message": t.message, "resolution": t.resolution,
             "created_at": iso_utc(t.created_at)} for t in rows]


@router.post("/support/tickets", status_code=201)
def create_support_ticket(payload: TicketCreateIn, db: Session = Depends(get_db), user=Depends(get_current_user)):
    order = db.get(Order, payload.order_id) if payload.order_id else None
    if order and user.role == Role.CUSTOMER and order.customer_id != user.id:
        raise ApiError(403, "not_yours", "Not your order.")
    branch_id = payload.branch_id or (order.branch_id if order else None)

    t = SupportTicket(
        order_id=order.id if order else None,
        branch_id=branch_id,
        opened_by=user.id,
        category=payload.category,
        priority=payload.priority,
        message=payload.message,
        state="open",
    )
    db.add(t)
    db.flush()
    t.ticket_number = f"TK{t.id:05d}"
    if order:
        order.support_state = "open"
    db.add(SupportMessage(ticket_id=t.id, sender_id=user.id, sender_role=user.role.value, message=payload.message))
    db.commit()
    db.refresh(t)

    if branch_id:
        bus.publish(f"branch:{branch_id}", "support.opened",
                    {"ticket_id": t.id, "ticket_number": t.ticket_number, "order_id": t.order_id, "category": t.category})
    return {"id": t.id, "ticket_number": t.ticket_number, "state": t.state}


@router.get("/support/tickets/all")
def list_all_tickets(status: str | None = None, db: Session = Depends(get_db),
                     user=Depends(require_roles(Role.OWNER))):
    """Owner inbox: every branch's tickets, newest first."""
    q = select(SupportTicket)
    if status:
        q = q.where(SupportTicket.state == status)
    rows = db.execute(q.order_by(SupportTicket.id.desc()).limit(200)).scalars().all()
    people = {u.id: u for u in db.execute(
        select(User).where(User.id.in_({t.opened_by for t in rows} or {-1}))
    ).scalars().all()}
    return [{
        "id": t.id, "ticket_number": t.ticket_number or f"TK{t.id:05d}",
        "order_id": t.order_id, "branch_id": t.branch_id, "category": t.category,
        "priority": t.priority, "message": t.message, "state": t.state,
        "opened_by": t.opened_by,
        "opened_by_name": people[t.opened_by].full_name if t.opened_by in people else "Customer",
        "assigned_staff_id": t.assigned_staff_id,
        "created_at": iso_utc(t.created_at),
    } for t in rows]


@router.patch("/admin/tickets/{ticket_id}")
def owner_update_ticket(ticket_id: int, payload: TicketUpdateIn, db: Session = Depends(get_db),
                        user=Depends(require_roles(Role.OWNER))):
    """Owner inbox works across branches, so it does not take a branch path param."""
    t = db.get(SupportTicket, ticket_id)
    if not t:
        raise ApiError(404, "not_found", "Support ticket not found.")
    if payload.state:
        t.state = payload.state
    if payload.assigned_staff_id is not None:
        t.assigned_staff_id = payload.assigned_staff_id
    if payload.priority:
        t.priority = payload.priority
    if payload.resolution:
        t.resolution = payload.resolution
    if payload.internal_notes:
        t.internal_notes = payload.internal_notes
    if t.order_id and t.state in {"resolved", "closed"}:
        order = db.get(Order, t.order_id)
        if order:
            order.support_state = "resolved"
    db.commit()
    bus.publish(f"user:{t.opened_by}", "support.updated", {"ticket_id": t.id, "state": t.state})
    return {"id": t.id, "state": t.state}


@router.get("/support/tickets/{ticket_id}")
def get_ticket_details(ticket_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    t = db.get(SupportTicket, ticket_id)
    if not t:
        raise ApiError(404, "not_found", "Support ticket not found.")
    if user.role == Role.CUSTOMER and t.opened_by != user.id:
        raise ApiError(403, "not_yours", "Not your ticket.")
    if user.role in {Role.BRANCH_STAFF, Role.BRANCH_MANAGER} and t.branch_id and t.branch_id != user.branch_id:
        raise ApiError(403, "branch_scope", "Cross-branch access denied.")

    msgs_q = select(SupportMessage).where(SupportMessage.ticket_id == t.id)
    if user.role == Role.CUSTOMER:
        msgs_q = msgs_q.where(SupportMessage.is_internal.is_(False))
    msgs = db.execute(msgs_q.order_by(SupportMessage.id)).scalars().all()

    sender_ids = list({m.sender_id for m in msgs} | {t.opened_by})
    users = {u.id: u.full_name for u in db.execute(select(User).where(User.id.in_(sender_ids))).scalars().all()}

    return {
        "id": t.id,
        "ticket_number": t.ticket_number or f"TK{t.id:05d}",
        "order_id": t.order_id,
        "branch_id": t.branch_id,
        "category": t.category,
        "priority": t.priority,
        "state": t.state,
        "opened_by": t.opened_by,
        "opened_by_name": users.get(t.opened_by, "Customer"),
        "assigned_staff_id": t.assigned_staff_id,
        "message": t.message,
        "resolution": t.resolution,
        "internal_notes": t.internal_notes if user.role != Role.CUSTOMER else None,
        "created_at": iso_utc(t.created_at),
        "messages": [
            {
                "id": m.id,
                "sender_id": m.sender_id,
                "sender_name": users.get(m.sender_id, "User"),
                "sender_role": m.sender_role,
                "message": m.message,
                "is_internal": m.is_internal,
                "created_at": iso_utc(m.created_at),
            }
            for m in msgs
        ],
    }


@router.post("/support/tickets/{ticket_id}/messages", status_code=201)
def add_ticket_message(ticket_id: int, payload: TicketMessageIn, db: Session = Depends(get_db), user=Depends(get_current_user)):
    t = db.get(SupportTicket, ticket_id)
    if not t:
        raise ApiError(404, "not_found", "Support ticket not found.")
    if user.role == Role.CUSTOMER and t.opened_by != user.id:
        raise ApiError(403, "not_yours", "Not your ticket.")
    if user.role in {Role.BRANCH_STAFF, Role.BRANCH_MANAGER} and t.branch_id and t.branch_id != user.branch_id:
        raise ApiError(403, "branch_scope", "Cross-branch access denied.")

    is_internal = payload.is_internal if user.role != Role.CUSTOMER else False
    msg = SupportMessage(ticket_id=t.id, sender_id=user.id, sender_role=user.role.value, message=payload.message, is_internal=is_internal)
    db.add(msg)
    if user.role != Role.CUSTOMER and t.state == "awaiting_customer":
        t.state = "in_progress"
    elif user.role == Role.CUSTOMER and t.state in {"resolved", "awaiting_customer"}:
        t.state = "open"
    db.commit()

    event_payload = {"ticket_id": t.id, "sender_role": user.role.value, "message": payload.message}
    bus.publish(f"user:{t.opened_by}", "support.message", event_payload)
    if t.branch_id:
        bus.publish(f"branch:{t.branch_id}", "support.message", event_payload)
    return {"id": msg.id, "ticket_id": t.id}


@router.get("/branches/{branch_id}/tickets")
def list_tickets(branch_id: int, status: str | None = None, db: Session = Depends(get_db),
                 user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF))):
    assert_branch_scope(user, branch_id)
    q = select(SupportTicket).where((SupportTicket.branch_id == branch_id) | (SupportTicket.branch_id.is_(None)))
    if status:
        q = q.where(SupportTicket.state == status)
    rows = db.execute(q.order_by(SupportTicket.id.desc())).scalars().all()
    return [{
        "id": t.id, "ticket_number": t.ticket_number or f"TK{t.id:05d}",
        "order_id": t.order_id, "branch_id": t.branch_id, "category": t.category,
        "priority": t.priority, "message": t.message, "state": t.state,
        "opened_by": t.opened_by, "assigned_staff_id": t.assigned_staff_id,
        "created_at": iso_utc(t.created_at),
    } for t in rows]


@router.patch("/branches/{branch_id}/tickets/{ticket_id}")
def update_ticket(branch_id: int, ticket_id: int, payload: TicketUpdateIn, db: Session = Depends(get_db),
                  user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF))):
    assert_branch_scope(user, branch_id)
    t = db.get(SupportTicket, ticket_id)
    if not t:
        raise ApiError(404, "not_found", "Support ticket not found.")

    if payload.state:
        t.state = payload.state
    if payload.assigned_staff_id is not None:
        t.assigned_staff_id = payload.assigned_staff_id
    if payload.priority:
        t.priority = payload.priority
    if payload.resolution:
        t.resolution = payload.resolution
    if payload.internal_notes:
        t.internal_notes = payload.internal_notes

    if t.order_id and t.state in {"resolved", "closed"}:
        order = db.get(Order, t.order_id)
        if order:
            order.support_state = "resolved"

    db.commit()
    bus.publish(f"user:{t.opened_by}", "support.updated", {"ticket_id": t.id, "state": t.state})
    return {"id": t.id, "state": t.state}


# --- Order Chat (Rider <-> Customer Communication) ---------------------------
@router.get("/orders/{order_id}/chat")
def get_order_chat(order_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    order = db.get(Order, order_id)
    if not order:
        raise ApiError(404, "not_found", "Order not found.")

    is_owner = user.role == Role.OWNER
    is_customer = user.role == Role.CUSTOMER and order.customer_id == user.id
    is_staff = user.role in {Role.BRANCH_STAFF, Role.BRANCH_MANAGER} and order.branch_id == user.branch_id
    assignment = db.scalar(select(DeliveryAssignment).where(DeliveryAssignment.order_id == order.id, DeliveryAssignment.state.in_(["active", "completed"])))
    is_rider = user.role == Role.RIDER and assignment and assignment.rider_id == user.id

    if not (is_owner or is_customer or is_staff or is_rider):
        raise ApiError(403, "not_authorized", "You are not authorized to view chat for this order.")

    rows = db.execute(select(OrderChatMessage).where(OrderChatMessage.order_id == order.id).order_by(OrderChatMessage.id)).scalars().all()
    sender_ids = list({m.sender_id for m in rows})
    users = {u.id: u.full_name for u in db.execute(select(User).where(User.id.in_(sender_ids))).scalars().all()} if sender_ids else {}

    return [{
        "id": m.id, "order_id": m.order_id, "sender_id": m.sender_id,
        "sender_name": users.get(m.sender_id, "User"), "sender_role": m.sender_role,
        "message": m.message, "is_quick_msg": m.is_quick_msg,
        "created_at": iso_utc(m.created_at),
    } for m in rows]


@router.post("/orders/{order_id}/chat", status_code=201)
def send_order_chat_message(order_id: int, payload: ChatMessageIn, db: Session = Depends(get_db), user=Depends(get_current_user)):
    order = db.get(Order, order_id)
    if not order:
        raise ApiError(404, "not_found", "Order not found.")

    is_owner = user.role == Role.OWNER
    is_customer = user.role == Role.CUSTOMER and order.customer_id == user.id
    is_staff = user.role in {Role.BRANCH_STAFF, Role.BRANCH_MANAGER} and order.branch_id == user.branch_id
    assignment = db.scalar(select(DeliveryAssignment).where(DeliveryAssignment.order_id == order.id, DeliveryAssignment.state.in_(["active", "completed"])))
    is_rider = user.role == Role.RIDER and assignment and assignment.rider_id == user.id

    if not (is_owner or is_customer or is_staff or is_rider):
        raise ApiError(403, "not_authorized", "You are not authorized to send messages for this order.")

    msg = OrderChatMessage(order_id=order.id, sender_id=user.id, sender_role=user.role.value, message=payload.message, is_quick_msg=payload.is_quick_msg)
    db.add(msg)
    db.commit()
    db.refresh(msg)

    payload_data = {
        "order_id": order.id, "chat_id": msg.id, "sender_id": user.id,
        "sender_name": user.full_name, "sender_role": user.role.value,
        "message": payload.message, "created_at": iso_utc(msg.created_at)
    }
    bus.publish(f"order:{order.id}", "chat.message", payload_data)
    bus.publish(f"user:{order.customer_id}", "chat.message", payload_data)
    if assignment:
        bus.publish(f"rider:{assignment.rider_id}", "chat.message", payload_data)

    return {"id": msg.id, "order_id": order.id}



# --- POS ---------------------------------------------------------------------
@router.post("/pos/orders", status_code=201)
def pos_create_order(payload: PosOrderIn, db: Session = Depends(get_db),
                     user=Depends(require_roles(Role.BRANCH_STAFF, Role.BRANCH_MANAGER, Role.OWNER))):
    """Counter sale: same order pipeline, source='pos', staff-created (no customer cart)."""
    branch_id = payload.branch_id or user.branch_id
    if branch_id is None:
        raise ApiError(422, "branch_required", "POS order needs a target branch.")
    branch = db.get(Branch, branch_id)
    if branch is None:
        raise ApiError(404, "not_found", "Branch not found.")
    if user.role != Role.OWNER:
        assert_branch_scope(user, branch_id)  # staff POS is locked to their own branch
    if not branch.is_active:
        raise ApiError(409, "branch_closed", "Branch is inactive.")

    from app.models.catalog import Product
    from app.routers.catalog import effective_available
    from app.models.catalog import BranchProductAvailability

    items_out, subtotal = [], 0
    for line in payload.items:
        p = db.scalar(select(Product).where(Product.id == line.product_id,
                                            Product.branch_id == branch_id))
        if p is None or not p.is_active:
            raise ApiError(422, "product_unavailable", f"Product {line.product_id} unavailable.")
        avail = db.scalar(select(BranchProductAvailability).where(
            BranchProductAvailability.branch_id == branch_id,
            BranchProductAvailability.product_id == p.id))
        if not effective_available(avail):
            raise ApiError(409, "product_unavailable", f"{p.name} is unavailable.")
        unit = selling_price(p)
        items_out.append((p, line.quantity, line.note, unit * line.quantity, unit))
        subtotal += unit * line.quantity

    order = Order(
        order_number="pending", branch_id=branch_id,
        customer_id=user.id, source="pos", status="placed",
        payment_status="pending", payment_method=payload.payment_method,
        delivery_type="pickup", subtotal_ugx=subtotal, total_ugx=subtotal,
    )
    db.add(order)
    db.flush()
    order.order_number = f"POS{order.id:06d}"
    for p, qty, note, _, unit in items_out:
        db.add(OrderItem(order_id=order.id, product_id=p.id, name_snapshot=p.name,
                         quantity=qty, unit_price_ugx=unit, note=note))
    db.add(OrderEvent(order_id=order.id, seq=1, from_status=None, to_status="placed",
                      actor_role=user.role, actor_id=user.id, note="pos_sale"))
    db.commit()
    db.refresh(order)
    bus.publish(f"branch:{branch_id}", "order.new",
                {"order_id": order.id, "order_number": order.order_number, "source": "pos"})
    return _summary(order)


@router.post("/pos/orders/{order_id}/collect-cash")
def collect_cash(order_id: int, db: Session = Depends(get_db),
                 user=Depends(require_roles(Role.BRANCH_STAFF, Role.BRANCH_MANAGER, Role.OWNER))):
    order = load_order_scoped(db, order_id, user)
    if order.source != "pos":
        raise ApiError(422, "not_pos", "Only POS orders are collected here.")
    if order.payment_status == "paid":
        raise ApiError(409, "already_paid", "Already collected.")
    from app.services.payments import mark_order_cash_collected

    mark_order_cash_collected(db, order, actor_id=user.id)
    db.commit()
    return {"order_id": order.id, "payment_status": order.payment_status}
