"""Saved delivery addresses for customers.

Scoped strictly by the signed-in user: one customer must never see, edit or
delete another customer's addresses.
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import ApiError
from app.models.addresses import CustomerAddress
from app.models.auth import User
from app.models.branch import DeliveryZone
from app.security import Role, require_roles

router = APIRouter(prefix="/api", tags=["addresses"])

MAX_ADDRESSES = 10


class AddressIn(BaseModel):
    label: str = Field(default="Home", min_length=1, max_length=48)
    line_text: str = Field(min_length=3, max_length=500)
    latitude: float | None = None
    longitude: float | None = None
    zone_id: int | None = None
    is_default: bool = False


class AddressPatch(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=48)
    line_text: str | None = Field(default=None, min_length=3, max_length=500)
    latitude: float | None = None
    longitude: float | None = None
    zone_id: int | None = None
    is_default: bool | None = None


def _out(a: CustomerAddress) -> dict:
    return {
        "id": a.id,
        "label": a.label,
        "line_text": a.line_text,
        "latitude": a.latitude,
        "longitude": a.longitude,
        "zone_id": a.zone_id,
        "is_default": a.is_default,
    }


def _check_zone(db: Session, zone_id: int | None) -> int | None:
    if zone_id is None:
        return None
    zone = db.get(DeliveryZone, zone_id)
    if zone is None:
        raise ApiError(422, "unknown_zone", "That delivery zone does not exist.")
    return zone.id


def _clear_defaults(db: Session, user_id: int, keep_id: int | None = None) -> None:
    rows = db.execute(select(CustomerAddress).where(CustomerAddress.user_id == user_id)).scalars().all()
    for row in rows:
        if row.id != keep_id:
            row.is_default = False


@router.get("/me/addresses")
def list_addresses(db: Session = Depends(get_db), user: User = Depends(require_roles(Role.CUSTOMER))):
    rows = db.execute(
        select(CustomerAddress).where(CustomerAddress.user_id == user.id).order_by(
            CustomerAddress.is_default.desc(), CustomerAddress.id
        )
    ).scalars().all()
    return [_out(a) for a in rows]


@router.post("/me/addresses", status_code=201)
def create_address(payload: AddressIn, db: Session = Depends(get_db),
                   user: User = Depends(require_roles(Role.CUSTOMER))):
    count = len(db.execute(
        select(CustomerAddress).where(CustomerAddress.user_id == user.id)
    ).scalars().all())
    if count >= MAX_ADDRESSES:
        raise ApiError(422, "too_many_addresses", f"You can save {MAX_ADDRESSES} addresses.")
    zone_id = _check_zone(db, payload.zone_id)
    first = count == 0
    addr = CustomerAddress(
        user_id=user.id, label=payload.label.strip(), line_text=payload.line_text.strip(),
        latitude=payload.latitude, longitude=payload.longitude, zone_id=zone_id,
        is_default=payload.is_default or first,
    )
    db.add(addr)
    db.flush()
    if addr.is_default:
        _clear_defaults(db, user.id, keep_id=addr.id)
    db.commit()
    db.refresh(addr)
    return _out(addr)


@router.patch("/me/addresses/{address_id}")
def update_address(address_id: int, payload: AddressPatch, db: Session = Depends(get_db),
                   user: User = Depends(require_roles(Role.CUSTOMER))):
    addr = db.get(CustomerAddress, address_id)
    if addr is None or addr.user_id != user.id:
        raise ApiError(404, "not_found", "Address not found.")
    data = payload.model_dump()
    if data["label"] is not None:
        addr.label = data["label"].strip()
    if data["line_text"] is not None:
        addr.line_text = data["line_text"].strip()
    if data["latitude"] is not None:
        addr.latitude = data["latitude"]
    if data["longitude"] is not None:
        addr.longitude = data["longitude"]
    if data["zone_id"] is not None:
        addr.zone_id = _check_zone(db, data["zone_id"])
    if data["is_default"] is not None:
        addr.is_default = data["is_default"]
        if addr.is_default:
            _clear_defaults(db, user.id, keep_id=addr.id)
    db.commit()
    db.refresh(addr)
    return _out(addr)


@router.delete("/me/addresses/{address_id}")
def delete_address(address_id: int, db: Session = Depends(get_db),
                   user: User = Depends(require_roles(Role.CUSTOMER))):
    addr = db.get(CustomerAddress, address_id)
    if addr is None or addr.user_id != user.id:
        raise ApiError(404, "not_found", "Address not found.")
    was_default = addr.is_default
    db.delete(addr)
    db.flush()
    if was_default:
        nxt = db.execute(
            select(CustomerAddress).where(CustomerAddress.user_id == user.id).order_by(CustomerAddress.id)
        ).scalars().first()
        if nxt is not None:
            nxt.is_default = True
    db.commit()
    return {"id": address_id, "deleted": True}
