import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import ApiError
from app.models.auth import User
from app.models.branch import Branch
from app.models.catalog import BranchProductAvailability, Category, Option, OptionGroup, Product
from app.models.misc import Review
from app.security import Role, assert_branch_scope, require_roles
from app.services.pricing import active_discount_percent, selling_price
from app.services.state_machine import now_utc

router = APIRouter(prefix="/api", tags=["catalog"])


def effective_available(avail: BranchProductAvailability | None) -> bool:
    """state=='available' OR timed-unavailability whose deadline has passed (auto-reactivation)."""
    if avail is None:
        return True
    if avail.state == "available":
        return True
    if avail.available_until:
        exp = avail.available_until
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=now_utc().tzinfo)
        return exp <= now_utc()  # deadline passed => reactivated
    return False


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    position: int = 0


class ProductIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    price_ugx: int = Field(gt=0, le=10_000_000)
    category_id: int | None = None
    image_url: str | None = None
    position: int = 0
    # None on update means "leave it as it is"; on create it means "active"
    is_active: bool | None = None
    # owner sale: percent off the list price, optionally until a date
    discount_percent: int = Field(default=0, ge=0, le=90)
    discount_ends_at: datetime | None = None


class CategoryPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    position: int | None = None
    is_active: bool | None = None


class OptionGroupIn(BaseModel):
    name: str
    required: bool = False
    min_select: int = 0
    max_select: int = 1
    position: int = 0


class OptionIn(BaseModel):
    name: str
    price_delta_ugx: int = 0
    position: int = 0


class AvailabilityIn(BaseModel):
    state: str = Field(pattern="^(available|unavailable)$")
    available_until: datetime | None = None  # timed unavailability -> auto reactivation
    reason: str | None = None


def _branch_or_404(db: Session, branch_id: int) -> Branch:
    b = db.get(Branch, branch_id)
    if b is None:
        raise ApiError(404, "not_found", "Branch not found.")
    return b


@router.get("/branches/{branch_id}/menu")
def get_menu(branch_id: int, db: Session = Depends(get_db)):
    _branch_or_404(db, branch_id)
    cats = db.execute(
        select(Category).where(Category.branch_id == branch_id, Category.is_active.is_(True))
        .order_by(Category.position, Category.id)
    ).scalars().all()
    products = db.execute(
        select(Product).where(Product.branch_id == branch_id, Product.is_active.is_(True))
        .order_by(Product.position, Product.id)
    ).scalars().all()
    avails = {
        a.product_id: a
        for a in db.execute(
            select(BranchProductAvailability).where(BranchProductAvailability.branch_id == branch_id)
        ).scalars()
    }
    product_ids = [p.id for p in products] or [-1]
    # Dish ratings are public: customers see the average before they order.
    ratings = {
        pid: (round(float(avg), 1), int(count))
        for pid, avg, count in db.execute(
            select(Review.product_id, func.avg(Review.rating), func.count(Review.id))
            .where(Review.product_id.in_(product_ids))
            .group_by(Review.product_id)
        ).all()
    }
    groups = db.execute(
        select(OptionGroup).where(OptionGroup.product_id.in_(product_ids))
    ).scalars().all()
    opts = db.execute(
        select(Option).where(Option.group_id.in_([g.id for g in groups] or [-1]))
    ).scalars().all()

    def opt_dict(o: Option) -> dict:
        return {"id": o.id, "name": o.name, "price_delta_ugx": o.price_delta_ugx,
                "is_active": o.is_active, "position": o.position}

    group_map: dict[int, list] = {}
    for g in sorted(groups, key=lambda x: (x.position, x.id)):
        group_map.setdefault(g.product_id, []).append({
            "id": g.id, "name": g.name, "required": g.required,
            "min_select": g.min_select, "max_select": g.max_select,
            "options": [opt_dict(o) for o in sorted(
                [x for x in opts if x.group_id == g.id and x.is_active], key=lambda x: x.position)],
        })

    out_cats = []
    for c in cats:
        items = []
        for p in [x for x in products if x.category_id == c.id]:
            av = avails.get(p.id)
            rating_avg, rating_count = ratings.get(p.id, (None, 0))
            discount = active_discount_percent(p)
            items.append({
                "id": p.id, "name": p.name, "description": p.description,
                "category_id": p.category_id,
                # price_ugx is what the customer pays; list_price_ugx is the struck-through price
                "price_ugx": selling_price(p), "list_price_ugx": p.price_ugx,
                "discount_percent": discount,
                "discount_ends_at": p.discount_ends_at if discount else None,
                "image_url": p.image_url,
                "rating_avg": rating_avg, "rating_count": rating_count,
                "available": effective_available(av),
                "available_until": av.available_until if av and not effective_available(av) else None,
                "option_groups": group_map.get(p.id, []),
            })
        out_cats.append({"id": c.id, "name": c.name, "position": c.position, "products": items})
    return {"branch_id": branch_id, "categories": out_cats}


@router.post("/branches/{branch_id}/categories", status_code=201)
def create_category(branch_id: int, payload: CategoryIn, db: Session = Depends(get_db),
                    user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    _branch_or_404(db, branch_id)
    assert_branch_scope(user, branch_id)
    c = Category(branch_id=branch_id, **payload.model_dump())
    db.add(c)
    db.commit()
    db.refresh(c)
    return {"id": c.id, "name": c.name}


@router.post("/branches/{branch_id}/products", status_code=201)
def create_product(branch_id: int, payload: ProductIn, db: Session = Depends(get_db),
                   user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    _branch_or_404(db, branch_id)
    assert_branch_scope(user, branch_id)
    p = Product(branch_id=branch_id, **payload.model_dump(exclude={"is_active"}))
    if payload.is_active is not None:
        p.is_active = payload.is_active
    db.add(p)
    db.commit()
    db.refresh(p)
    return {"id": p.id, "name": p.name, "price_ugx": p.price_ugx}


@router.patch("/branches/{branch_id}/products/{product_id}")
def update_product(branch_id: int, product_id: int, payload: ProductIn,
                   db: Session = Depends(get_db),
                   user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    _branch_or_404(db, branch_id)
    assert_branch_scope(user, branch_id)
    p = db.scalar(select(Product).where(Product.id == product_id, Product.branch_id == branch_id))
    if p is None:
        raise ApiError(404, "not_found", "Product not found in this branch.")
    data = payload.model_dump()
    p.name = data["name"]
    p.price_ugx = data["price_ugx"]
    p.description = data["description"]
    p.category_id = data["category_id"]
    p.image_url = data["image_url"]  # None clears the photo
    p.position = data["position"]
    p.discount_percent = data.get("discount_percent") or 0
    p.discount_ends_at = data.get("discount_ends_at")
    if data["is_active"] is not None:
        p.is_active = data["is_active"]
    db.commit()
    return {"id": p.id, "updated": True,
            "price_ugx": selling_price(p), "list_price_ugx": p.price_ugx,
            "discount_percent": active_discount_percent(p)}


@router.delete("/branches/{branch_id}/products/{product_id}")
def remove_product(branch_id: int, product_id: int, db: Session = Depends(get_db),
                   user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    """Take a dish off the menu.

    Soft delete: orders already placed keep their item snapshots, so nothing in
    history changes — the dish simply stops being listed and sold.
    """
    _branch_or_404(db, branch_id)
    assert_branch_scope(user, branch_id)
    p = db.scalar(select(Product).where(Product.id == product_id, Product.branch_id == branch_id))
    if p is None:
        raise ApiError(404, "not_found", "Product not found in this branch.")
    p.is_active = False
    db.commit()
    return {"id": p.id, "removed": True}


class DiscountIn(BaseModel):
    percent: int = Field(ge=0, le=90)
    ends_at: datetime | None = None


@router.patch("/branches/{branch_id}/products/{product_id}/discount")
def set_discount(branch_id: int, product_id: int, payload: DiscountIn,
                 db: Session = Depends(get_db),
                 user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    """Put a dish on sale, change the percentage, or end the sale (percent=0)."""
    _branch_or_404(db, branch_id)
    assert_branch_scope(user, branch_id)
    p = db.scalar(select(Product).where(Product.id == product_id, Product.branch_id == branch_id))
    if p is None:
        raise ApiError(404, "not_found", "Product not found in this branch.")
    p.discount_percent = payload.percent
    p.discount_ends_at = payload.ends_at if payload.percent else None
    db.commit()
    db.refresh(p)
    return {
        "id": p.id, "name": p.name,
        "discount_percent": active_discount_percent(p),
        "discount_ends_at": p.discount_ends_at,
        "list_price_ugx": p.price_ugx, "price_ugx": selling_price(p),
    }


@router.patch("/branches/{branch_id}/categories/{category_id}")
def update_category(branch_id: int, category_id: int, payload: CategoryPatch,
                    db: Session = Depends(get_db),
                    user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    _branch_or_404(db, branch_id)
    assert_branch_scope(user, branch_id)
    c = db.scalar(select(Category).where(Category.id == category_id,
                                         Category.branch_id == branch_id))
    if c is None:
        raise ApiError(404, "not_found", "Category not found in this branch.")
    if payload.name is not None:
        c.name = payload.name
    if payload.position is not None:
        c.position = payload.position
    if payload.is_active is not None:
        c.is_active = payload.is_active
    db.commit()
    return {"id": c.id, "name": c.name, "is_active": c.is_active}


# --- photo upload ------------------------------------------------------------
UPLOAD_DIR = Path(__file__).resolve().parents[1] / "static" / "uploads"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
ALLOWED = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def _looks_like_image(data: bytes) -> bool:
    """Trust the bytes, not the filename — a renamed script must not get in."""
    return (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        or data.startswith(b"\xff\xd8\xff")
        or data.startswith(b"GIF87a")
        or data.startswith(b"GIF89a")
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    )


@router.post("/uploads", status_code=201)
async def upload_image(file: UploadFile = File(...),
                       user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    """Store a menu photo and return its public URL.

    Local disk under /static/uploads is deliberate for this stage; swapping in
    object storage later only changes this one function.
    """
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED:
        raise ApiError(415, "unsupported_type", "Use a JPG, PNG, WEBP or GIF image.")
    data = await file.read()
    if not data:
        raise ApiError(400, "empty_file", "The file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ApiError(413, "too_large", "Images must be 5 MB or smaller.")
    if not _looks_like_image(data):
        raise ApiError(415, "unsupported_type", "That file is not a real image.")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex[:16]}{ext}"
    (UPLOAD_DIR / name).write_bytes(data)
    return {"url": f"/static/uploads/{name}", "bytes": len(data)}


@router.post("/branches/{branch_id}/products/{product_id}/option-groups", status_code=201)
def create_option_group(branch_id: int, product_id: int, payload: OptionGroupIn,
                        db: Session = Depends(get_db),
                        user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    _branch_or_404(db, branch_id)
    assert_branch_scope(user, branch_id)
    p = db.scalar(select(Product).where(Product.id == product_id, Product.branch_id == branch_id))
    if p is None:
        raise ApiError(404, "not_found", "Product not found in this branch.")
    g = OptionGroup(product_id=product_id, **payload.model_dump())
    db.add(g)
    db.commit()
    db.refresh(g)
    return {"id": g.id, "name": g.name}


@router.post("/option-groups/{group_id}/options", status_code=201)
def create_option(group_id: int, payload: OptionIn, db: Session = Depends(get_db),
                  user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    g = db.get(OptionGroup, group_id)
    if g is None:
        raise ApiError(404, "not_found", "Option group not found.")
    p = db.get(Product, g.product_id)
    assert_branch_scope(user, p.branch_id if p else None)
    o = Option(group_id=group_id, **payload.model_dump())
    db.add(o)
    db.commit()
    db.refresh(o)
    return {"id": o.id, "name": o.name}


@router.post("/branches/{branch_id}/products/{product_id}/availability", status_code=201)
def set_availability(branch_id: int, product_id: int, payload: AvailabilityIn,
                     db: Session = Depends(get_db),
                     user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF))):
    """Per-branch availability with automatic timed reactivation.

    BRANCH ISOLATION: staff may only change availability on their own branch.
    """
    _branch_or_404(db, branch_id)
    assert_branch_scope(user, branch_id)
    p = db.scalar(select(Product).where(Product.id == product_id, Product.branch_id == branch_id))
    if p is None:
        raise ApiError(404, "not_found", "Product not found in this branch.")

    avail = db.scalar(select(BranchProductAvailability).where(
        BranchProductAvailability.branch_id == branch_id,
        BranchProductAvailability.product_id == product_id,
    ))
    if avail is None:
        avail = BranchProductAvailability(branch_id=branch_id, product_id=product_id)
        db.add(avail)
    avail.state = payload.state
    avail.available_until = payload.available_until
    avail.reason = payload.reason
    db.commit()
    return {"product_id": product_id, "state": avail.state,
            "available_until": avail.available_until,
            "available_now": effective_available(avail)}


@router.get("/branches/{branch_id}/availability")
def list_availability(branch_id: int, db: Session = Depends(get_db),
                      user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER, Role.BRANCH_STAFF))):
    _branch_or_404(db, branch_id)
    assert_branch_scope(user, branch_id)
    rows = db.execute(select(BranchProductAvailability).where(
        BranchProductAvailability.branch_id == branch_id)).scalars().all()
    return [{"product_id": a.product_id, "state": a.state, "available_until": a.available_until,
             "reason": a.reason, "available_now": effective_available(a)} for a in rows]
