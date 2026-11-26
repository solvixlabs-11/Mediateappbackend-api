"""Timezone utilities for converting stored UTC datetimes to IST (Asia/Kolkata)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def to_ist(dt: datetime | None) -> datetime | None:
    """Convert a naive (assumed UTC) or timezone-aware datetime to IST (+05:30)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC).astimezone(IST)
    return dt.astimezone(IST)


def format_ist(dt: datetime | None, fmt: str = "%I:%M %p", fallback: str = "-") -> str:
    """Format a UTC datetime in IST (+05:30)."""
    ist_dt = to_ist(dt)
    if ist_dt is None:
        return fallback
    return ist_dt.strftime(fmt)


def ist_today() -> date:
    """Return the current calendar date in IST (Asia/Kolkata)."""
    return datetime.now(IST).date()
