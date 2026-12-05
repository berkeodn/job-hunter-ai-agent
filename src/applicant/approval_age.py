"""How old a job may be when Apply is pressed. Shared by the Telegram ingest and the runner, so a
press the runner would refuse is refused when it is made, not queued and then expired."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def as_utc(dt: datetime) -> datetime:
    """SQLite gives naive datetimes back; they were stored as UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def job_too_old(created_at: datetime | None, max_age_days: int, now: datetime) -> bool:
    """True when the job was found more than max_age_days ago. 0 turns the limit off."""
    return max_age_days > 0 and created_at is not None and as_utc(created_at) < now - timedelta(days=max_age_days)


def still_waiting(pressed_at: datetime | None, hours: int, now: datetime) -> bool:
    """True for `hours` after Apply or Send was pressed: a job no model could serve (all busy)
    waits for a later run until then."""
    return pressed_at is not None and now - as_utc(pressed_at) < timedelta(hours=hours)
