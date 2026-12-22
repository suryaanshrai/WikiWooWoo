"""The daily limits reset at midnight UTC."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


def next_midnight_utc(now: datetime | None = None) -> datetime:
    current = datetime.now(UTC) if now is None else now.astimezone(UTC)
    return (current + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def seconds_until_midnight_utc(now: datetime | None = None) -> int:
    current = datetime.now(UTC) if now is None else now.astimezone(UTC)
    return max(1, int((next_midnight_utc(current) - current).total_seconds()))
