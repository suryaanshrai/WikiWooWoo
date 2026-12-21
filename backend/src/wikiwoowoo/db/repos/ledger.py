"""Transactional budget_ledger, llm_usage, and daily_spend repository (100% branch cov)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from wikiwoowoo.core.errors import ServiceCapacityError
from wikiwoowoo.core.metrics import wk_spend_capped
from wikiwoowoo.llm.errors import CostReserveReachedError
from wikiwoowoo.llm.pricing import quantize_usd
from wikiwoowoo.llm.usage import TokenUsage

MAX_SEARCHES_PER_RUN = 3
MAX_FETCHES_PER_RUN = 3
MAX_FAILED_FETCHES_PER_RUN = 3
MAX_LOOKUPS_PER_RUN = 3
_HALF = Decimal("0.5")
_ZERO = Decimal("0.000000")
_USD_QUANT = Decimal("0.000001")


def _utc_today(now: datetime | None = None) -> date:
    ts = datetime.now(UTC) if now is None else now.astimezone(UTC)
    return ts.date()


def seconds_until_midnight_utc(now: datetime | None = None) -> int:
    """Return positive seconds remaining until the next 00:00 UTC rollover."""
    ts = datetime.now(UTC) if now is None else now.astimezone(UTC)
    next_midnight = datetime(ts.year, ts.month, ts.day, tzinfo=UTC) + timedelta(days=1)
    return max(1, int((next_midnight - ts).total_seconds()))


def compute_lookup_unit_key(titles: Sequence[str]) -> str:
    """Deterministic unit key ``sha256(sorted titles)`` for ``lookup_titles``."""
    canonical = json.dumps(sorted(titles), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _to_dec(value: Any) -> Decimal:
    return quantize_usd(Decimal(str(value)))


@dataclass(frozen=True, slots=True)
class LedgerReservation:
    allowed: bool
    unit_key: str
    state: str
    is_replay: bool
    result: dict[str, Any] | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class CostReservation:
    run_id: UUID
    call_key: str
    reserved_usd: Decimal
    is_replay: bool
    state: str


@dataclass(frozen=True, slots=True)
class CostSettlement:
    run_id: UUID
    call_key: str
    actual_usd: Decimal
    spend_capped: bool
    already_settled: bool


@dataclass(frozen=True, slots=True)
class CostAbandonment:
    run_id: UUID
    call_key: str
    released_from_run_usd: Decimal
    retained_daily_usd: Decimal
    already_finalized: bool


@dataclass(frozen=True, slots=True)
class DailySpendStatus:
    day: date
    spent_usd: Decimal
    reserved_usd: Decimal
    cap_usd: Decimal
    is_capped: bool
    retry_after_seconds: int


async def _lock_run(conn: AsyncConnection[Any], run_id: UUID) -> dict[str, Any]:
    cur = await conn.execute(
        """
        SELECT id, searches_used, fetches_used, fetch_failures, lookups_used,
               cost_usd, cost_cap_usd
        FROM runs
        WHERE id = %s
        FOR UPDATE
        """,
        (run_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise LookupError(f"Run {run_id} not found")
    return dict(row)


async def _ensure_and_lock_daily_spend(conn: AsyncConnection[Any], day: date) -> dict[str, Any]:
    await conn.execute(
        "INSERT INTO daily_spend (day) VALUES (%s) ON CONFLICT (day) DO NOTHING",
        (day,),
    )
    cur = await conn.execute(
        """
        SELECT day, spent_usd, reserved_usd, capped_at
        FROM daily_spend
        WHERE day = %s
        FOR UPDATE
        """,
        (day,),
    )
    row = await cur.fetchone()
    assert row is not None
    return dict(row)


async def _reservation_day(conn: AsyncConnection[Any], run_id: UUID, call_key: str) -> date:
    """UTC day whose ``daily_spend`` row holds this reservation (it may be yesterday's)."""
    cur = await conn.execute(
        """
        SELECT (created_at AT TIME ZONE 'UTC')::date AS day
        FROM llm_usage
        WHERE run_id = %s AND call_key = %s
        """,
        (run_id, call_key),
    )
    row = await cur.fetchone()
    return row["day"] if row is not None else _utc_today()


async def _daily_cap(conn: AsyncConnection[Any], configured: Decimal, day: date) -> Decimal:
    """The configured cap, or what the operator set for this one day (``spend-cap set``)."""
    cur = await conn.execute(
        """
        SELECT value #>> '{}' AS cap
        FROM service_flags
        WHERE key = 'daily_spend_cap_override_usd'
          AND (updated_at AT TIME ZONE 'UTC')::date = %s
        """,
        (day,),
    )
    row = await cur.fetchone()
    return quantize_usd(Decimal(row["cap"]) if row is not None else configured)


async def _mark_spend_capped(conn: AsyncConnection[Any], day: date) -> None:
    await conn.execute(
        """
        UPDATE daily_spend
        SET capped_at = COALESCE(capped_at, now())
        WHERE day = %s
        """,
        (day,),
    )
    if day != _utc_today():
        return  # a late settle for a past day must not pause today
    await conn.execute(
        """
        INSERT INTO service_flags (key, value, updated_at)
        VALUES ('spend_capped', 'true'::jsonb, now())
        ON CONFLICT (key) DO UPDATE SET value = 'true'::jsonb, updated_at = now()
        """
    )
    wk_spend_capped.set(1)


async def reserve_search(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    unit_key: str,
) -> LedgerReservation:
    """Reserve one search unit (cap 3 per run; failed searches still count)."""
    await _lock_run(conn, run_id)
    cur = await conn.execute(
        """
        SELECT state, result, reason
        FROM budget_ledger
        WHERE run_id = %s AND kind = 'search' AND unit_key = %s
        """,
        (run_id, unit_key),
    )
    existing = await cur.fetchone()
    if existing is not None:
        return LedgerReservation(
            allowed=True,
            unit_key=unit_key,
            state=str(existing["state"]),
            is_replay=True,
            result=existing["result"],
            reason=existing["reason"],
        )

    count_cur = await conn.execute(
        "SELECT count(*) AS cnt FROM budget_ledger WHERE run_id = %s AND kind = 'search'",
        (run_id,),
    )
    count_row = await count_cur.fetchone()
    used = int(count_row["cnt"]) if count_row is not None else 0
    if used >= MAX_SEARCHES_PER_RUN:
        return LedgerReservation(
            allowed=False,
            unit_key=unit_key,
            state="denied",
            is_replay=False,
            reason="search_budget_exhausted",
        )

    await conn.execute(
        """
        INSERT INTO budget_ledger (run_id, kind, unit_key, state)
        VALUES (%s, 'search', %s, 'reserved')
        """,
        (run_id, unit_key),
    )
    await conn.execute(
        "UPDATE runs SET searches_used = %s WHERE id = %s",
        (used + 1, run_id),
    )
    return LedgerReservation(
        allowed=True,
        unit_key=unit_key,
        state="reserved",
        is_replay=False,
    )


async def settle_search(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    unit_key: str,
    succeeded: bool,
    result: dict[str, Any] | None = None,
    reason: str | None = None,
) -> None:
    """Settle a reserved search unit (failed searches keep consuming budget)."""
    new_state = "succeeded" if succeeded else "failed"
    await conn.execute(
        """
        UPDATE budget_ledger
        SET state = %s,
            reason = %s,
            result = %s,
            attempts = attempts + 1,
            settled_at = now()
        WHERE run_id = %s AND kind = 'search' AND unit_key = %s
        """,
        (new_state, reason, Jsonb(result) if result is not None else None, run_id, unit_key),
    )


async def reserve_lookup(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    titles: Sequence[str],
) -> LedgerReservation:
    """Reserve one free ``lookup_titles`` unit (cap 3 per run)."""
    unit_key = compute_lookup_unit_key(titles)
    await _lock_run(conn, run_id)
    cur = await conn.execute(
        """
        SELECT state, result, reason
        FROM budget_ledger
        WHERE run_id = %s AND kind = 'lookup' AND unit_key = %s
        """,
        (run_id, unit_key),
    )
    existing = await cur.fetchone()
    if existing is not None:
        return LedgerReservation(
            allowed=True,
            unit_key=unit_key,
            state=str(existing["state"]),
            is_replay=True,
            result=existing["result"],
            reason=existing["reason"],
        )

    count_cur = await conn.execute(
        "SELECT count(*) AS cnt FROM budget_ledger WHERE run_id = %s AND kind = 'lookup'",
        (run_id,),
    )
    count_row = await count_cur.fetchone()
    used = int(count_row["cnt"]) if count_row is not None else 0
    if used >= MAX_LOOKUPS_PER_RUN:
        return LedgerReservation(
            allowed=False,
            unit_key=unit_key,
            state="denied",
            is_replay=False,
            reason="lookup_budget_exhausted",
        )

    await conn.execute(
        """
        INSERT INTO budget_ledger (run_id, kind, unit_key, state)
        VALUES (%s, 'lookup', %s, 'reserved')
        """,
        (run_id, unit_key),
    )
    await conn.execute(
        "UPDATE runs SET lookups_used = %s WHERE id = %s",
        (used + 1, run_id),
    )
    return LedgerReservation(
        allowed=True,
        unit_key=unit_key,
        state="reserved",
        is_replay=False,
    )


async def settle_lookup(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    unit_key: str,
    succeeded: bool,
    result: dict[str, Any] | None = None,
    reason: str | None = None,
) -> None:
    """Settle a reserved lookup unit."""
    new_state = "succeeded" if succeeded else "failed"
    await conn.execute(
        """
        UPDATE budget_ledger
        SET state = %s,
            reason = %s,
            result = %s,
            attempts = attempts + 1,
            settled_at = now()
        WHERE run_id = %s AND kind = 'lookup' AND unit_key = %s
        """,
        (new_state, reason, Jsonb(result) if result is not None else None, run_id, unit_key),
    )


async def reserve_fetch(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    page_id: int,
) -> LedgerReservation:
    """Reserve one article fetch unit (D-34: live < 3 AND fail_room < 3).

    Returns existing row on replay (definitive failures are never retried).
    """
    unit_key = str(page_id)
    await _lock_run(conn, run_id)
    cur = await conn.execute(
        """
        SELECT state, result, reason
        FROM budget_ledger
        WHERE run_id = %s AND kind = 'fetch' AND unit_key = %s
        """,
        (run_id, unit_key),
    )
    existing = await cur.fetchone()
    if existing is not None:
        return LedgerReservation(
            allowed=existing["state"] != "failed",
            unit_key=unit_key,
            state=str(existing["state"]),
            is_replay=True,
            result=existing["result"],
            reason=existing["reason"],
        )

    counts_cur = await conn.execute(
        """
        SELECT count(*) FILTER (WHERE state IN ('reserved', 'succeeded')) AS live,
               count(*) FILTER (WHERE state IN ('reserved', 'failed'))    AS fail_room
        FROM budget_ledger
        WHERE run_id = %s AND kind = 'fetch'
        """,
        (run_id,),
    )
    counts = await counts_cur.fetchone()
    assert counts is not None
    live = int(counts["live"])
    fail_room = int(counts["fail_room"])
    if live >= MAX_FETCHES_PER_RUN or fail_room >= MAX_FAILED_FETCHES_PER_RUN:
        reason = (
            "fetch_budget_exhausted"
            if live >= MAX_FETCHES_PER_RUN
            else "fetch_failure_cap_reached"
        )
        return LedgerReservation(
            allowed=False,
            unit_key=unit_key,
            state="denied",
            is_replay=False,
            reason=reason,
        )

    await conn.execute(
        """
        INSERT INTO budget_ledger (run_id, kind, unit_key, state)
        VALUES (%s, 'fetch', %s, 'reserved')
        """,
        (run_id, unit_key),
    )
    await conn.execute(
        "UPDATE runs SET fetches_used = %s WHERE id = %s",
        (live + 1, run_id),
    )
    return LedgerReservation(
        allowed=True,
        unit_key=unit_key,
        state="reserved",
        is_replay=False,
    )


async def settle_fetch(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    page_id: int,
    succeeded: bool,
    result: dict[str, Any] | None = None,
    reason: str | None = None,
) -> None:
    """Settle a fetch reservation; failures free ``fetches_used`` and bump ``fetch_failures``."""
    unit_key = str(page_id)
    await _lock_run(conn, run_id)
    cur = await conn.execute(
        """
        SELECT state
        FROM budget_ledger
        WHERE run_id = %s AND kind = 'fetch' AND unit_key = %s
        FOR UPDATE
        """,
        (run_id, unit_key),
    )
    existing = await cur.fetchone()
    if existing is None or existing["state"] != "reserved":
        return

    new_state = "succeeded" if succeeded else "failed"
    await conn.execute(
        """
        UPDATE budget_ledger
        SET state = %s,
            reason = %s,
            result = %s,
            attempts = attempts + 1,
            settled_at = now()
        WHERE run_id = %s AND kind = 'fetch' AND unit_key = %s
        """,
        (new_state, reason, Jsonb(result) if result is not None else None, run_id, unit_key),
    )
    if not succeeded:
        await conn.execute(
            """
            UPDATE runs
            SET fetches_used = GREATEST(0, fetches_used - 1),
                fetch_failures = LEAST(%s, fetch_failures + 1)
            WHERE id = %s
            """,
            (MAX_FAILED_FETCHES_PER_RUN, run_id),
        )


async def reserve_llm_cost(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    call_key: str,
    stage: str,
    provider: str,
    model: str,
    reserved_usd: Decimal,
    fallback_from: str | None = None,
    effective_cap_usd: Decimal | None = None,
    day: date | None = None,
) -> CostReservation:
    """Reserve worst-case USD in ``llm_usage``, ``runs.cost_usd``, and ``daily_spend``.

    A finished row means a resumed run repeats the call. The provider bills it again, so the
    row is opened again and its cost adds up.
    """
    now = datetime.now(UTC)
    target_day = now.date() if day is None else day
    amount = quantize_usd(reserved_usd)
    run_row = await _lock_run(conn, run_id)
    await _ensure_and_lock_daily_spend(conn, target_day)

    cur = await conn.execute(
        """
        SELECT state, reserved_usd
        FROM llm_usage
        WHERE run_id = %s AND call_key = %s
        """,
        (run_id, call_key),
    )
    existing = await cur.fetchone()
    if existing is not None and existing["state"] == "reserved":
        return CostReservation(
            run_id=run_id,
            call_key=call_key,
            reserved_usd=_to_dec(existing["reserved_usd"]),
            is_replay=True,
            state=str(existing["state"]),
        )

    run_cost = _to_dec(run_row["cost_usd"])
    run_cap = _to_dec(run_row["cost_cap_usd"])
    cap = quantize_usd(effective_cap_usd) if effective_cap_usd is not None else run_cap
    if run_cost + amount > cap:
        raise CostReserveReachedError(
            f"Run cost reserve reached (${run_cost} + ${amount} > ${cap})",
            details={
                "run_id": str(run_id),
                "stage": stage,
                "cost_usd": str(run_cost),
                "reserved_usd": str(amount),
                "effective_cap_usd": str(cap),
            },
        )

    await conn.execute(
        """
        INSERT INTO llm_usage (
            run_id, call_key, stage, provider, model, fallback_from, state, reserved_usd,
            created_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, 'reserved', %s, %s)
        ON CONFLICT (run_id, call_key) DO UPDATE
            SET state = 'reserved',
                reserved_usd = EXCLUDED.reserved_usd,
                created_at = EXCLUDED.created_at
        """,
        (run_id, call_key, stage, provider, model, fallback_from, amount, now),
    )
    await conn.execute(
        "UPDATE runs SET cost_usd = cost_usd + %s WHERE id = %s",
        (amount, run_id),
    )
    await conn.execute(
        "UPDATE daily_spend SET reserved_usd = reserved_usd + %s WHERE day = %s",
        (amount, target_day),
    )
    return CostReservation(
        run_id=run_id,
        call_key=call_key,
        reserved_usd=amount,
        is_replay=existing is not None,
        state="reserved",
    )


async def settle_llm_cost(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    call_key: str,
    actual_usd: Decimal,
    tokens: TokenUsage,
    pricing_version: str,
    latency_ms: int,
    trace_id: str | None = None,
    global_daily_cap_usd: Decimal | None = None,
    day: date | None = None,
) -> CostSettlement:
    """Settle a reserved ``llm_usage`` call and trip global spend cap if reached."""
    actual = quantize_usd(actual_usd)
    await _lock_run(conn, run_id)
    target_day = await _reservation_day(conn, run_id, call_key) if day is None else day
    spend_row = await _ensure_and_lock_daily_spend(conn, target_day)

    cur = await conn.execute(
        """
        SELECT state, reserved_usd, cost_usd
        FROM llm_usage
        WHERE run_id = %s AND call_key = %s
        FOR UPDATE
        """,
        (run_id, call_key),
    )
    usage_row = await cur.fetchone()
    if usage_row is None:
        raise LookupError(f"llm_usage row ({run_id}, {call_key}) not found")
    if usage_row["state"] != "reserved":
        return CostSettlement(
            run_id=run_id,
            call_key=call_key,
            actual_usd=_to_dec(usage_row["cost_usd"] or 0),
            spend_capped=spend_row["capped_at"] is not None,
            already_settled=True,
        )

    reserved = _to_dec(usage_row["reserved_usd"])
    delta_run = actual - reserved
    await conn.execute(
        """
        UPDATE llm_usage
        SET state = 'settled',
            cost_usd = COALESCE(cost_usd, 0) + %s,
            input_tokens = COALESCE(input_tokens, 0) + %s,
            cache_read_tokens = COALESCE(cache_read_tokens, 0) + %s,
            cache_write_tokens = COALESCE(cache_write_tokens, 0) + %s,
            output_tokens = COALESCE(output_tokens, 0) + %s,
            reasoning_tokens = COALESCE(reasoning_tokens, 0) + %s,
            pricing_version = %s,
            latency_ms = %s,
            trace_id = %s
        WHERE run_id = %s AND call_key = %s
        """,
        (
            actual,
            tokens.input_tokens,
            tokens.cache_read_tokens,
            tokens.cache_write_tokens,
            tokens.output_tokens,
            tokens.reasoning_tokens,
            pricing_version,
            max(0, latency_ms),
            trace_id,
            run_id,
            call_key,
        ),
    )
    await conn.execute(
        "UPDATE runs SET cost_usd = GREATEST(0, cost_usd + %s) WHERE id = %s",
        (delta_run, run_id),
    )
    upd_cur = await conn.execute(
        """
        UPDATE daily_spend
        SET reserved_usd = GREATEST(0, reserved_usd - %s),
            spent_usd = spent_usd + %s
        WHERE day = %s
        RETURNING spent_usd, reserved_usd
        """,
        (reserved, actual, target_day),
    )
    updated_spend = await upd_cur.fetchone()
    assert updated_spend is not None
    total_daily = _to_dec(updated_spend["spent_usd"]) + _to_dec(updated_spend["reserved_usd"])

    capped = False
    if global_daily_cap_usd is not None and total_daily >= await _daily_cap(
        conn, global_daily_cap_usd, target_day
    ):
        await _mark_spend_capped(conn, target_day)
        capped = True

    return CostSettlement(
        run_id=run_id,
        call_key=call_key,
        actual_usd=actual,
        spend_capped=capped,
        already_settled=False,
    )


async def abandon_llm_cost(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    call_key: str,
    global_daily_cap_usd: Decimal | None = None,
    day: date | None = None,
) -> CostAbandonment:
    """Abandon a reservation: release 100% of ``runs.cost_usd``, retain 50% in ``daily_spend``."""
    await _lock_run(conn, run_id)
    target_day = await _reservation_day(conn, run_id, call_key) if day is None else day
    await _ensure_and_lock_daily_spend(conn, target_day)

    cur = await conn.execute(
        """
        SELECT state, reserved_usd
        FROM llm_usage
        WHERE run_id = %s AND call_key = %s
        FOR UPDATE
        """,
        (run_id, call_key),
    )
    usage_row = await cur.fetchone()
    if usage_row is None:
        raise LookupError(f"llm_usage row ({run_id}, {call_key}) not found")
    if usage_row["state"] != "reserved":
        return CostAbandonment(
            run_id=run_id,
            call_key=call_key,
            released_from_run_usd=_ZERO,
            retained_daily_usd=_ZERO,
            already_finalized=True,
        )

    reserved = _to_dec(usage_row["reserved_usd"])
    retained = (reserved * _HALF).quantize(_USD_QUANT, rounding=ROUND_HALF_UP)
    released_daily = reserved - retained

    await conn.execute(
        """
        UPDATE llm_usage
        SET state = 'abandoned'
        WHERE run_id = %s AND call_key = %s
        """,
        (run_id, call_key),
    )
    await conn.execute(
        "UPDATE runs SET cost_usd = GREATEST(0, cost_usd - %s) WHERE id = %s",
        (reserved, run_id),
    )
    upd_cur = await conn.execute(
        """
        UPDATE daily_spend
        SET reserved_usd = GREATEST(0, reserved_usd - %s)
        WHERE day = %s
        RETURNING spent_usd, reserved_usd
        """,
        (released_daily, target_day),
    )
    updated_spend = await upd_cur.fetchone()
    assert updated_spend is not None
    total_daily = _to_dec(updated_spend["spent_usd"]) + _to_dec(updated_spend["reserved_usd"])
    if global_daily_cap_usd is not None and total_daily >= await _daily_cap(
        conn, global_daily_cap_usd, target_day
    ):
        await _mark_spend_capped(conn, target_day)

    return CostAbandonment(
        run_id=run_id,
        call_key=call_key,
        released_from_run_usd=reserved,
        retained_daily_usd=retained,
        already_finalized=False,
    )


async def check_daily_spend_cap(
    conn: AsyncConnection[Any],
    *,
    global_daily_cap_usd: Decimal,
    day: date | None = None,
    now: datetime | None = None,
) -> DailySpendStatus:
    """Read current UTC ``daily_spend`` status against ``global_daily_cap_usd``."""
    target_day = _utc_today(now) if day is None else day
    cap = await _daily_cap(conn, global_daily_cap_usd, target_day)
    cur = await conn.execute(
        "SELECT spent_usd, reserved_usd FROM daily_spend WHERE day = %s",
        (target_day,),
    )
    row = await cur.fetchone()
    spent = _to_dec(row["spent_usd"]) if row is not None else _ZERO
    reserved = _to_dec(row["reserved_usd"]) if row is not None else _ZERO
    is_capped = (spent + reserved) >= cap
    return DailySpendStatus(
        day=target_day,
        spent_usd=spent,
        reserved_usd=reserved,
        cap_usd=cap,
        is_capped=is_capped,
        retry_after_seconds=seconds_until_midnight_utc(now),
    )


async def raise_if_daily_spend_capped(
    conn: AsyncConnection[Any],
    *,
    global_daily_cap_usd: Decimal,
    day: date | None = None,
    now: datetime | None = None,
) -> DailySpendStatus:
    """Raise HTTP 503 ``service_capacity_reached`` if the daily spend cap is tripped (D-67)."""
    status = await check_daily_spend_cap(
        conn, global_daily_cap_usd=global_daily_cap_usd, day=day, now=now
    )
    if status.is_capped:
        raise ServiceCapacityError(
            "Paused until 00:00 UTC",
            code="service_capacity_reached",
            retry_after_seconds=status.retry_after_seconds,
            details={
                "day": status.day.isoformat(),
                "spent_usd": str(status.spent_usd),
                "reserved_usd": str(status.reserved_usd),
                "cap_usd": str(status.cap_usd),
            },
        )
    return status


async def sweep_orphaned_reservations(
    conn: AsyncConnection[Any],
    *,
    older_than_seconds: int = 60,
    global_daily_cap_usd: Decimal | None = None,
) -> int:
    """Abandon stale ``llm_usage`` reservations older than ``older_than_seconds``.

    Calls of a run's current attempt are left alone: a slow model call is not an orphan. All
    run rows are locked first, because workers also lock the run before ``daily_spend``.
    """
    cur = await conn.execute(
        """
        SELECT u.run_id, u.call_key
        FROM llm_usage u
        JOIN runs r ON r.id = u.run_id
        WHERE u.state = 'reserved'
          AND u.created_at < now() - make_interval(secs => %s)
          AND (r.status <> 'running' OR u.created_at < r.segment_started_at)
        ORDER BY u.created_at ASC
        FOR UPDATE OF r SKIP LOCKED
        """,
        (older_than_seconds,),
    )
    rows = await cur.fetchall()
    abandoned_count = 0
    for row in rows:
        res = await abandon_llm_cost(
            conn,
            run_id=row["run_id"],
            call_key=str(row["call_key"]),
            global_daily_cap_usd=global_daily_cap_usd,
        )
        if not res.already_finalized:
            abandoned_count += 1
    return abandoned_count
