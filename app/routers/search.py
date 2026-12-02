"""One search endpoint, three audiences.

Scope rules are enforced here, not in the client:
* owner      — everything, optionally narrowed to one branch by `branch_id`
* manager/staff — their own branch only (branch_id is validated, never trusted)
* riders and customers have no access at all: their data comes from the
  already-scoped rider/customer endpoints, so one rider can never reach
  another rider's assignments through search.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import ApiError
from app.models.auth import User
from app.models.branch import Branch
from app.models.catalog import Product
from app.models.dispatch import RiderProfile
from app.models.misc import InventoryItem
from app.models.orders import Order
from app.models.payments import Payment
from app.security import STAFF_ROLES, Role, assert_branch_scope, require_roles

router = APIRouter(prefix="/api", tags=["search"])

MAX_RESULTS = 6


def _like(raw: str) -> str:
    """Literal substring match: '%' and '_' typed by a user are not wildcards."""
    safe = raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{safe}%"


def _order_items(db: Session, pattern: str, branch_id: int | None, limit: int) -> list[dict]:
    stmt = (
        select(Order, User)
        .join(User, User.id == Order.customer_id, isouter=True)
        .where(
            or_(
                Order.order_number.ilike(pattern, escape="\\"),
                Order.delivery_address.ilike(pattern, escape="\\"),
                User.full_name.ilike(pattern, escape="\\"),
                User.phone.ilike(pattern, escape="\\"),
            )
        )
        .order_by(Order.id.desc())
        .limit(limit)
    )
    if branch_id is not None:
        stmt = stmt.where(Order.branch_id == branch_id)
    out = []
    for order, customer in db.execute(stmt).all():
        out.append({
            "id": order.id,
            "title": order.order_number,
            "subtitle": " · ".join(filter(None, [
                customer.full_name if customer else None,
                f"UGX {order.total_ugx:,}",
                order.status.replace("_", " "),
            ])),
            "tag": order.status,
            "route": f"#/order/{order.id}",
        })
    return out


def _product_items(db: Session, pattern: str, branch_id: int | None, limit: int,
                   route: str) -> list[dict]:
    stmt = (
        select(Product, Branch)
        .join(Branch, Branch.id == Product.branch_id, isouter=True)
        .where(
            Product.is_active.is_(True),
            or_(
                Product.name.ilike(pattern, escape="\\"),
                Product.description.ilike(pattern, escape="\\"),
            ),
        )
        .order_by(Product.name)
        .limit(limit)
    )
    if branch_id is not None:
        stmt = stmt.where(Product.branch_id == branch_id)
    return [
        {
            "id": p.id,
            "title": p.name,
            "subtitle": f"UGX {p.price_ugx:,}" + (f" · {b.name}" if b else ""),
            "tag": "dish",
            "route": route,
        }
        for p, b in db.execute(stmt).all()
    ]


def _people_items(users: list[User], route: str, tag: str) -> list[dict]:
    return [
        {
            "id": u.id,
            "title": u.full_name,
            "subtitle": " · ".join(filter(None, [u.phone, u.email])),
            "tag": tag,
            "route": route,
        }
        for u in users
    ]


def _people_query(db: Session, pattern: str, stmt, limit: int) -> list[User]:
    return db.execute(
        stmt.where(
            or_(
                User.full_name.ilike(pattern, escape="\\"),
                User.email.ilike(pattern, escape="\\"),
                User.phone.ilike(pattern, escape="\\"),
            )
        ).order_by(User.full_name).limit(limit)
    ).scalars().all()


@router.get("/search")
def search(
    q: str = Query(min_length=1, max_length=80),
    branch_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF)),
):
    """Grouped, permission-checked search across the records this person may see."""
    query = q.strip()
    if len(query) < 2:
        return {"query": query, "groups": []}
    pattern = _like(query)

    is_owner = user.role == Role.OWNER
    scope: int | None
    if is_owner:
        scope = branch_id
    else:
        if branch_id is not None:
            assert_branch_scope(user, branch_id)
        scope = user.branch_id
        if scope is None:
            raise ApiError(403, "branch_scope", "Your account is not attached to a branch.")
    if scope is not None and not is_owner:
        # defensive: revalidate before any query runs
        assert_branch_scope(user, scope)

    groups: list[dict] = []

    orders = _order_items(db, pattern, scope, MAX_RESULTS)
    if orders:
        groups.append({"key": "orders", "label": "Orders", "items": orders})

    product_route = "#/admin" if user.role in (Role.OWNER, Role.BRANCH_MANAGER) else "#/staff"
    products = _product_items(db, pattern, scope, MAX_RESULTS, product_route)
    if products:
        groups.append({"key": "products", "label": "Menu", "items": products})

    # riders attached to the visible branches (or mine)
    rider_stmt = (
        select(User)
        .join(RiderProfile, RiderProfile.user_id == User.id)
        .where(RiderProfile.approval_status == "approved")
    )
    if scope is not None:
        rider_stmt = rider_stmt.where(RiderProfile.current_branch_id == scope)
    riders = _people_query(db, pattern, rider_stmt, MAX_RESULTS)
    if riders:
        groups.append({"key": "riders", "label": "Riders",
                       "items": _people_items(riders, "#/staff" if not is_owner else "#/admin", "rider")})

    # customers: owner sees everyone, staff only people who have ordered here
    customer_stmt = select(User).where(User.role == Role.CUSTOMER)
    if scope is not None:
        customer_stmt = customer_stmt.where(
            User.id.in_(select(Order.customer_id).where(Order.branch_id == scope))
        )
    customers = _people_query(db, pattern, customer_stmt, MAX_RESULTS)
    if customers:
        groups.append({"key": "customers", "label": "Customers",
                       "items": _people_items(customers, "#/staff", "customer")})

    inventory_stmt = select(InventoryItem).where(
        InventoryItem.name.ilike(pattern, escape="\\")
    )
    if scope is not None:
        inventory_stmt = inventory_stmt.where(InventoryItem.branch_id == scope)
    stock = db.execute(inventory_stmt.order_by(InventoryItem.name).limit(MAX_RESULTS)).scalars().all()
    if stock:
        groups.append({
            "key": "inventory",
            "label": "Inventory",
            "items": [
                {
                    "id": i.id,
                    "title": i.name,
                    "subtitle": f"{i.quantity:g} {i.unit} on hand · reorder at {i.reorder_level:g}",
                    "tag": "low" if i.quantity <= i.reorder_level else "stock",
                    "route": "#/staff",
                }
                for i in stock
            ],
        })

    if is_owner:
        branch_rows = db.execute(
            select(Branch).where(
                or_(
                    Branch.name.ilike(pattern, escape="\\"),
                    Branch.code.ilike(pattern, escape="\\"),
                    Branch.address.ilike(pattern, escape="\\"),
                )
            ).order_by(Branch.name).limit(MAX_RESULTS)
        ).scalars().all()
        if branch_rows:
            groups.append({
                "key": "branches",
                "label": "Branches",
                "items": [
                    {
                        "id": b.id,
                        "title": b.name,
                        "subtitle": b.address,
                        "tag": b.operating_state,
                        "route": "#/admin",
                    }
                    for b in branch_rows
                ],
            })

        employee_stmt = select(User).where(User.role.in_(list(STAFF_ROLES)))
        if scope is not None:
            employee_stmt = employee_stmt.where(User.branch_id == scope)
        employees = _people_query(db, pattern, employee_stmt, MAX_RESULTS)
        if employees:
            groups.append({"key": "employees", "label": "Team",
                           "items": _people_items(employees, "#/admin", "team")})

        payments = db.execute(
            select(Payment, Order)
            .join(Order, Order.id == Payment.order_id, isouter=True)
            .where(
                or_(
                    Payment.provider_ref.ilike(pattern, escape="\\"),
                    Payment.external_id.ilike(pattern, escape="\\"),
                    Payment.payer_msisdn.ilike(pattern, escape="\\"),
                    Payment.provider.ilike(pattern, escape="\\"),
                    Order.order_number.ilike(pattern, escape="\\"),
                )
            )
            .order_by(Payment.id.desc())
            .limit(MAX_RESULTS)
        ).all()
        if payments:
            groups.append({
                "key": "payments",
                "label": "Transactions",
                "items": [
                    {
                        "id": p.id,
                        "title": f"UGX {p.amount_ugx:,} · {p.provider.replace('_', ' ')}",
                        "subtitle": " · ".join(filter(None, [
                            o.order_number if o else None,
                            p.state,
                            p.provider_ref[:10],
                        ])),
                        "tag": p.state,
                        "route": f"#/order/{p.order_id}",
                    }
                    for p, o in payments
                ],
            })

    return {"query": query, "scope": scope, "groups": groups}
