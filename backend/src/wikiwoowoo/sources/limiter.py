"""Shared Postgres Wikimedia concurrency and rate limiter (ADR-014, D-40, D-63)."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.metrics import (
    wk_wiki_blocked,
    wk_wiki_limiter_wait_seconds,
    wk_wiki_permits_in_use,
)

logger = get_logger(__name__)

PERMIT_LEASE_SECONDS = 60
WAITING_EVENT_THRESHOLD_SECONDS = 2.0
FAST_POLL_AFTER_SECONDS = 10.0
DEFAULT_MAX_WAIT_SECONDS = 120.0


class LimiterWaitTimeoutError(TimeoutError):
    """Raised when waiting for a Wikimedia permit/token exceeds max_wait_seconds."""


class SearchFallbackTriggered(Exception):
    """Raised when a search waits longer than ``fallback_wait_seconds`` (D-63)."""

    def __init__(self, waited_seconds: float) -> None:
        super().__init__(f"Wikimedia limiter wait exceeded {waited_seconds:.2f}s")
        self.waited_seconds = waited_seconds


@dataclass(frozen=True, slots=True)
class PermitHandle:
    """Acquired Wikimedia concurrency slot."""

    slot: int
    holder: str
    run_id: UUID | None
    waited_seconds: float


async def try_acquire_permit_and_token(
    conn: AsyncConnection[Any],
    *,
    holder: str,
    run_id: UUID | None = None,
    lease_seconds: int = PERMIT_LEASE_SECONDS,
    rate_per_min: int | None = None,
    capacity: int | None = None,
) -> tuple[int | None, float]:
    """Attempt atomically to acquire one ``wiki_permits`` slot and debit one token.

    Returns ``(slot, wait_hint_seconds)``. If ``slot`` is ``None``, no permit or token
    was consumed and ``wait_hint_seconds`` indicates the minimum time before retrying.
    Caller must commit the transaction.
    """
    # Check global blocked_until and optionally sync configured refill rate / capacity
    cur = await conn.execute(
        """
        SELECT tokens, capacity, refill_per_sec, updated_at, blocked_until,
               GREATEST(0, EXTRACT(EPOCH FROM (blocked_until - now()))) AS blocked_rem
        FROM wiki_limiter
        WHERE id = 1
        FOR UPDATE
        """
    )
    row = await cur.fetchone()
    if row is None:
        return None, 0.5

    blocked_rem = float(row["blocked_rem"] or 0.0)
    if blocked_rem > 0.0:
        wk_wiki_blocked.set(1)
        return None, min(blocked_rem, 1.0)
    wk_wiki_blocked.set(0)

    # First check if a permit slot is free (or lease-expired)
    pcur = await conn.execute(
        """
        SELECT slot
        FROM wiki_permits
        WHERE holder IS NULL OR lease_expires_at < now()
        ORDER BY slot
        LIMIT 1
        FOR UPDATE SKIP LOCKED
        """
    )
    prow = await pcur.fetchone()
    if prow is None:
        return None, 0.25

    slot = int(prow["slot"])

    # Debit 1 token with inline refill calculation using Postgres clock
    refill_expr = (
        float(rate_per_min) / 60.0 if rate_per_min is not None else float(row["refill_per_sec"])
    )
    cap_expr = float(capacity) if capacity is not None else float(row["capacity"])

    tcur = await conn.execute(
        """
        WITH calc AS (
            SELECT
                LEAST(%s::numeric, tokens + GREATEST(0, EXTRACT(EPOCH FROM (now() - updated_at)))
                      * %s::numeric) AS avail
            FROM wiki_limiter
            WHERE id = 1
        )
        UPDATE wiki_limiter wl
        SET tokens = calc.avail - 1,
            capacity = %s::numeric,
            refill_per_sec = %s::numeric,
            updated_at = now()
        FROM calc
        WHERE wl.id = 1
          AND calc.avail >= 1
          AND (wl.blocked_until IS NULL OR wl.blocked_until <= now())
        RETURNING wl.tokens
        """,
        (cap_expr, refill_expr, cap_expr, refill_expr),
    )
    trow = await tcur.fetchone()
    if trow is None:
        # No token available yet; do not hold permit.
        wait_hint = 1.0 / refill_expr if refill_expr > 0 else 0.5
        return None, min(wait_hint, 1.0)

    await conn.execute(
        """
        UPDATE wiki_permits
        SET holder = %s,
            run_id = %s,
            acquired_at = now(),
            lease_expires_at = now() + (%s * interval '1 second')
        WHERE slot = %s
        """,
        (holder, run_id, lease_seconds, slot),
    )

    in_use_cur = await conn.execute(
        "SELECT count(*) AS c FROM wiki_permits "
        "WHERE holder IS NOT NULL AND lease_expires_at >= now()"
    )
    in_use_row = await in_use_cur.fetchone()
    wk_wiki_permits_in_use.set(int(in_use_row["c"]) if in_use_row else 0)
    return slot, 0.0


async def release_permit(
    conn: AsyncConnection[Any],
    *,
    slot: int,
    holder: str,
) -> None:
    """Release a Wikimedia permit slot and notify waiters on ``wk_wiki``."""
    await conn.execute(
        """
        UPDATE wiki_permits
        SET holder = NULL,
            run_id = NULL,
            acquired_at = NULL,
            lease_expires_at = NULL
        WHERE slot = %s AND holder = %s
        """,
        (slot, holder),
    )
    await conn.execute("SELECT pg_notify('wk_wiki', %s)", (str(slot),))
    in_use_cur = await conn.execute(
        "SELECT count(*) AS c FROM wiki_permits "
        "WHERE holder IS NOT NULL AND lease_expires_at >= now()"
    )
    in_use_row = await in_use_cur.fetchone()
    wk_wiki_permits_in_use.set(int(in_use_row["c"]) if in_use_row else 0)


async def set_global_backoff(
    conn: AsyncConnection[Any],
    retry_after_seconds: float,
) -> None:
    """Set global Wikimedia ``blocked_until`` after 429 or 503 with Retry-After."""
    seconds = max(0.5, float(retry_after_seconds))
    await conn.execute(
        """
        UPDATE wiki_limiter
        SET blocked_until = GREATEST(
                COALESCE(blocked_until, now()),
                now() + (%s * interval '1 second')
            ),
            updated_at = now()
        WHERE id = 1
        """,
        (seconds,),
    )
    wk_wiki_blocked.set(1)


async def consume_token_only(
    conn: AsyncConnection[Any],
    *,
    rate_per_min: int | None = None,
    capacity: int | None = None,
) -> tuple[bool, float]:
    """Consume one rate-limiter token without acquiring an extra permit (used for retries)."""
    cur = await conn.execute(
        """
        SELECT capacity, refill_per_sec,
               GREATEST(0, EXTRACT(EPOCH FROM (blocked_until - now()))) AS blocked_rem
        FROM wiki_limiter
        WHERE id = 1
        FOR UPDATE
        """
    )
    row = await cur.fetchone()
    if row is None:
        return False, 0.5
    blocked_rem = float(row["blocked_rem"] or 0.0)
    if blocked_rem > 0.0:
        wk_wiki_blocked.set(1)
        return False, min(blocked_rem, 1.0)
    wk_wiki_blocked.set(0)

    refill_expr = (
        float(rate_per_min) / 60.0 if rate_per_min is not None else float(row["refill_per_sec"])
    )
    cap_expr = float(capacity) if capacity is not None else float(row["capacity"])

    tcur = await conn.execute(
        """
        WITH calc AS (
            SELECT
                LEAST(%s::numeric, tokens + GREATEST(0, EXTRACT(EPOCH FROM (now() - updated_at)))
                      * %s::numeric) AS avail
            FROM wiki_limiter
            WHERE id = 1
        )
        UPDATE wiki_limiter wl
        SET tokens = calc.avail - 1,
            capacity = %s::numeric,
            refill_per_sec = %s::numeric,
            updated_at = now()
        FROM calc
        WHERE wl.id = 1
          AND calc.avail >= 1
          AND (wl.blocked_until IS NULL OR wl.blocked_until <= now())
        RETURNING wl.tokens
        """,
        (cap_expr, refill_expr, cap_expr, refill_expr),
    )
    if await tcur.fetchone() is None:
        return False, min(1.0 / refill_expr if refill_expr > 0 else 0.5, 1.0)
    return True, 0.0


class WikiLimiter:
    """Service-wide Postgres-backed Wikimedia permit & rate limiter (ADR-014)."""

    def __init__(
        self,
        pool: AsyncConnectionPool[psycopg.AsyncConnection[Any]],
        *,
        db_url: str | None = None,
        rate_per_min: int = 150,
        capacity: int = 10,
        lease_seconds: int = PERMIT_LEASE_SECONDS,
        max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS,
        waiting_event_threshold: float = WAITING_EVENT_THRESHOLD_SECONDS,
    ) -> None:
        self._pool = pool
        self._db_url = db_url
        self._rate_per_min = rate_per_min
        self._capacity = capacity
        self._lease_seconds = lease_seconds
        self._max_wait_seconds = max_wait_seconds
        self._waiting_event_threshold = waiting_event_threshold

    async def _wait_for_notify_or_sleep(
        self,
        sleep_seconds: float,
        notify_conn: psycopg.AsyncConnection[Any] | None,
    ) -> None:
        if sleep_seconds <= 0:
            return
        if notify_conn is None:
            await asyncio.sleep(sleep_seconds)
            return
        try:
            async with asyncio.timeout(sleep_seconds):
                gen = notify_conn.notifies()
                await anext(gen)
        except (TimeoutError, StopAsyncIteration):
            return
        except psycopg.Error:
            await asyncio.sleep(sleep_seconds)

    async def wait_for_token(
        self,
        *,
        op: str,
        max_wait_seconds: float | None = None,
    ) -> None:
        """Wait until one rate-limiter token can be debited (for retry attempts)."""
        limit = self._max_wait_seconds if max_wait_seconds is None else max_wait_seconds
        start = time.monotonic()
        while True:
            async with self._pool.connection() as conn:
                ok, hint = await consume_token_only(
                    conn,
                    rate_per_min=self._rate_per_min,
                    capacity=self._capacity,
                )
                await conn.commit()
            if ok:
                return
            waited = time.monotonic() - start
            if waited >= limit:
                raise LimiterWaitTimeoutError(
                    f"Timed out waiting for Wikimedia token ({op}) after {waited:.2f}s"
                )
            sleep_for = min(max(0.05, hint), max(0.05, limit - waited))
            await asyncio.sleep(sleep_for)

    async def record_backoff(self, retry_after_seconds: float) -> None:
        """Persist global ``blocked_until`` into ``wiki_limiter``."""
        async with self._pool.connection() as conn:
            await set_global_backoff(conn, retry_after_seconds)
            await conn.commit()

    @asynccontextmanager
    async def acquire(
        self,
        *,
        holder: str,
        op: str,
        run_id: UUID | None = None,
        on_waiting: Callable[[float], Awaitable[None]] | None = None,
        fallback_wait_seconds: float | None = None,
        max_wait_seconds: float | None = None,
        use_listen: bool = True,
    ) -> AsyncIterator[PermitHandle]:
        """Acquire one permit + token, waiting on ``wk_wiki`` + jittered polling.

        If ``fallback_wait_seconds`` is set (for searches, D-63) and waited time exceeds
        it, raises ``SearchFallbackTriggered`` without acquiring a permit.
        If wait exceeds ``waiting_event_threshold`` (2s), calls ``on_waiting`` once.
        """
        start = time.monotonic()
        wait_limit = self._max_wait_seconds if max_wait_seconds is None else max_wait_seconds
        deadline = start + wait_limit
        waiting_emitted = False
        slot: int | None = None
        notify_conn: psycopg.AsyncConnection[Any] | None = None

        try:
            if use_listen and self._db_url:
                try:
                    notify_conn = await psycopg.AsyncConnection.connect(
                        self._db_url, autocommit=True, row_factory=dict_row
                    )
                    await notify_conn.execute("LISTEN wk_wiki")
                except psycopg.Error:
                    if notify_conn is not None:
                        await notify_conn.close()
                        notify_conn = None

            while True:
                async with self._pool.connection() as conn:
                    slot, hint = await try_acquire_permit_and_token(
                        conn,
                        holder=holder,
                        run_id=run_id,
                        lease_seconds=self._lease_seconds,
                        rate_per_min=self._rate_per_min,
                        capacity=self._capacity,
                    )
                    await conn.commit()

                waited = time.monotonic() - start
                if slot is not None:
                    wk_wiki_limiter_wait_seconds.labels(op=op).observe(waited)
                    break

                if fallback_wait_seconds is not None and waited >= fallback_wait_seconds:
                    wk_wiki_limiter_wait_seconds.labels(op=op).observe(waited)
                    raise SearchFallbackTriggered(waited)

                if not waiting_emitted and waited >= self._waiting_event_threshold:
                    waiting_emitted = True
                    if on_waiting is not None:
                        await on_waiting(waited)

                now = time.monotonic()
                if now >= deadline:
                    wk_wiki_limiter_wait_seconds.labels(op=op).observe(waited)
                    raise LimiterWaitTimeoutError(
                        f"Timed out waiting for Wikimedia permit ({op}) after {waited:.2f}s"
                    )

                # Spec: waiters over 10 s retry every 50 ms; otherwise jittered 100-500 ms.
                if waited > FAST_POLL_AFTER_SECONDS:
                    sleep_for = 0.05
                else:
                    base = max(0.1, min(0.5, hint))
                    sleep_for = random.uniform(0.1, max(0.1, base))  # noqa: S311

                if fallback_wait_seconds is not None:
                    remaining_fb = fallback_wait_seconds - waited
                    if remaining_fb > 0:
                        sleep_for = min(sleep_for, remaining_fb)
                if not waiting_emitted:
                    remaining_wait_evt = self._waiting_event_threshold - waited
                    if remaining_wait_evt > 0:
                        sleep_for = min(sleep_for, remaining_wait_evt)
                sleep_for = min(sleep_for, max(0.01, deadline - now))

                await self._wait_for_notify_or_sleep(sleep_for, notify_conn)
        finally:
            if notify_conn is not None:
                await notify_conn.close()

        assert slot is not None
        handle = PermitHandle(slot=slot, holder=holder, run_id=run_id, waited_seconds=waited)
        try:
            yield handle
        finally:
            try:
                async with self._pool.connection() as conn:
                    await release_permit(conn, slot=slot, holder=holder)
                    await conn.commit()
            except Exception:
                logger.warning("wiki_permit_release_failed", slot=slot, holder=holder)
