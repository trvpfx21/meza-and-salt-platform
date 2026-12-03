"""Notifications, inventory, loyalty, promotions, reviews, reports, admin."""
from datetime import timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import ApiError
from app.models.auth import User
from app.models.branch import Branch
from app.models.misc import (
    AuditLog,
    CouponRedemption,
    InventoryItem,
    InventoryMovement,
    LoyaltyAccount,
    Notification,
    Promotion,
    PurchaseOrder,
    RecipeIngredient,
    Review,
    Supplier,
)
from app.models.orders import Order, OrderItem
from app.routers.orders import load_order_scoped
from app.security import Role, assert_branch_scope, get_current_user, hash_password, require_roles
from app.services import audit as audit_svc
from app.services import notify
from app.services.bus import bus
from app.services.state_machine import now_utc

router = APIRouter(prefix="/api", tags=["misc"])


def audit(db: Session, user: User | None, action: str, entity: str,
          entity_id: str | None, branch_id: int | None, data: dict | None = None) -> None:
    """Thin wrapper so existing call sites keep working."""
    audit_svc.record(db, user, action, entity, entity_id, branch_id, data)


# --- notifications ------------------------------------------------------------
def _visible_notifications(user: User):
    """A person sees their own rows plus their branch's broadcasts.

    Branch rows carry user_id NULL: one insert per event, read by every cashier
    on shift at that branch. Owners see every branch broadcast (they run all
    three kitchens); nobody sees another branch's.
    """
    own = Notification.user_id == user.id
    if user.role == Role.OWNER:
        return or_(own, Notification.user_id.is_(None))
    if user.branch_id is not None:
        return or_(own, Notification.branch_id == user.branch_id)
    return own


@router.get("/notifications")
def my_notifications(db: Session = Depends(get_db), user=Depends(get_current_user)):
    rows = db.execute(select(Notification)
                      .where(_visible_notifications(user))
                      .order_by(Notification.id.desc()).limit(100)).scalars().all()
    return [{"id": n.id, "topic": n.topic, "title": n.title, "body": n.body,
             "data": n.data, "read": n.read_at is not None,
             "broadcast": n.user_id is None, "branch_id": n.branch_id,
             "created_at": n.created_at.isoformat() if n.created_at else None} for n in rows]


@router.post("/notifications/{notification_id}/read")
def mark_read(notification_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    n = db.get(Notification, notification_id)
    visible = n is not None and (n.user_id == user.id or (
        n.user_id is None and (user.role == Role.OWNER or n.branch_id == user.branch_id)))
    if not visible:
        raise ApiError(404, "not_found", "Notification not found.")
    if n.user_id is None:
        # Shared branch row: "read" is per person, so the client keeps that
        # locally. Never mark a broadcast read for the whole branch.
        return {"ok": True, "read_locally": True}
    n.read_at = now_utc()
    db.commit()
    return {"ok": True}


@router.post("/notifications/read-all")
def mark_all_read(db: Session = Depends(get_db), user=Depends(get_current_user)):
    rows = db.execute(select(Notification).where(
        Notification.user_id == user.id, Notification.read_at.is_(None)
    )).scalars().all()
    stamp = now_utc()
    for n in rows:
        n.read_at = stamp
    db.commit()
    return {"ok": True, "marked": len(rows)}


# --- inventory ----------------------------------------------------------------
class ItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    unit: str = "unit"
    quantity: float = 0
    reorder_level: float = 0
    cost_per_unit_ugx: int = 0


class MovementIn(BaseModel):
    item_id: int
    delta: float
    reason: str = Field(pattern="^(purchase|sale|waste|adjustment|transfer)$")
    reference: str | None = None


@router.get("/branches/{branch_id}/inventory")
def list_inventory(branch_id: int, db: Session = Depends(get_db),
                   user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF))):
    assert_branch_scope(user, branch_id)
    rows = db.execute(select(InventoryItem).where(InventoryItem.branch_id == branch_id)
                      .order_by(InventoryItem.name)).scalars().all()
    return [{"id": i.id, "name": i.name, "unit": i.unit, "quantity": i.quantity,
             "reorder_level": i.reorder_level, "cost_per_unit_ugx": i.cost_per_unit_ugx,
             "low": i.quantity <= i.reorder_level} for i in rows]


@router.post("/branches/{branch_id}/inventory", status_code=201)
def create_item(branch_id: int, payload: ItemIn, db: Session = Depends(get_db),
                user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    assert_branch_scope(user, branch_id)
    item = InventoryItem(branch_id=branch_id, **payload.model_dump())
    db.add(item)
    db.flush()
    if item.quantity:
        db.add(InventoryMovement(item_id=item.id, delta=item.quantity, reason="purchase",
                                 created_by=user.id))
    audit(db, user, "inventory.create", "inventory_item", str(item.id), branch_id)
    db.commit()
    return {"id": item.id, "name": item.name}


@router.post("/branches/{branch_id}/inventory/movements", status_code=201)
def move_stock(branch_id: int, payload: MovementIn, db: Session = Depends(get_db),
               user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF))):
    assert_branch_scope(user, branch_id)
    item = db.scalar(select(InventoryItem).where(
        InventoryItem.id == payload.item_id, InventoryItem.branch_id == branch_id))
    if item is None:
        raise ApiError(404, "not_found", "Item not found in this branch.")
    item.quantity = round(item.quantity + payload.delta, 3)
    db.add(InventoryMovement(item_id=item.id, delta=payload.delta, reason=payload.reason,
                             reference=payload.reference, created_by=user.id))
    audit(db, user, "inventory.movement", "inventory_item", str(item.id), branch_id,
          {"delta": payload.delta, "reason": payload.reason})

    is_low = item.quantity <= item.reorder_level
    if is_low:
        bus.publish(
            f"branch:{branch_id}",
            "inventory_low_stock",
            {
                "branch_id": branch_id,
                "item_id": item.id,
                "item_name": item.name,
                "quantity": item.quantity,
                "unit": item.unit,
                "reorder_level": item.reorder_level,
            },
        )

    db.commit()
    return {"id": item.id, "quantity": item.quantity, "low": is_low}


# --- recipes ------------------------------------------------------------------
class RecipeIngredientIn(BaseModel):
    product_id: int | None = None
    option_id: int | None = None
    item_id: int
    quantity_required: float = Field(gt=0)


@router.get("/branches/{branch_id}/recipes")
def list_recipes(branch_id: int, db: Session = Depends(get_db),
                 user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF))):
    assert_branch_scope(user, branch_id)
    rows = db.execute(select(RecipeIngredient).where(RecipeIngredient.branch_id == branch_id)).scalars().all()
    return [{
        "id": r.id,
        "branch_id": r.branch_id,
        "product_id": r.product_id,
        "option_id": r.option_id,
        "item_id": r.item_id,
        "quantity_required": r.quantity_required,
    } for r in rows]


@router.post("/branches/{branch_id}/recipes", status_code=201)
def create_recipe_ingredient(branch_id: int, payload: RecipeIngredientIn, db: Session = Depends(get_db),
                             user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    assert_branch_scope(user, branch_id)
    if not payload.product_id and not payload.option_id:
        raise ApiError(400, "invalid_payload", "Either product_id or option_id must be provided.")
    item = db.scalar(select(InventoryItem).where(
        InventoryItem.id == payload.item_id, InventoryItem.branch_id == branch_id))
    if not item:
        raise ApiError(404, "not_found", "Inventory item not found in this branch.")

    recipe = RecipeIngredient(
        branch_id=branch_id,
        product_id=payload.product_id,
        option_id=payload.option_id,
        item_id=payload.item_id,
        quantity_required=payload.quantity_required,
    )
    db.add(recipe)
    db.commit()
    return {"id": recipe.id, "quantity_required": recipe.quantity_required}


@router.delete("/branches/{branch_id}/recipes/{recipe_id}")
def delete_recipe_ingredient(branch_id: int, recipe_id: int, db: Session = Depends(get_db),
                             user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    assert_branch_scope(user, branch_id)
    recipe = db.scalar(select(RecipeIngredient).where(
        RecipeIngredient.id == recipe_id, RecipeIngredient.branch_id == branch_id))
    if not recipe:
        raise ApiError(404, "not_found", "Recipe ingredient not found.")
    db.delete(recipe)
    db.commit()
    return {"status": "deleted", "id": recipe_id}


# --- suppliers & purchase orders ----------------------------------------------
class SupplierIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    contact_name: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None


class PurchaseOrderIn(BaseModel):
    supplier_id: int
    item_id: int
    quantity: float = Field(gt=0)
    unit_cost_ugx: int = Field(ge=0)
    notes: str | None = None


@router.get("/branches/{branch_id}/suppliers")
def list_suppliers(branch_id: int, db: Session = Depends(get_db),
                   user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF))):
    assert_branch_scope(user, branch_id)
    rows = db.execute(select(Supplier).where(Supplier.branch_id == branch_id).order_by(Supplier.name)).scalars().all()
    return [{"id": s.id, "branch_id": s.branch_id, "name": s.name, "contact_name": s.contact_name,
             "phone": s.phone, "email": s.email, "address": s.address} for s in rows]


@router.post("/branches/{branch_id}/suppliers", status_code=201)
def create_supplier(branch_id: int, payload: SupplierIn, db: Session = Depends(get_db),
                    user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    assert_branch_scope(user, branch_id)
    supplier = Supplier(branch_id=branch_id, **payload.model_dump())
    db.add(supplier)
    db.commit()
    return {"id": supplier.id, "name": supplier.name}


@router.get("/branches/{branch_id}/purchase-orders")
def list_purchase_orders(branch_id: int, db: Session = Depends(get_db),
                         user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF))):
    assert_branch_scope(user, branch_id)
    rows = db.execute(select(PurchaseOrder).where(PurchaseOrder.branch_id == branch_id).order_by(PurchaseOrder.id.desc())).scalars().all()
    return [{"id": po.id, "po_number": po.po_number, "supplier_id": po.supplier_id, "item_id": po.item_id,
             "quantity": po.quantity, "unit_cost_ugx": po.unit_cost_ugx, "total_cost_ugx": po.total_cost_ugx,
             "status": po.status, "notes": po.notes} for po in rows]


@router.post("/branches/{branch_id}/purchase-orders", status_code=201)
def create_purchase_order(branch_id: int, payload: PurchaseOrderIn, db: Session = Depends(get_db),
                          user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    assert_branch_scope(user, branch_id)
    total_cost = round(payload.quantity * payload.unit_cost_ugx)
    po = PurchaseOrder(
        branch_id=branch_id,
        supplier_id=payload.supplier_id,
        item_id=payload.item_id,
        quantity=payload.quantity,
        unit_cost_ugx=payload.unit_cost_ugx,
        total_cost_ugx=total_cost,
        status="ordered",
        notes=payload.notes,
        created_by=user.id,
    )
    db.add(po)
    db.flush()
    po.po_number = f"PO{po.id:05d}"
    db.commit()
    return {"id": po.id, "po_number": po.po_number, "status": po.status}


@router.patch("/branches/{branch_id}/purchase-orders/{po_id}")
def update_purchase_order(branch_id: int, po_id: int, status: str, db: Session = Depends(get_db),
                          user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    assert_branch_scope(user, branch_id)
    po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.id == po_id, PurchaseOrder.branch_id == branch_id))
    if not po:
        raise ApiError(404, "not_found", "Purchase order not found.")

    if status == "received" and po.status != "received":
        po.status = "received"
        item = db.scalar(select(InventoryItem).where(InventoryItem.id == po.item_id, InventoryItem.branch_id == branch_id))
        if item:
            item.quantity = round(item.quantity + po.quantity, 3)
            db.add(InventoryMovement(item_id=item.id, delta=po.quantity, reason="purchase", reference=f"PO {po.po_number}", created_by=user.id))
    else:
        po.status = status

    db.commit()
    return {"id": po.id, "status": po.status}




# --- loyalty ------------------------------------------------------------------
@router.get("/loyalty/me")
def loyalty_me(db: Session = Depends(get_db), user=Depends(get_current_user)):
    acct = db.scalar(select(LoyaltyAccount).where(LoyaltyAccount.user_id == user.id))
    return {"points": acct.points if acct else 0, "value_ugx": (acct.points if acct else 0) * 100}


class RedeemIn(BaseModel):
    points: int = Field(gt=0)


@router.post("/loyalty/redeem", status_code=201)
def redeem(payload: RedeemIn, db: Session = Depends(get_db), user=Depends(get_current_user)):
    from app.services.loyalty import redeem_points

    try:
        promo = redeem_points(db, user.id, payload.points)
    except ValueError as e:
        raise ApiError(422, "redeem_failed", str(e))
    db.commit()
    return {"code": promo.code, "discount_ugx": promo.value, "valid_days": 30}


# --- promotions ---------------------------------------------------------------
class PromotionIn(BaseModel):
    code: str = Field(min_length=3, max_length=32)
    name: str
    kind: str = Field(pattern="^(percent|fixed|free_delivery)$")
    value: int = Field(ge=0)
    branch_id: int | None = None
    min_subtotal_ugx: int = 0
    active_days: int | None = None  # None = open ended
    max_redemptions: int | None = None
    per_user_limit: int | None = None


@router.post("/promotions", status_code=201)
def create_promotion(payload: PromotionIn, db: Session = Depends(get_db),
                     user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    if payload.kind == "percent" and not 1 <= payload.value <= 100:
        raise ApiError(422, "bad_value", "A percentage discount must be between 1 and 100.")
    if payload.kind == "fixed" and payload.value <= 0:
        raise ApiError(422, "bad_value", "Enter the amount to take off.")
    if payload.kind == "free_delivery":
        payload.value = 0
    if db.scalar(select(Promotion).where(Promotion.code == payload.code.strip().upper())):
        raise ApiError(409, "promo_exists", "That promo code is already in use.")
    promo = Promotion(
        code=payload.code.strip().upper(), name=payload.name, kind=payload.kind, value=payload.value,
        branch_id=payload.branch_id, min_subtotal_ugx=payload.min_subtotal_ugx,
        active_from=now_utc(),
        active_to=now_utc() + timedelta(days=payload.active_days) if payload.active_days else None,
        is_active=True, max_redemptions=payload.max_redemptions,
        per_user_limit=payload.per_user_limit,
    )
    db.add(promo)
    audit(db, user, "promo.create", "promotion", payload.code, payload.branch_id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "promo_exists", "That promo code is already in use.")
    db.refresh(promo)
    return {"id": promo.id, "code": promo.code, "kind": promo.kind, "value": promo.value}


def _promo_out(db: Session, p: Promotion) -> dict:
    used = db.scalar(select(func.count(CouponRedemption.id)).where(
        CouponRedemption.promotion_id == p.id)) or 0
    return {
        "id": p.id, "code": p.code, "name": p.name, "kind": p.kind, "value": p.value,
        "branch_id": p.branch_id, "is_active": p.is_active,
        "min_subtotal_ugx": p.min_subtotal_ugx,
        "active_from": p.active_from.isoformat() if p.active_from else None,
        "active_to": p.active_to.isoformat() if p.active_to else None,
        "max_redemptions": p.max_redemptions, "per_user_limit": p.per_user_limit,
        "redemptions": used,
    }


@router.get("/promotions")
def list_promotions(db: Session = Depends(get_db),
                    user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    rows = db.execute(select(Promotion).order_by(Promotion.id.desc()).limit(200)).scalars().all()
    return [_promo_out(db, p) for p in rows]


class PromotionPatch(BaseModel):
    is_active: bool | None = None
    name: str | None = None
    value: int | None = Field(default=None, ge=0)
    min_subtotal_ugx: int | None = Field(default=None, ge=0)
    active_days: int | None = Field(default=None, ge=1, le=365)
    max_redemptions: int | None = None


@router.patch("/promotions/{promotion_id}")
def update_promotion(promotion_id: int, payload: PromotionPatch,
                     db: Session = Depends(get_db),
                     user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    """Pause/resume a code or adjust it in place. Redemptions are never rewritten."""
    promo = db.get(Promotion, promotion_id)
    if promo is None:
        raise ApiError(404, "not_found", "Promotion not found.")
    data = payload.model_dump(exclude_unset=True)
    if "value" in data and data["value"] is not None:
        if promo.kind == "percent" and not 1 <= data["value"] <= 100:
            raise ApiError(422, "bad_value", "A percentage discount must be between 1 and 100.")
        if promo.kind == "fixed" and data["value"] <= 0:
            raise ApiError(422, "bad_value", "Enter the amount to take off.")
        if promo.kind != "free_delivery":
            promo.value = data["value"]
    for field in ("is_active", "name", "min_subtotal_ugx", "max_redemptions"):
        if field in data:
            setattr(promo, field, data[field])
    if data.get("active_days"):
        promo.active_to = now_utc() + timedelta(days=data["active_days"])
    audit(db, user, "promo.patch", "promotion", promo.code, promo.branch_id, data)
    db.commit()
    db.refresh(promo)
    return _promo_out(db, promo)


# --- reviews ------------------------------------------------------------------
class ReviewIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=2000)


@router.post("/orders/{order_id}/review", status_code=201)
def create_review(order_id: int, payload: ReviewIn, db: Session = Depends(get_db),
                  user=Depends(get_current_user)):
    order = load_order_scoped(db, order_id, user)
    if order.customer_id != user.id:
        raise ApiError(403, "not_yours", "You can only review your own orders.")
    if order.status != "delivered":
        raise ApiError(409, "not_delivered", "Only delivered orders can be reviewed.")
    if db.scalar(select(Review).where(Review.order_id == order.id, Review.product_id.is_(None))):
        raise ApiError(409, "already_reviewed", "Order already reviewed.")
    r = Review(order_id=order.id, branch_id=order.branch_id, customer_id=user.id,
               rating=payload.rating, comment=payload.comment)
    db.add(r)
    db.commit()
    db.refresh(r)
    return {"id": r.id, "rating": r.rating}


class ItemRatingIn(BaseModel):
    product_id: int
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=1000)


@router.post("/orders/{order_id}/items/{product_id}/rating", status_code=201)
def rate_order_item(order_id: int, product_id: int, payload: ItemRatingIn, db: Session = Depends(get_db), user=Depends(get_current_user)):
    order = load_order_scoped(db, order_id, user)
    if order.customer_id != user.id:
        raise ApiError(403, "not_yours", "You can only review your own orders.")
    if order.status != "delivered":
        raise ApiError(409, "not_delivered", "Only delivered orders can be rated.")

    existing = db.scalar(select(Review).where(Review.order_id == order.id, Review.product_id == product_id))
    if existing:
        existing.rating = payload.rating
        existing.comment = payload.comment
    else:
        r = Review(order_id=order.id, branch_id=order.branch_id, customer_id=user.id, product_id=product_id, rating=payload.rating, comment=payload.comment)
        db.add(r)
    db.commit()

    ratings = db.execute(select(Review.rating).where(Review.product_id == product_id)).scalars().all()
    avg_rating = round(sum(ratings) / len(ratings), 1) if ratings else 5.0
    return {"product_id": product_id, "avg_rating": avg_rating, "total_ratings": len(ratings)}



@router.get("/branches/{branch_id}/reviews")
def list_reviews(branch_id: int, db: Session = Depends(get_db)):
    rows = db.execute(select(Review).where(Review.branch_id == branch_id)
                      .order_by(Review.id.desc()).limit(100)).scalars().all()
    avg = 0.0
    if rows:
        avg = round(sum(r.rating for r in rows) / len(rows), 2)
    return {"branch_id": branch_id, "average": avg, "count": len(rows),
            "reviews": [{"id": r.id, "rating": r.rating, "comment": r.comment,
                         "reply": r.reply, "created_at": r.created_at.isoformat()}
                        for r in rows]}


# --- reports ------------------------------------------------------------------
@router.get("/reports/summary")
def report_summary(branch_id: int | None = None, days: int = 30,
                   db: Session = Depends(get_db),
                   user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF))):
    assert_branch_scope(user, branch_id)
    since = now_utc() - timedelta(days=min(max(days, 1), 365))
    q = select(Order).where(Order.placed_at >= since)
    if branch_id:
        q = q.where(Order.branch_id == branch_id)
    elif user.role != Role.OWNER:
        q = q.where(Order.branch_id == user.branch_id)
    orders = db.execute(q).scalars().all()

    by_status: dict[str, int] = {}
    revenue = 0
    paid_revenue = 0
    for o in orders:
        by_status[o.status] = by_status.get(o.status, 0) + 1
        revenue += o.total_ugx
        if o.payment_status == "paid":
            paid_revenue += o.total_ugx

    top: dict[str, int] = {}
    order_ids = [o.id for o in orders]
    if order_ids:
        for (name, qty) in db.execute(
            select(OrderItem.name_snapshot, func.sum(OrderItem.quantity))
            .where(OrderItem.order_id.in_(order_ids))
            .group_by(OrderItem.name_snapshot).order_by(func.sum(OrderItem.quantity).desc())
            .limit(10)
        ):
            top[name] = int(qty)

    return {
        "days": days, "branch_id": branch_id, "orders": len(orders),
        "revenue_ugx": revenue, "paid_revenue_ugx": paid_revenue,
        "by_status": by_status, "top_products": top,
        "note": "Revenue includes unpaid orders; paid_revenue counts verified payments only.",
    }


# --- admin (owner) ------------------------------------------------------------
class AdminUserIn(BaseModel):
    email: str
    full_name: str
    password: str = Field(min_length=8)
    role: str = Field(pattern="^(branch_manager|branch_staff|rider)$")
    branch_id: int | None = None
    phone: str | None = None


class AdminUserPatch(BaseModel):
    role: str | None = Field(default=None, pattern="^(branch_manager|branch_staff|rider)$")
    branch_id: int | None = None
    is_active: bool | None = None
    suspended_reason: str | None = None


@router.post("/admin/users", status_code=201)
def create_user(payload: AdminUserIn, db: Session = Depends(get_db),
                user=Depends(require_roles(Role.OWNER))):
    if payload.role in {Role.BRANCH_MANAGER, Role.BRANCH_STAFF} and payload.branch_id is None:
        raise ApiError(422, "branch_required", "Staff accounts need a branch (isolation).")
    if payload.branch_id and db.get(Branch, payload.branch_id) is None:
        raise ApiError(404, "not_found", "Branch not found.")
    if db.scalar(select(User).where(User.email == payload.email.lower())):
        raise ApiError(409, "email_taken", "Email already registered.")
    new_user = User(
        email=payload.email.lower(), full_name=payload.full_name,
        phone=payload.phone, password_hash=hash_password(payload.password),
        role=payload.role, branch_id=payload.branch_id, is_active=True,
    )
    db.add(new_user)
    db.flush()
    if payload.role == "rider":
        from app.models.dispatch import RiderProfile

        db.add(RiderProfile(user_id=new_user.id, approval_status="pending"))
    audit(db, user, "admin.user_create", "user", str(new_user.id), payload.branch_id,
          {"role": payload.role})
    db.commit()
    return {"id": new_user.id, "email": new_user.email, "role": new_user.role,
            "branch_id": new_user.branch_id}


@router.patch("/admin/users/{user_id}")
def patch_user(user_id: int, payload: AdminUserPatch, db: Session = Depends(get_db),
               user=Depends(require_roles(Role.OWNER))):
    target = db.get(User, user_id)
    if target is None:
        raise ApiError(404, "not_found", "User not found.")
    data = payload.model_dump(exclude_unset=True)
    if "branch_id" in data and data["branch_id"] is not None:
        if db.get(Branch, data["branch_id"]) is None:
            raise ApiError(404, "not_found", "Branch not found.")
    for k, v in data.items():
        setattr(target, k, v)
    audit(db, user, "admin.user_patch", "user", str(user_id), target.branch_id, data)
    db.commit()
    return {"id": target.id, "is_active": target.is_active, "role": target.role,
            "branch_id": target.branch_id}


@router.post("/admin/riders/{rider_id}/approve")
def approve_rider(rider_id: int, db: Session = Depends(get_db),
                  user=Depends(require_roles(Role.OWNER))):
    from app.models.dispatch import RiderProfile

    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    if profile is None:
        raise ApiError(404, "not_found", "Rider not found.")
    profile.approval_status = "approved"
    audit(db, user, "admin.rider_approve", "rider", str(rider_id), None)
    db.commit()
    return {"user_id": rider_id, "approval_status": profile.approval_status}


class AdminRiderIn(BaseModel):
    email: str
    full_name: str
    password: str = Field(min_length=8)
    phone: str | None = None
    branch_id: int | None = None
    vehicle_type: str = Field(default="motorcycle", pattern="^(motorcycle|bicycle|car)$")


class AdminRiderPatch(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=255)
    phone: str | None = None
    branch_id: int | None = None
    vehicle_type: str | None = Field(default=None, pattern="^(motorcycle|bicycle|car)$")
    approval_status: str | None = Field(default=None, pattern="^(pending|approved|suspended|removed)$")
    is_active: bool | None = None


def _rider_out(db: Session, p, u: User) -> dict:
    from app.services import cash as cash_svc

    branch = db.get(Branch, p.current_branch_id) if p.current_branch_id else None
    return {
        "user_id": p.user_id, "name": u.full_name if u else "?",
        "email": u.email if u else None, "phone": u.phone if u else None,
        "is_active": bool(u.is_active) if u else False,
        "vehicle_type": p.vehicle_type, "approval_status": p.approval_status,
        "is_on_duty": p.is_on_duty, "branch_id": p.current_branch_id,
        "branch_name": branch.name if branch else None,
        "total_deliveries": p.total_deliveries, "rating_avg": p.rating_avg,
        "cash_on_hand_ugx": cash_svc.cash_on_hand(db, p.user_id),
    }


@router.get("/admin/riders")
def list_all_riders(include_removed: bool = False, db: Session = Depends(get_db),
                    user=Depends(require_roles(Role.OWNER))):
    """The owner's whole fleet, every branch, one list to create/edit from."""
    from app.models.dispatch import RiderProfile

    rows = db.execute(
        select(RiderProfile, User).join(User, User.id == RiderProfile.user_id)
        .order_by(User.full_name)
    ).all()
    out = []
    for p, u in rows:
        if not include_removed and (p.approval_status == "removed" or not u.is_active):
            continue
        out.append(_rider_out(db, p, u))
    return out


@router.post("/admin/riders", status_code=201)
def create_rider(payload: AdminRiderIn, db: Session = Depends(get_db),
                 user=Depends(require_roles(Role.OWNER))):
    """Create a rider ready to ride: user + approved profile + branch, one step."""
    from app.models.dispatch import RiderProfile

    if payload.branch_id is not None and db.get(Branch, payload.branch_id) is None:
        raise ApiError(404, "not_found", "Branch not found.")
    if db.scalar(select(User).where(User.email == payload.email.lower())):
        raise ApiError(409, "email_taken", "Email already registered.")
    rider = User(
        email=payload.email.lower(), full_name=payload.full_name, phone=payload.phone,
        password_hash=hash_password(payload.password), role="rider",
        branch_id=payload.branch_id, is_active=True,
    )
    db.add(rider)
    db.flush()
    profile = RiderProfile(
        user_id=rider.id, vehicle_type=payload.vehicle_type,
        approval_status="approved", current_branch_id=payload.branch_id,
    )
    db.add(profile)
    audit(db, user, "admin.rider_create", "rider", str(rider.id), payload.branch_id,
          {"vehicle_type": payload.vehicle_type})
    db.commit()
    db.refresh(profile)
    return _rider_out(db, profile, rider)


@router.patch("/admin/riders/{rider_id}")
def patch_rider(rider_id: int, payload: AdminRiderPatch, db: Session = Depends(get_db),
                user=Depends(require_roles(Role.OWNER))):
    from app.models.dispatch import RiderProfile

    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    target = db.get(User, rider_id)
    if profile is None or target is None or target.role != "rider":
        raise ApiError(404, "not_found", "Rider not found.")
    data = payload.model_dump(exclude_unset=True)
    if data.get("branch_id") is not None and db.get(Branch, data["branch_id"]) is None:
        raise ApiError(404, "not_found", "Branch not found.")

    for field in ("full_name", "phone", "is_active"):
        if field in data:
            setattr(target, field, data[field])
    if "branch_id" in data:
        profile.current_branch_id = data["branch_id"]
        target.branch_id = data["branch_id"]
    if data.get("vehicle_type"):
        profile.vehicle_type = data["vehicle_type"]
    if data.get("approval_status"):
        profile.approval_status = data["approval_status"]
    # A suspended or deactivated rider cannot stay "on duty" and keep receiving offers.
    if data.get("is_active") is False or data.get("approval_status") in {"suspended", "removed"}:
        profile.is_on_duty = False

    audit(db, user, "admin.rider_patch", "rider", str(rider_id), profile.current_branch_id, data)
    db.commit()
    db.refresh(profile)
    return _rider_out(db, profile, target)


@router.delete("/admin/riders/{rider_id}")
def remove_rider(rider_id: int, db: Session = Depends(get_db),
                 user=Depends(require_roles(Role.OWNER))):
    """Remove a rider from the fleet. Any live delivery is returned to dispatch first;
    past deliveries, cash entries and audit rows stay intact."""
    from app.models.dispatch import RiderProfile
    from app.services import dispatch as dispatch_svc

    profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider_id))
    target = db.get(User, rider_id)
    if profile is None or target is None or target.role != "rider":
        raise ApiError(404, "not_found", "Rider not found.")

    assignment = dispatch_svc.active_assignment(db, rider_id)
    if assignment is not None:
        dispatch_svc.cancel_assignment(db, assignment, reason="rider removed by owner",
                                       actor_id=user.id)
    profile.approval_status = "removed"
    profile.is_on_duty = False
    profile.current_branch_id = None
    target.is_active = False
    audit(db, user, "admin.rider_remove", "rider", str(rider_id), None)
    db.commit()
    return {"user_id": rider_id, "approval_status": profile.approval_status,
            "active_delivery_released": assignment is not None}


@router.get("/admin/reviews")
def list_all_reviews(branch_id: int | None = None, limit: int = 100,
                     db: Session = Depends(get_db),
                     user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    """What customers actually said — dish ratings and order reviews in one feed."""
    from app.models.catalog import Product

    q = select(Review, User, Order).join(User, User.id == Review.customer_id, isouter=True) \
        .join(Order, Order.id == Review.order_id, isouter=True)
    if branch_id:
        q = q.where(Review.branch_id == branch_id)
    rows = db.execute(q.order_by(Review.id.desc()).limit(min(limit, 500))).all()
    out = []
    for r, customer, order in rows:
        product = db.get(Product, r.product_id) if r.product_id else None
        out.append({
            "id": r.id, "rating": r.rating, "comment": r.comment, "reply": r.reply,
            "branch_id": r.branch_id, "order_id": r.order_id,
            "order_number": order.order_number if order else None,
            "product_id": r.product_id, "product_name": product.name if product else None,
            "customer_name": customer.full_name if customer else "Customer",
            "created_at": r.created_at.isoformat() if r.created_at else None,
        })
    return out


@router.get("/admin/audit")
def list_audit(limit: int = 100, branch_id: int | None = None, action: str | None = None,
               db: Session = Depends(get_db), user=Depends(require_roles(Role.OWNER))):
    """Recent privileged actions, newest first, filterable by branch and action."""
    q = select(AuditLog, User).join(User, User.id == AuditLog.actor_id, isouter=True)
    if branch_id is not None:
        q = q.where(AuditLog.branch_id == branch_id)
    if action:
        q = q.where(AuditLog.action.ilike(f"{action}%"))
    rows = db.execute(q.order_by(AuditLog.id.desc()).limit(min(limit, 500))).all()
    return [{"id": a.id, "actor_id": a.actor_id, "actor_role": a.actor_role,
             "actor_name": u.full_name if u else None,
             "action": a.action, "entity": a.entity, "entity_id": a.entity_id,
             "branch_id": a.branch_id, "detail": a.before_after,
             "at": a.created_at.isoformat()}
            for a, u in rows]
