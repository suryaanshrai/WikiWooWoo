"""Fixed-window Postgres rate limits and in-process token buckets (SEC-5, MU-2)."""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from wikiwoowoo.core.errors import RateLimitedError


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    """Outcome of a rate-limit check, convertible to X-RateLimit-* headers."""

    allowed: bool
    limit: int
    remaining: int
    reset_epoch: int
    retry_after_seconds: int

    def headers(self) -> dict[str, str]:
        data = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(max(0, self.remaining)),
            "X-RateLimit-Reset": str(self.reset_epoch),
        }
        if not self.allowed:
            data["Retry-After"] = str(max(1, self.retry_after_seconds))
        return data

    def raise_if_limited(self, message: str = "Too many requests. Please slow down.") -> None:
        if not self.allowed:
            raise RateLimitedError(
                message,
                code="rate_limited",
                retry_after_seconds=max(1, self.retry_after_seconds),
                details={"limit": self.limit, "reset_at": self.reset_epoch},
            )


async def check_fixed_window(
    conn: AsyncConnection[Any],
    *,
    subject: str,
    bucket: str,
    limit: int,
    window_seconds: int,
    now: datetime | None = None,
) -> RateLimitResult:
    """Atomically increment a fixed-window counter in ``rate_counters``."""
    ts = now if now is not None else datetime.now(UTC)
    epoch = int(ts.timestamp())
    window_start_epoch = (epoch // window_seconds) * window_seconds
    reset_epoch = window_start_epoch + window_seconds
    window_start = datetime.fromtimestamp(window_start_epoch, tz=UTC)

    cur = await conn.execute(
        """
        INSERT INTO rate_counters (subject, bucket, window_start, count)
        VALUES (%s, %s, %s, 1)
        ON CONFLICT (subject, bucket, window_start)
        DO UPDATE SET count = rate_counters.count + 1
        RETURNING count
        """,
        (subject, bucket, window_start),
    )
    row = await cur.fetchone()
    count = int(row["count"]) if row else 1
    remaining = max(0, limit - count)
    retry_after = max(1, reset_epoch - epoch)
    return RateLimitResult(
        allowed=count <= limit,
        limit=limit,
        remaining=remaining,
        reset_epoch=reset_epoch,
        retry_after_seconds=retry_after,
    )


class TokenBucketLimiter:
    """Thread-safe in-process token bucket for high-rate read endpoints (per replica)."""

    def __init__(self, *, capacity: int = 120, window_seconds: int = 60) -> None:
        self._capacity = float(capacity)
        self._window_seconds = float(window_seconds)
        self._refill_per_sec = self._capacity / self._window_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def check(self, key: str, *, cost: float = 1.0, now: float | None = None) -> RateLimitResult:
        current = time.time() if now is None else now
        with self._lock:
            tokens, last_ts = self._buckets.get(key, (self._capacity, current))
            elapsed = max(0.0, current - last_ts)
            tokens = min(self._capacity, tokens + elapsed * self._refill_per_sec)
            if tokens >= cost:
                tokens -= cost
                allowed = True
                retry_after = 0
            else:
                allowed = False
                deficit = cost - tokens
                retry_after = max(1, math.ceil(deficit / self._refill_per_sec))
            self._buckets[key] = (tokens, current)
            remaining = int(tokens)
            reset_epoch = int(current + (self._capacity - tokens) / self._refill_per_sec)
        return RateLimitResult(
            allowed=allowed,
            limit=int(self._capacity),
            remaining=remaining,
            reset_epoch=reset_epoch,
            retry_after_seconds=retry_after,
        )
