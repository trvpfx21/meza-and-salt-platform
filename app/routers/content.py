"""Storefront content: the hero carousel the owner controls.

GET is public (customers need it); every write is owner-only.
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import ApiError
from app.models.branch import Branch
from app.models.catalog import Product
from app.models.content import HeroSlide
from app.security import Role, get_current_user, require_roles

router = APIRouter(prefix="/api", tags=["content"])


class SlideIn(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    blurb: str | None = Field(default=None, max_length=240)
    badge: str | None = Field(default=None, max_length=40)
    product_id: int | None = None
    image_url: str | None = Field(default=None, max_length=500)
    branch_id: int | None = None
    sort: int = 0


class SlidePatch(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=120)
    blurb: str | None = Field(default=None, max_length=240)
    badge: str | None = Field(default=None, max_length=40)
    product_id: int | None = None
    image_url: str | None = Field(default=None, max_length=500)
    sort: int | None = None
    is_active: bool | None = None


def _out(db: Session, s: HeroSlide) -> dict:
    product = db.get(Product, s.product_id) if s.product_id else None
    return {
        "id": s.id,
        "branch_id": s.branch_id,
        "title": s.title,
        "blurb": s.blurb,
        "badge": s.badge,
        "image_url": s.image_url,
        "sort": s.sort,
        "is_active": s.is_active,
        "product": {
            "id": product.id, "name": product.name, "price_ugx": product.price_ugx,
            "image_url": product.image_url, "is_active": product.is_active,
        } if product else None,
    }


@router.get("/hero-slides")
def list_slides(branch_id: int | None = None, db: Session = Depends(get_db)):
    """Customer-facing slides for a branch (plus the ones meant for all branches)."""
    q = select(HeroSlide).where(HeroSlide.is_active.is_(True))
    if branch_id is not None:
        q = q.where(or_(HeroSlide.branch_id.is_(None), HeroSlide.branch_id == branch_id))
    rows = db.execute(q.order_by(HeroSlide.sort, HeroSlide.id)).scalars().all()
    return [_out(db, s) for s in rows]


@router.get("/hero-slides/all")
def list_all(db: Session = Depends(get_db),
             user=Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    """Owner view: includes inactive slides so they can be re-enabled."""
    rows = db.execute(select(HeroSlide).order_by(HeroSlide.sort, HeroSlide.id)).scalars().all()
    return [_out(db, s) for s in rows]


@router.post("/hero-slides", status_code=201)
def create_slide(payload: SlideIn, db: Session = Depends(get_db),
                 user=Depends(require_roles(Role.OWNER))):
    if payload.product_id is not None and db.get(Product, payload.product_id) is None:
        raise ApiError(404, "product_not_found", "That product does not exist.")
    if payload.branch_id is not None and db.get(Branch, payload.branch_id) is None:
        raise ApiError(404, "branch_not_found", "That branch does not exist.")
    slide = HeroSlide(**payload.model_dump())
    db.add(slide)
    db.commit()
    db.refresh(slide)
    return _out(db, slide)


@router.patch("/hero-slides/{slide_id}")
def update_slide(slide_id: int, payload: SlidePatch, db: Session = Depends(get_db),
                 user=Depends(require_roles(Role.OWNER))):
    slide = db.get(HeroSlide, slide_id)
    if slide is None:
        raise ApiError(404, "not_found", "Slide not found.")
    data = payload.model_dump(exclude_unset=True)
    if "product_id" in data and data["product_id"] is not None:
        if db.get(Product, data["product_id"]) is None:
            raise ApiError(404, "product_not_found", "That product does not exist.")
    for field, value in data.items():
        setattr(slide, field, value)
    db.commit()
    db.refresh(slide)
    return _out(db, slide)


@router.delete("/hero-slides/{slide_id}", status_code=204)
def delete_slide(slide_id: int, db: Session = Depends(get_db),
                 user=Depends(require_roles(Role.OWNER))):
    slide = db.get(HeroSlide, slide_id)
    if slide is None:
        raise ApiError(404, "not_found", "Slide not found.")
    db.delete(slide)
    db.commit()
