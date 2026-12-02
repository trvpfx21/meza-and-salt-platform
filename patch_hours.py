from pathlib import Path
import ast

# ---------------- models: branch hours + exports -----------------------------
p = Path('app/models/branch.py')
s = p.read_text(encoding='utf-8')
s = s.rstrip() + '''


class BranchHour(Base, TimestampMixin):
    """One opening window per weekday, in the branch's own clock.

    Minutes since midnight keep the math trivial (and 1440 means midnight).
    A closes value below opens means the window runs past midnight.
    """

    __tablename__ = "branch_hours"
    __table_args__ = (UniqueConstraint("branch_id", "weekday"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    weekday: Mapped[int] = mapped_column(Integer)  # 0 = Monday .. 6 = Sunday
    opens_minute: Mapped[int] = mapped_column(Integer, default=540)   # 09:00
    closes_minute: Mapped[int] = mapped_column(Integer, default=1320)  # 22:00
    is_closed: Mapped[bool] = mapped_column(Boolean, default=False)
'''
p.write_text(s, encoding='utf-8')

p = Path('app/models/__init__.py')
s = p.read_text(encoding='utf-8')
s = s.replace(
    'from app.models.branch import Branch, DeliveryZone',
    'from app.models.addresses import CustomerAddress\nfrom app.models.branch import Branch, BranchHour, DeliveryZone',
    1,
)
s = s.replace(
    '    "User", "Branch", "DeliveryZone",',
    '    "User", "Branch", "BranchHour", "CustomerAddress", "DeliveryZone",',
    1,
)
p.write_text(s, encoding='utf-8')

# ---------------- state machine: hours-aware --------------------------------
p = Path('app/services/state_machine.py')
s = p.read_text(encoding='utf-8')
old = '''def effective_state(branch: Branch) -> str:
    """Scheduled/paused states with a past expiry resolve back to 'open' at read time —
    automatic reactivation without a cron job (same idea as product availability)."""
    if branch.operating_state in {"scheduled", "paused"} and branch.state_expires_at:
        exp = branch.state_expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        if exp <= now_utc():
            return "open"
    return branch.operating_state


def is_orderable(branch: Branch) -> bool:
    return branch.is_active and effective_state(branch) == "open"'''
new = '''def effective_state(branch: Branch, hours=None) -> str:
    """Scheduled/paused states with a past expiry resolve back to 'open' at read time —
    automatic reactivation without a cron job (same idea as product availability).

    With a schedule (`hours` rows), an 'open' branch outside its opening window
    reads as 'closed' — the kitchen closes itself at 22:00 without anybody
    pressing a button. Manual pauses/emergency closes still win, and a branch
    with no schedule behaves exactly as before.
    """
    state = branch.operating_state
    if branch.operating_state in {"scheduled", "paused"} and branch.state_expires_at:
        exp = branch.state_expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        if exp <= now_utc():
            state = "open"
    if hours and state == "open":
        from app.services.hours import is_open_at

        if is_open_at(hours, branch) is False:
            return "closed"
    return state


def is_orderable(branch: Branch, hours=None) -> bool:
    return branch.is_active and effective_state(branch, hours) == "open"'''
assert old in s
s = s.replace(old, new, 1)
p.write_text(s, encoding='utf-8')
ast.parse(s)

# ---------------- branches router -------------------------------------------
p = Path('app/routers/branches.py')
s = p.read_text(encoding='utf-8')

s = s.replace(
    'from app.models.branch import Branch, DeliveryZone',
    'from app.models.branch import Branch, BranchHour, DeliveryZone',
    1,
)
s = s.replace(
    'from app.services.state_machine import effective_state, set_branch_state',
    'from app.config import get_settings\nfrom app.services import hours as hours_service\nfrom app.services.state_machine import effective_state, set_branch_state',
    1,
)

s = s.replace(
    '''    orderable: bool
    delivery_radius_m: int

    model_config = {"from_attributes": True}''',
    '''    orderable: bool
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

    model_config = {"from_attributes": True}''',
    1,
)

old_serialize = '''def serialize(b: Branch) -> BranchOut:
    eff = effective_state(b)
    return BranchOut(
        id=b.id, code=b.code, name=b.name, address=b.address, phone=b.phone,
        latitude=b.latitude, longitude=b.longitude, coordinate_source=b.coordinate_source,
        is_active=b.is_active, operating_state=b.operating_state, effective_state=eff,
        operating_reason=b.operating_reason, state_expires_at=b.state_expires_at,
        orderable=bool(b.is_active and eff == "open"), delivery_radius_m=b.delivery_radius_m,
    )'''
new_serialize = '''def branch_hours(db: Session, branch_id: int) -> list[BranchHour]:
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
    )'''
assert old_serialize in s
s = s.replace(old_serialize, new_serialize, 1)

# every caller of serialize()
s = s.replace('return [serialize(b) for b in rows]', 'return [serialize(db, b) for b in rows]', 1)
s = s.replace('    return serialize(b)', '    return serialize(db, b)', 1)
s = s.replace('''    db.commit()
    db.refresh(b)
    return serialize(b)''', '''    db.commit()
    db.refresh(b)
    return serialize(db, b)''')
assert s.count('return serialize(db, b)') >= 4, s.count('return serialize(db, b)')

# nearest-branch: respect the schedule too
s = s.replace(
    '''            "orderable": bool(b.is_active and effective_state(b) == "open"),''',
    '''            "orderable": bool(b.is_active and effective_state(b, branch_hours(db, b.id)) == "open"),''',
    1,
)

# hours endpoints, appended
s = s.rstrip() + '''


# --- opening hours ------------------------------------------------------------
class HourIn(BaseModel):
    weekday: int = Field(ge=0, le=6)
    opens: str = Field(pattern=r"^([01]\\d|2[0-3]):[0-5]\\d$")
    closes: str = Field(pattern=r"^(24:00|([01]\\d|2[0-3]):[0-5]\\d)$")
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
'''
p.write_text(s, encoding='utf-8')
ast.parse(s)

# ---------------- main: register addresses router ----------------------------
p = Path('app/main.py')
s = p.read_text(encoding='utf-8')
s = s.replace(
    'from app.routers import auth, branches, cart, catalog, content, dispatch, misc, orders, payments, realtime',
    'from app.routers import (\n        addresses,\n        auth,\n        branches,\n        cart,\n        catalog,\n        content,\n        dispatch,\n        misc,\n        orders,\n        payments,\n        realtime,\n    )',
    1,
)
s = s.replace(
    'for mod in (auth, branches, catalog, cart, orders, dispatch, payments, misc, content):',
    'for mod in (auth, addresses, branches, catalog, cart, orders, dispatch, payments, misc, content):',
    1,
)
p.write_text(s, encoding='utf-8')
ast.parse(s)

# ---------------- cart: hours gating, minimum info, reorder -----------------
p = Path('app/routers/cart.py')
s = p.read_text(encoding='utf-8')
s = s.replace(
    'from app.models.branch import Branch, DeliveryZone',
    'from app.models.branch import Branch, BranchHour, DeliveryZone',
    1,
)
s = s.replace(
    '''def _option_map(db: Session, option_ids: list[int]) -> dict[int, Option]:''',
    '''def _branch_hours(db: Session, branch_id: int) -> list[BranchHour]:
    return db.execute(select(BranchHour).where(BranchHour.branch_id == branch_id)).scalars().all()


def _option_map(db: Session, option_ids: list[int]) -> dict[int, Option]:''',
    1,
)

# minimum-order visibility
s = s.replace(
    '''    fee = 0
    if delivery_type == "delivery":''',
    '''    fee = 0
    min_order = 0
    if delivery_type == "delivery":''',
    1,
)
s = s.replace(
    '''            fee = zone.fee_ugx
            if subtotal and subtotal < zone.min_order_ugx:''',
    '''            fee = zone.fee_ugx
            min_order = zone.min_order_ugx
            if subtotal and subtotal < zone.min_order_ugx:''',
    1,
)
s = s.replace(
    '''        "loyalty_to_earn": subtotal // LOYALTY_PER_UGX,''',
    '''        "loyalty_to_earn": subtotal // LOYALTY_PER_UGX,
        "min_order_ugx": min_order,
        "to_minimum_ugx": max(0, min_order - subtotal),''',
    1,
)

# gating uses the schedule
s = s.replace(
    '''    branch_blockers = []
    if not is_orderable(branch):
        branch_blockers.append(f"branch_{branch.operating_state}")
    return {**totals, "branch_orderable": is_orderable(branch), "branch_blockers": branch_blockers,
            "orderable": not totals["problems"] and is_orderable(branch)}''',
    '''    open_now = is_orderable(branch, _branch_hours(db, branch.id))
    branch_blockers = []
    if not open_now:
        branch_blockers.append(f"branch_{effective_state(branch, _branch_hours(db, branch.id))}")
    return {**totals, "branch_orderable": open_now, "branch_blockers": branch_blockers,
            "orderable": not totals["problems"] and open_now}''',
    1,
)
s = s.replace(
    '''    if not is_orderable(branch):
        # pause/schedule/emergency gate NEW orders only — existing ones keep flowing
        raise ApiError(409, "branch_not_orderable",
                       f"Branch is {effective_state(branch)} right now.")''',
    '''    if not is_orderable(branch, _branch_hours(db, branch.id)):
        # pause/schedule/emergency/closed-hours gate NEW orders only — existing ones keep flowing
        raise ApiError(409, "branch_not_orderable",
                       f"Branch is {effective_state(branch, _branch_hours(db, branch.id))} right now.")''',
    1,
)
s = s.replace(
    '''    if not is_orderable(branch):
        raise ApiError(409, "branch_not_orderable", "Branch is not accepting orders.")''',
    '''    if not is_orderable(branch, _branch_hours(db, branch.id)):
        raise ApiError(409, "branch_not_orderable", "Branch is not accepting orders.")''',
    1,
)

# one-tap reorder
s = s.rstrip() + '''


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

        unit = product.price_ugx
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
'''
p.write_text(s, encoding='utf-8')
ast.parse(s)
print('backend patched')
