from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import ApiError
from app.models.auth import User
from app.models.branch import Branch, BranchHour, DeliveryZone
from app.security import Role, assert_branch_scope, get_current_user, require_roles
from app.config import get_settings
from app.services import hours as hours_service
from app.services.state_machine import effective_state, set_branch_state

router = APIRouter(prefix="/api", tags=["branches"])


class BranchOut(BaseModel):
    id: int
    code: str
    name: str
    address: str
    phone: str | None
    latitude: float
    longitude: float
    coordinate_source: str
    is_active: bool
    operating_state: str          # raw stored state
    effective_state: str          # after scheduled/pause expiry (auto-reactivation)
    operating_reason: str | None
    state_expires_at: datetime | None
    orderable: bool
    delivery_radius_m: int
    # opening hours (None/False when the branch has no schedule configured)
    has_hours: bool = False
    open_now: bool | None = None
    hours_today: dict | None = None
    next_open_at: datetime | None = None
    # what a customer can expect before they even fill a cart
    delivery_fee_from_ugx: int | None = None
    min_order_ugx: int | None = None
    prep_minutes: int = 20

    model_config = {"from_attributes": True}


def branch_hours(db: Session, branch_id: int) -> list[BranchHour]:
    return db.execute(
        select(BranchHour).where(BranchHour.branch_id == branch_id).order_by(BranchHour.weekday)
    ).scalars().all()


def delivery_summary(db: Session, branch_id: int) -> tuple[int | None, int | None]:
    """Cheapest fee and lowest minimum across the branch's active zones."""
    zones = db.execute(
        select(DeliveryZone).where(DeliveryZone.branch_id == branch_id,
                                   DeliveryZone.is_active.is_(True))
    ).scalars().all()
    if not zones:
        return None, None
    return min(z.fee_ugx for z in zones), min(z.min_order_ugx for z in zones)


def serialize(db: Session, b: Branch) -> BranchOut:
    rows = branch_hours(db, b.id)
    eff = effective_state(b, rows)
    open_now = hours_service.is_open_at(rows, b)
    fee_from, min_order = delivery_summary(db, b.id)
    return BranchOut(
        id=b.id, code=b.code, name=b.name, address=b.address, phone=b.phone,
        latitude=b.latitude, longitude=b.longitude, coordinate_source=b.coordinate_source,
        is_active=b.is_active, operating_state=b.operating_state, effective_state=eff,
        operating_reason=b.operating_reason, state_expires_at=b.state_expires_at,
        orderable=bool(b.is_active and eff == "open"), delivery_radius_m=b.delivery_radius_m,
        has_hours=bool(rows), open_now=open_now,
        hours_today=hours_service.today_window(rows, b),
        next_open_at=(hours_service.next_open_at(rows, b) if rows and open_now is False else None),
        delivery_fee_from_ugx=fee_from, min_order_ugx=min_order,
        prep_minutes=get_settings().prep_minutes,
    )


class BranchCreateIn(BaseModel):
    code: str = Field(min_length=2, max_length=32)
    name: str = Field(min_length=2, max_length=120)
    address: str = Field(min_length=3, max_length=255)
    phone: str | None = None
    latitude: float
    longitude: float
    coordinate_source: str = "field_verified"  # owner must confirm on-site (docs/08)
    delivery_radius_m: int = 6000


class BranchStateIn(BaseModel):
    state: str = Field(pattern="^(open|paused|scheduled|emergency_closed)$")
    reason: str | None = Field(default=None, max_length=255)
    expires_at: datetime | None = None


@router.get("/branches", response_model=list[BranchOut])
def list_branches(db: Session = Depends(get_db)):
    rows = db.execute(select(Branch).where(Branch.is_active.is_(True)).order_by(Branch.id)).scalars().all()
    return [serialize(db, b) for b in rows]


@router.get("/branches/{branch_id}", response_model=BranchOut)
def get_branch(branch_id: int, db: Session = Depends(get_db)):
    b = db.get(Branch, branch_id)
    if b is None:
        raise ApiError(404, "not_found", "Branch not found.")
    return serialize(db, b)


@router.post("/branches", response_model=BranchOut, status_code=201)
def create_branch(payload: BranchCreateIn, db: Session = Depends(get_db),
                  user: User = Depends(require_roles(Role.OWNER))):
    exists = db.scalar(select(Branch).where(Branch.code == payload.code))
    if exists:
        raise ApiError(409, "code_taken", "Branch code already exists.")
    b = Branch(**payload.model_dump())
    db.add(b)
    db.commit()
    db.refresh(b)
    return serialize(db, b)


@router.patch("/branches/{branch_id}", response_model=BranchOut)
def update_branch(branch_id: int, payload: BranchCreateIn, db: Session = Depends(get_db),
                  user: User = Depends(require_roles(Role.OWNER))):
    b = db.get(Branch, branch_id)
    if b is None:
        raise ApiError(404, "not_found", "Branch not found.")
    for k, v in payload.model_dump().items():
        setattr(b, k, v)
    db.commit()
    db.refresh(b)
    return serialize(db, b)


@router.post("/branches/{branch_id}/state", response_model=BranchOut)
def change_state(branch_id: int, payload: BranchStateIn, db: Session = Depends(get_db),
                 user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    """Pause / resume / schedule / emergency-close.

    BRANCH ISOLATION: a manager may only change their OWN branch's state.
    Pausing NEVER cancels orders — it only gates new checkouts (state_machine).
    """
    b = db.get(Branch, branch_id)
    if b is None:
        raise ApiError(404, "not_found", "Branch not found.")
    assert_branch_scope(user, b.id)
    set_branch_state(db, b, payload.state, payload.reason, payload.expires_at, actor_id=user.id)
    db.commit()
    db.refresh(b)
    return serialize(db, b)


@router.get("/branches/{branch_id}/zones")
def list_zones(branch_id: int, db: Session = Depends(get_db)):
    zones = db.execute(select(DeliveryZone).where(DeliveryZone.branch_id == branch_id)).scalars().all()
    return [{"id": z.id, "name": z.name, "fee_ugx": z.fee_ugx,
             "min_order_ugx": z.min_order_ugx, "is_active": z.is_active} for z in zones]


@router.get("/nearest-branch")
def nearest_branch(lat: float, lon: float, db: Session = Depends(get_db)):
    """Closest open branch to the customer, with straight-line distance.

    Used to preselect the branch on the storefront when the browser shares a
    location. Distance is crow-flies; the delivery zone still decides whether
    the branch actually delivers there.
    """
    from app.services.dispatch import haversine_m

    rows = db.execute(select(Branch).where(Branch.is_active.is_(True))).scalars().all()
    if not rows:
        raise ApiError(404, "no_branches", "No active branches.")
    best = None
    for b in rows:
        d = haversine_m(lat, lon, b.latitude, b.longitude)
        candidate = {
            "branch_id": b.id, "name": b.name, "address": b.address,
            "distance_m": round(d), "within_radius": d <= (b.delivery_radius_m or 6000),
            "orderable": bool(b.is_active and effective_state(b, branch_hours(db, b.id)) == "open"),
        }
        if best is None or candidate["distance_m"] < best["distance_m"]:
            best = candidate
    return best


# --- opening hours ------------------------------------------------------------
class HourIn(BaseModel):
    weekday: int = Field(ge=0, le=6)
    opens: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    closes: str = Field(pattern=r"^(24:00|([01]\d|2[0-3]):[0-5]\d)$")
    is_closed: bool = False


class HoursIn(BaseModel):
    schedule: list[HourIn]


def _minutes(value: str) -> int:
    hh, mm = value.split(":")
    return int(hh) * 60 + int(mm)


def _clock(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}" if minute < 1440 else "24:00"


def _hours_payload(db: Session, b: Branch) -> dict:
    rows = branch_hours(db, b.id)
    by_day = {r.weekday: r for r in rows}
    return {
        "branch_id": b.id,
        "timezone": b.timezone,
        "has_hours": bool(rows),
        "open_now": hours_service.is_open_at(rows, b),
        "next_open_at": hours_service.next_open_at(rows, b),
        "days": [
            {
                "weekday": day,
                "label": hours_service.WEEKDAY_LABELS[day],
                "opens": _clock(by_day[day].opens_minute) if day in by_day else None,
                "closes": _clock(by_day[day].closes_minute) if day in by_day else None,
                "is_closed": by_day[day].is_closed if day in by_day else True,
            }
            for day in range(7)
        ],
    }


@router.get("/branches/{branch_id}/hours")
def get_hours(branch_id: int, db: Session = Depends(get_db)):
    b = db.get(Branch, branch_id)
    if b is None:
        raise ApiError(404, "not_found", "Branch not found.")
    return _hours_payload(db, b)


@router.put("/branches/{branch_id}/hours")
def set_hours(branch_id: int, payload: HoursIn, db: Session = Depends(get_db),
              user: User = Depends(require_roles(Role.OWNER, Role.BRANCH_MANAGER))):
    """Replace the whole weekly schedule.

    BRANCH ISOLATION: a manager can only set their own branch's hours.
    An empty schedule clears the hours and hands control back to the manual
    open/paused switch.
    """
    b = db.get(Branch, branch_id)
    if b is None:
        raise ApiError(404, "not_found", "Branch not found.")
    assert_branch_scope(user, b.id)

    seen: set[int] = set()
    validated: list[tuple[int, int, int, bool]] = []
    for row in payload.schedule:
        if row.weekday in seen:
            raise ApiError(422, "duplicate_weekday", "Each weekday can appear once.")
        seen.add(row.weekday)
        opens, closes = _minutes(row.opens), _minutes(row.closes)
        if not row.is_closed and opens >= closes:
            raise ApiError(422, "invalid_window",
                           f"{hours_service.WEEKDAY_LABELS[row.weekday]}: closing time must be after opening.")
        validated.append((row.weekday, opens, closes, row.is_closed))

    for old in branch_hours(db, b.id):
        db.delete(old)
    db.flush()
    for weekday, opens, closes, is_closed in validated:
        db.add(BranchHour(branch_id=b.id, weekday=weekday, opens_minute=opens,
                          closes_minute=closes, is_closed=is_closed))
    db.commit()
    return _hours_payload(db, b)
