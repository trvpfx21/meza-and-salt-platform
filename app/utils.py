"""Small shared helpers.

Timezone note: SQLite (and some drivers) return naive datetimes even though the
values are UTC. Serialising those without an offset makes browsers interpret
them as *local* time — a 3-hour error in Kampala that showed up as "food ready
now" on an order accepted seconds ago. Always go through iso_utc().
"""
from datetime import UTC, datetime


def as_utc(dt: datetime | None) -> datetime | None:
    """Attach UTC to a naive datetime (values are stored as UTC by convention)."""
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def iso_utc(dt: datetime | None) -> str | None:
    """ISO-8601 with an explicit +00:00 offset."""
    aware = as_utc(dt)
    return aware.isoformat() if aware else None
