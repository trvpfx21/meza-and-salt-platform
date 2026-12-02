"""Branch opening hours, resolved at read time.

Same idea as product availability and the branch state machine: the schedule is
the source of truth, and "is the kitchen open?" is computed when somebody asks —
no cron job has to open or close a branch at 09:00.

If a branch has no schedule rows at all, `is_open_at` returns None: the manual
operating state keeps deciding, which is exactly the old behaviour. That keeps
existing branches (and the tests around pause/schedule/emergency) untouched
until the owner actually sets hours.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

WEEKDAY_LABELS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

# Uganda has no DST; these are the offset fallbacks used when the machine has no
# tzdata package (plain Windows does not ship one).
_FIXED_OFFSETS = {
    "africa/kampala": 3,
    "africa/nairobi": 3,
    "africa/dar_es_salaam": 3,
    "utc": 0,
    "etc/utc": 0,
}
DEFAULT_OFFSET_HOURS = 3


def branch_tz(name: str | None) -> timezone:
    if name:
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(name)
        except Exception:  # missing tzdata or unknown key
            return timezone(timedelta(hours=_FIXED_OFFSETS.get(name.lower(), DEFAULT_OFFSET_HOURS)))
    return timezone(timedelta(hours=DEFAULT_OFFSET_HOURS))


def local_now(branch, now: datetime | None = None) -> datetime:
    base = now or datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return base.astimezone(branch_tz(getattr(branch, "timezone", None)))


def by_weekday(rows) -> dict[int, object]:
    return {r.weekday: r for r in rows if 0 <= r.weekday <= 6}


def is_open_at(rows, branch, now: datetime | None = None) -> bool | None:
    """True/False when the branch has a schedule, None when it has none."""
    if not rows:
        return None
    local = local_now(branch, now)
    minute = local.hour * 60 + local.minute
    sched = by_weekday(rows)

    row = sched.get(local.weekday())
    if row and not row.is_closed and row.opens_minute <= minute < row.closes_minute:
        return True
    # a window that opened yesterday and runs past midnight
    prev = sched.get((local.weekday() - 1) % 7)
    if (
        prev
        and not prev.is_closed
        and prev.closes_minute < prev.opens_minute
        and minute < prev.closes_minute
    ):
        return True
    return False


def next_open_at(rows, branch, now: datetime | None = None) -> datetime | None:
    if not rows:
        return None
    local = local_now(branch, now)
    sched = by_weekday(rows)
    for add in range(0, 8):
        day = (local + timedelta(days=add)).date()
        row = sched.get(day.weekday())
        if not row or row.is_closed:
            continue
        candidate = datetime.combine(day, time(0, 0), tzinfo=local.tzinfo) + timedelta(
            minutes=row.opens_minute
        )
        if candidate > local:
            return candidate
    return None


def today_window(rows, branch, now: datetime | None = None) -> dict | None:
    if not rows:
        return None
    local = local_now(branch, now)
    row = by_weekday(rows).get(local.weekday())
    if not row or row.is_closed:
        return None
    return {"opens_minute": row.opens_minute, "closes_minute": row.closes_minute}
