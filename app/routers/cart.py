"""Cart, server-side quote and idempotent checkout.

Hard rules (docs/04/05):
* prices and totals are ALWAYS computed server-side from the DB — the client's
  numbers are advisory only; a mismatch returns 422 price_changed (tamper-proof)
* checkout re-validates branch operating state and per-branch product availability
* one order per Idempotency-Key: replays return the original order
"""
import secrets
from datetime import datetime

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import ApiError
from app.models.auth import User
from app.models.branch import Branch, BranchHour, DeliveryZone
from app.models.catalog import BranchProductAvailability, Option, OptionGroup, Product
from app.models.misc import CouponRedemption, Promotion
from app.models.orders import Cart, CartItem, Order, OrderEvent, OrderItem
from app.routers.catalog import effective_available
from app.security import Role, get_current_user, require_roles
from app.services.bus import bus
from app.services.pricing import selling_price
from app.services.state_machine import effective_state, is_orderable, now_utc

router = APIRouter(prefix="/api", tags=["cart"])

LOYALTY_PER_UGX = 1000  # 1 point per 1,000 UGX spent


class AddItemIn(BaseModel):
    branch_id: int
    product_id: int
    quantity: int = Field(default=1, ge=1, le=50)
    option_ids: list[int] = []
    note: str | None = Field(default=None, max_length=255)


class PatchItemIn(BaseModel):
    quantity: int = Field(ge=1, le=50)


class QuoteIn(BaseModel):
    branch_id: int
    delivery_type: str = Field(default="delivery", pattern="^(delivery|pickup)$")
    zone_id: int | None = None
    promo_code: str | None = None


class CheckoutIn(QuoteIn):
    delivery_address: str | None = Field(default=None, max_length=500)
    delivery_lat: float | None = None
    delivery_lon: float | None = None
    customer_note: str | None = Field(default=None, max_length=500)
    payment_method: str = Field(default="mtn_momo", pattern="^(mtn_momo|airtel_money|cash|card|stub)$")


# --- helpers ------------------------------------------------------------------
def _get_cart(db: Session, user_id: int, branch_id: int, create: bool = True) -> Cart | None:
    cart = db.scalar(select(Cart).where(Cart.customer_id == user_id, Cart.branch_id == branch_id))
    if cart is None and create:
        cart = Cart(customer_id=user_id, branch_id=branch_id)
        db.add(cart)
        db.flush()
    return cart


def _branch_hours(db: Session, branch_id: int) -> list[BranchHour]:
    return db.execute(select(BranchHour).where(BranchHour.branch_id == branch_id)).scalars().all()


def _option_map(db: Session, option_ids: list[int]) -> dict[int, Option]:
    if not option_ids:
        return {}
    rows = db.execute(select(Option).where(Option.id.in_(option_ids))).scalars().all()
    return {o.id: o for o in rows}


def _validate_and_price(db: Session, branch_id: int, items: list[CartItem]) -> tuple[int, list[str]]:
    """Returns (subtotal_ugx, problems[]). Prices come from the DB, never the client."""
    problems: list[str] = []
    subtotal = 0
    for item in items:
        product = db.get(Product, item.product_id)
        if product is None or not product.is_active or product.branch_id != branch_id:
            problems.append(f"product_{item.product_id}_unavailable")
            continue
        avail = db.scalar(select(BranchProductAvailability).where(
            BranchProductAvailability.branch_id == branch_id,
            BranchProductAvailability.product_id == product.id))
        if not effective_available(avail):
            problems.append(f"{product.name} is currently unavailable")
            continue

        groups = db.execute(select(OptionGroup).where(OptionGroup.product_id == product.id)).scalars().all()
        group_map = {g.id: g for g in groups}
        group_counts: dict[int, int] = {g.id: 0 for g in groups}

        price = selling_price(product)
        for sel in (item.selected_options or []):
            opt_id = int(sel.get("option_id", 0))
            opt = db.get(Option, opt_id)
            if opt is None or not opt.is_active or opt.group_id not in group_map:
                problems.append(f"option_unavailable:{opt_id}")
                continue
            group_counts[opt.group_id] += 1
            price += opt.price_delta_ugx

        for g in groups:
            count = group_counts[g.id]
            min_req = g.min_select if g.min_select > 0 else (1 if g.required else 0)
            if count < min_req:
                problems.append(f"option_group_required:{g.name}")
            if g.max_select > 0 and count > g.max_select:
                problems.append(f"option_group_exceeded:{g.name}")

        if item.unit_price_ugx != price:
            problems.append(f"price_changed:{product.name}")
            item.unit_price_ugx = price  # adopt current price (client must re-quote)
        subtotal += price * item.quantity
    return subtotal, problems


def _apply_promo(db: Session, promo: Promotion | None, user_id: int, branch_id: int,
                 subtotal: int, fee: int) -> tuple[int, int, str | None]:
    """Returns (discount_ugx, fee_after, error)."""
    if promo is None:
        return 0, fee, None
    if not promo.is_active:
        return 0, fee, "promo_inactive"
    if promo.branch_id not in (None, branch_id):
        return 0, fee, "promo_other_branch"
    if promo.min_subtotal_ugx and subtotal < promo.min_subtotal_ugx:
        return 0, fee, "promo_min_not_met"
    now = now_utc()
    for boundary, label in ((promo.active_from, "not_started"), (promo.active_to, "expired")):
        if boundary:
            b = boundary if boundary.tzinfo else boundary.replace(tzinfo=now.tzinfo)
            if (label == "not_started" and now < b) or (label == "expired" and now > b):
                return 0, fee, f"promo_{label}"
    if promo.max_redemptions is not None:
        from sqlalchemy import func

        count = db.scalar(select(func.count(CouponRedemption.id)).where(
            CouponRedemption.promotion_id == promo.id)) or 0
        if count >= promo.max_redemptions:
            return 0, fee, "promo_exhausted"
    if promo.per_user_limit is not None:
        from sqlalchemy import func

        mine = db.scalar(select(func.count(CouponRedemption.id)).where(
            CouponRedemption.promotion_id == promo.id,
            CouponRedemption.user_id == user_id)) or 0
        if mine >= promo.per_user_limit:
            return 0, fee, "promo_user_limit"

    if promo.kind == "percent":
        discount = min(subtotal, subtotal * promo.value // 100)
        return discount, fee, None
    if promo.kind == "fixed":
        return min(subtotal, promo.value), fee, None
    if promo.kind == "free_delivery":
        return 0, 0, None
    return 0, fee, "promo_unknown_kind"


def compute_totals(db: Session, user_id: int, branch_id: int, items: list[CartItem],
                   delivery_type: str, zone_id: int | None, promo_code: str | None) -> dict:
    subtotal, problems = _validate_and_price(db, branch_id, items)

    fee = 0
    min_order = 0
    if delivery_type == "delivery":
        zone = db.get(DeliveryZone, zone_id) if zone_id else None
        if zone is None or zone.branch_id != branch_id or not zone.is_active:
            problems.append("delivery_zone_required")
        else:
            fee = zone.fee_ugx
            min_order = zone.min_order_ugx
            if subtotal and subtotal < zone.min_order_ugx:
                problems.append(f"minimum_order_{zone.min_order_ugx}")

    promo = None
    if promo_code:
        promo = db.scalar(select(Promotion).where(Promotion.code == promo_code.strip().upper()))
        if promo is None:
            problems.append("promo_not_found")

    discount, fee, promo_err = _apply_promo(db, promo, user_id, branch_id, subtotal, fee)
    if promo_err:
        problems.append(promo_err)

    total = max(0, subtotal + fee - discount)
    return {
        "subtotal_ugx": subtotal, "delivery_fee_ugx": fee, "discount_ugx": discount,
        "total_ugx": total, "currency": "UGX", "problems": problems,
        "loyalty_to_earn": subtotal // LOYALTY_PER_UGX,
        "min_order_ugx": min_order,
        "to_minimum_ugx": max(0, min_order - subtotal),
        "promo_id": promo.id if promo and not promo_err else None,
        # enough for the cart to confirm what it applied (a free-delivery code has no discount line)
        "promo_code": promo.code if promo and not promo_err else None,
        "promo_kind": promo.kind if promo and not promo_err else None,
    }


# --- cart endpoints -----------------------------------------------------------
@router.get("/cart")
def get_cart(branch_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    cart = _get_cart(db, user.id, branch_id, create=False)
    if cart is None:
        return {"branch_id": branch_id, "items": [], "subtotal_ugx": 0}
    items = db.execute(select(CartItem).where(CartItem.cart_id == cart.id)).scalars().all()
    out = []
    for it in items:
        p = db.get(Product, it.product_id)
        out.append({
            "id": it.id, "product_id": it.product_id,
            "name": p.name if p else "removed product",
            "quantity": it.quantity, "unit_price_ugx": it.unit_price_ugx,
            "selected_options": it.selected_options or [], "note": it.note,
        })
    return {"branch_id": branch_id, "items": out,
            "subtotal_ugx": sum(i["unit_price_ugx"] * i["quantity"] for i in out)}


@router.post("/cart/items", status_code=201)
def add_item(payload: AddItemIn, db: Session = Depends(get_db), user=Depends(get_current_user)):
    branch = db.get(Branch, payload.branch_id)
    if branch is None:
        raise ApiError(404, "not_found", "Branch not found.")
    product = db.scalar(select(Product).where(
        Product.id == payload.product_id, Product.branch_id == payload.branch_id))
    if product is None or not product.is_active:
        raise ApiError(404, "not_found", "Product not available at this branch.")
    avail = db.scalar(select(BranchProductAvailability).where(
        BranchProductAvailability.branch_id == payload.branch_id,
        BranchProductAvailability.product_id == product.id))
    if not effective_available(avail):
        raise ApiError(409, "product_unavailable", f"{product.name} is currently unavailable.")

    opts = _option_map(db, payload.option_ids)
    missing = set(payload.option_ids) - set(opts)
    if missing:
        raise ApiError(422, "unknown_option", f"Unknown options: {sorted(missing)}")

    groups = db.execute(select(OptionGroup).where(OptionGroup.product_id == product.id)).scalars().all()
    group_map = {g.id: g for g in groups}
    group_counts: dict[int, int] = {g.id: 0 for g in groups}

    for o in opts.values():
        if o.group_id not in group_map:
            raise ApiError(422, "invalid_option", f"Option '{o.name}' does not belong to this product.")
        group_counts[o.group_id] += 1

    for g in groups:
        count = group_counts[g.id]
        min_req = g.min_select if g.min_select > 0 else (1 if g.required else 0)
        if count < min_req:
            raise ApiError(422, "option_group_required", f"Option group '{g.name}' requires at least {min_req} selection(s).")
        if g.max_select > 0 and count > g.max_select:
            raise ApiError(422, "option_group_exceeded", f"Option group '{g.name}' allows at most {g.max_select} selection(s).")

    unit = selling_price(product) + sum(o.price_delta_ugx for o in opts.values())
    cart = _get_cart(db, user.id, payload.branch_id)
    existing = db.scalar(select(CartItem).where(
        CartItem.cart_id == cart.id, CartItem.product_id == payload.product_id,
        CartItem.note.is_(None) if payload.note is None else CartItem.note == payload.note))
    selected = [{"option_id": o.id, "name": o.name, "delta": o.price_delta_ugx}
                for o in sorted(opts.values(), key=lambda x: x.id)]
    if existing and (existing.selected_options or []) == selected:
        existing.quantity += payload.quantity
    else:
        db.add(CartItem(cart_id=cart.id, product_id=product.id, quantity=payload.quantity,
                        unit_price_ugx=unit, selected_options=selected, note=payload.note))
    db.commit()
    return {"ok": True}


@router.patch("/cart/items/{item_id}")
def patch_item(item_id: int, payload: PatchItemIn, db: Session = Depends(get_db),
               user=Depends(get_current_user)):
    item = db.get(CartItem, item_id)
    if item is None:
        raise ApiError(404, "not_found", "Cart item not found.")
    cart = db.get(Cart, item.cart_id)
    if cart is None or cart.customer_id != user.id:
        raise ApiError(403, "not_yours", "Not your cart.")
    item.quantity = payload.quantity
    db.commit()
    return {"ok": True}


@router.delete("/cart/items/{item_id}")
def delete_item(item_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    item = db.get(CartItem, item_id)
    if item is None:
        raise ApiError(404, "not_found", "Cart item not found.")
    cart = db.get(Cart, item.cart_id)
    if cart is None or cart.customer_id != user.id:
        raise ApiError(403, "not_yours", "Not your cart.")
    db.delete(item)
    db.commit()
    return {"ok": True}


@router.post("/cart/quote")
def quote(payload: QuoteIn, db: Session = Depends(get_db), user=Depends(get_current_user)):
    branch = db.get(Branch, payload.branch_id)
    if branch is None:
        raise ApiError(404, "not_found", "Branch not found.")
    cart = _get_cart(db, user.id, payload.branch_id, create=False)
    items = db.execute(select(CartItem).where(CartItem.cart_id == cart.id)).scalars().all() if cart else []
    if not items:
        raise ApiError(422, "empty_cart", "Your cart is empty.")
    totals = compute_totals(db, user.id, payload.branch_id, items, payload.delivery_type,
                            payload.zone_id, payload.promo_code)
    open_now = is_orderable(branch, _branch_hours(db, branch.id))
    branch_blockers = []
    if not open_now:
        branch_blockers.append(f"branch_{effective_state(branch, _branch_hours(db, branch.id))}")
    return {**totals, "branch_orderable": open_now, "branch_blockers": branch_blockers,
            "orderable": not totals["problems"] and open_now}


# --- checkout -----------------------------------------------------------------
@router.post("/checkout", status_code=201)
def checkout(payload: CheckoutIn, db: Session = Depends(get_db),
             user=Depends(require_roles(Role.CUSTOMER)),
             idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    branch = db.get(Branch, payload.branch_id)
    if branch is None:
        raise ApiError(404, "not_found", "Branch not found.")
    if not is_orderable(branch, _branch_hours(db, branch.id)):
        # pause/schedule/emergency/closed-hours gate NEW orders only — existing ones keep flowing
        raise ApiError(409, "branch_not_orderable",
                       f"Branch is {effective_state(branch, _branch_hours(db, branch.id))} right now.")

    # idempotent replay: same key => same order, no double charge
    if idempotency_key:
        prior = db.scalar(select(Order).where(Order.idempotency_key == idempotency_key, Order.customer_id == user.id))
        if prior is not None:
            return _order_out(db, prior, replayed=True)
        existing_key = db.scalar(select(Order).where(Order.idempotency_key == idempotency_key))
        if existing_key is not None:
            raise ApiError(403, "idempotency_key_taken", "Idempotency key belongs to another customer.")

    cart = _get_cart(db, user.id, payload.branch_id, create=False)
    items = db.execute(select(CartItem).where(CartItem.cart_id == cart.id)).scalars().all() if cart else []
    if not items:
        raise ApiError(422, "empty_cart", "Your cart is empty.")

    totals = compute_totals(db, user.id, payload.branch_id, items, payload.delivery_type,
                            payload.zone_id, payload.promo_code)
    if totals["problems"]:
        raise ApiError(422, "validation_failed", "Cart needs attention.",
                       {"problems": totals["problems"]})
    if not is_orderable(branch, _branch_hours(db, branch.id)):
        raise ApiError(409, "branch_not_orderable", "Branch is not accepting orders.")

    order = Order(
        order_number="pending", branch_id=payload.branch_id, customer_id=user.id, source="web",
        status="placed", payment_status="pending", payment_method=payload.payment_method,
        delivery_type=payload.delivery_type, delivery_address=payload.delivery_address,
        delivery_lat=payload.delivery_lat, delivery_lon=payload.delivery_lon,
        zone_id=payload.zone_id, customer_note=payload.customer_note,
        subtotal_ugx=totals["subtotal_ugx"], delivery_fee_ugx=totals["delivery_fee_ugx"],
        discount_ugx=totals["discount_ugx"], total_ugx=totals["total_ugx"],
        loyalty_earned=totals["loyalty_to_earn"], idempotency_key=idempotency_key,
    )
    db.add(order)
    db.flush()  # obtain id for the order number

    if payload.delivery_type == "delivery":
        order.pickup_otp = f"{secrets.randbelow(1_000_000):06d}"
        order.delivery_otp = f"{secrets.randbelow(1_000_000):06d}"
    order.order_number = f"MS{order.id:06d}"

    for item in items:
        product = db.get(Product, item.product_id)
        db.add(OrderItem(
            order_id=order.id, product_id=item.product_id,
            name_snapshot=product.name if item.product_id else "item",
            quantity=item.quantity, unit_price_ugx=item.unit_price_ugx,
            options_snapshot=item.selected_options, note=item.note,
        ))
    db.add(OrderEvent(order_id=order.id, seq=1, from_status=None, to_status="placed",
                      actor_role=Role.CUSTOMER, actor_id=user.id))

    if totals["promo_id"]:
        db.add(CouponRedemption(promotion_id=totals["promo_id"], user_id=user.id,
                                order_id=order.id, discount_ugx=totals["discount_ugx"]))

    # clear the cart only after the order exists
    for item in items:
        db.delete(item)
    if cart is not None:
        db.delete(cart)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            prior = db.scalar(select(Order).where(Order.idempotency_key == idempotency_key, Order.customer_id == user.id))
            if prior is not None:
                return _order_out(db, prior, replayed=True)
            existing_key = db.scalar(select(Order).where(Order.idempotency_key == idempotency_key))
            if existing_key is not None:
                raise ApiError(403, "idempotency_key_taken", "Idempotency key belongs to another customer.")
        raise

    db.refresh(order)
    bus.publish(f"branch:{order.branch_id}", "order.new", {
        "order_id": order.id, "order_number": order.order_number,
        "total_ugx": order.total_ugx, "source": "web",
    })
    bus.publish(f"user:{user.id}", "order.placed", {"order_id": order.id,
                                                   "order_number": order.order_number})

    # Durable notifications: the kitchen's bell and the customer's history both
    # need a row, not just the WebSocket frame that a closed tab misses.
    from app.services import notify

    notify.notify_branch(
        db, order.branch_id, "order", f"New order {order.order_number}",
        f"{order.delivery_type.title()} · UGX {order.total_ugx:,} · {order.payment_method.replace('_', ' ')}",
        {"order_id": order.id, "status": order.status},
    )
    notify.notify_user(
        db, user.id, "order", f"Order {order.order_number} received",
        "The kitchen has your order. We'll tell you as it moves.",
        {"order_id": order.id, "status": order.status},
    )
    db.commit()
    return _order_out(db, order)


def _order_out(db: Session, order: Order, replayed: bool = False) -> dict:
    items = db.execute(select(OrderItem).where(OrderItem.order_id == order.id)).scalars().all()
    return {
        "id": order.id, "order_number": order.order_number, "status": order.status,
        "payment_status": order.payment_status, "total_ugx": order.total_ugx,
        "subtotal_ugx": order.subtotal_ugx, "delivery_fee_ugx": order.delivery_fee_ugx,
        "discount_ugx": order.discount_ugx, "branch_id": order.branch_id,
        "delivery_type": order.delivery_type, "version": order.version,
        "delivery_otp": order.delivery_otp, "pickup_otp": order.pickup_otp,
        "items": [{"name": i.name_snapshot, "quantity": i.quantity,
                   "unit_price_ugx": i.unit_price_ugx,
                   "options": i.options_snapshot or []} for i in items],
        "replayed": replayed,
    }


# --- reorder -------------------------------------------------------------------
@router.post("/orders/{order_id}/reorder", status_code=201)
def reorder(order_id: int, db: Session = Depends(get_db),
            user=Depends(require_roles(Role.CUSTOMER))):
    """Put a past order back in the cart at today's prices.

    Items that are no longer sold (or are sold out right now) are skipped and
    reported, never silently charged.
    """
    order = db.get(Order, order_id)
    if order is None or order.customer_id != user.id:
        raise ApiError(404, "not_found", "Order not found.")
    branch = db.get(Branch, order.branch_id)
    if branch is None:
        raise ApiError(404, "not_found", "That branch no longer exists.")

    rows = db.execute(select(OrderItem).where(OrderItem.order_id == order.id)).scalars().all()
    if not rows:
        raise ApiError(422, "empty_order", "That order has no items to repeat.")

    cart = _get_cart(db, user.id, branch.id)
    added, skipped = 0, []
    for row in rows:
        product = db.get(Product, row.product_id) if row.product_id else None
        if product is None or not product.is_active or product.branch_id != branch.id:
            skipped.append(row.name_snapshot)
            continue
        avail = db.scalar(select(BranchProductAvailability).where(
            BranchProductAvailability.branch_id == branch.id,
            BranchProductAvailability.product_id == product.id))
        if not effective_available(avail):
            skipped.append(product.name)
            continue

        unit = selling_price(product)
        selected = []
        for sel in (row.options_snapshot or []):
            opt = db.get(Option, int(sel.get("option_id", 0)))
            if opt is None or not opt.is_active:
                continue  # an option that no longer exists is dropped, not priced
            selected.append({"option_id": opt.id, "name": opt.name, "delta": opt.price_delta_ugx})
            unit += opt.price_delta_ugx

        existing = None
        for line in db.execute(select(CartItem).where(CartItem.cart_id == cart.id)).scalars():
            if (line.product_id == product.id and line.note is None
                    and (line.selected_options or []) == selected):
                existing = line
                break
        if existing is not None:
            existing.quantity += row.quantity
        else:
            db.add(CartItem(cart_id=cart.id, product_id=product.id, quantity=row.quantity,
                            unit_price_ugx=unit, selected_options=selected, note=None))
        added += 1

    db.commit()
    return {"branch_id": branch.id, "added": added, "skipped": skipped}
