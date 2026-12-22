"""Cost of model calls: reserve the worst case first, then settle the real price.

Three places are kept in step: ``llm_usage`` (one row per call), ``runs.cost_usd`` (the cap of
one run) and ``daily_spend`` (the cap of the whole service). Every function locks the run row
first and the day row second.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

from wikiwoowoo.core.clock import seconds_until_midnight_utc
from wikiwoowoo.core.errors import ServiceCapacityError
from wikiwoowoo.core.metrics import wk_spend_capped
from wikiwoowoo.db.repos.service_flags import set_service_flag
from wikiwoowoo.llm.errors import CostReserveReachedError
from wikiwoowoo.llm.pricing import quantize_usd
from wikiwoowoo.llm.usage import TokenUsage

_ZERO = Decimal("0.000000")


@dataclass(frozen=True, slots=True)
class CostReservation:
    """``state`` is the state the call had before if ``is_replay``, else ``reserved``."""

    is_replay: bool
    state: str


@dataclass(frozen=True, slots=True)
class CostSettlement:
    spend_capped: bool
    already_settled: bool


@dataclass(frozen=True, slots=True)
class CostAbandonment:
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
    """Reserve the worst-case price of one call, or raise when the run cannot afford it.

    A finished row means a resumed run repeats the call. The provider bills it again, so the
    row is opened again and its cost adds up.
    """
    now = datetime.now(UTC)
    target_day = now.date() if day is None else day
    amount = quantize_usd(reserved_usd)
    run = await _lock_run(conn, run_id)
    await _lock_day(conn, target_day)

    call = await _find_call(conn, run_id, call_key)
    if call is not None and call["state"] == "reserved":
        return CostReservation(is_replay=True, state="reserved")

    cap = run["cost_cap_usd"] if effective_cap_usd is None else quantize_usd(effective_cap_usd)
    if run["cost_usd"] + amount > cap:
        raise CostReserveReachedError(
            f"Run cost reserve reached (${run['cost_usd']} + ${amount} > ${cap})",
            details={
                "run_id": str(run_id),
                "stage": stage,
                "cost_usd": str(run["cost_usd"]),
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
    return CostReservation(is_replay=call is not None, state="reserved")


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
    """Replace the reservation with the real price and pause the service at the daily cap."""
    actual = quantize_usd(actual_usd)
    await _lock_run(conn, run_id)
    call = await _get_call(conn, run_id, call_key)
    target_day = call["day"] if day is None else day
    spend = await _lock_day(conn, target_day)
    if call["state"] != "reserved":
        return CostSettlement(spend_capped=spend["capped_at"] is not None, already_settled=True)

    reserved = call["reserved_usd"]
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
    await _add_run_cost(conn, run_id, actual - reserved)
    capped = await _move_daily_spend(
        conn, target_day, release=reserved, spend=actual, daily_cap_usd=global_daily_cap_usd
    )
    return CostSettlement(spend_capped=capped, already_settled=False)


async def abandon_llm_cost(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    call_key: str,
    global_daily_cap_usd: Decimal | None = None,
    day: date | None = None,
) -> CostAbandonment:
    """Give the reservation back to the run, but keep half of it in the daily total.

    A failed call may still be billed, and no usage report says so.
    """
    await _lock_run(conn, run_id)
    call = await _get_call(conn, run_id, call_key)
    target_day = call["day"] if day is None else day
    await _lock_day(conn, target_day)
    if call["state"] != "reserved":
        return CostAbandonment(
            released_from_run_usd=_ZERO, retained_daily_usd=_ZERO, already_finalized=True
        )

    reserved = call["reserved_usd"]
    retained = quantize_usd(reserved / 2)
    await conn.execute(
        "UPDATE llm_usage SET state = 'abandoned' WHERE run_id = %s AND call_key = %s",
        (run_id, call_key),
    )
    await _add_run_cost(conn, run_id, -reserved)
    await _move_daily_spend(
        conn,
        target_day,
        release=reserved - retained,
        spend=_ZERO,
        daily_cap_usd=global_daily_cap_usd,
    )
    return CostAbandonment(
        released_from_run_usd=reserved, retained_daily_usd=retained, already_finalized=False
    )


async def sweep_orphaned_reservations(
    conn: AsyncConnection[Any],
    *,
    older_than_seconds: int = 60,
    global_daily_cap_usd: Decimal | None = None,
) -> int:
    """Abandon reservations whose worker died; return how many.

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
    abandoned_count = 0
    for row in await cur.fetchall():
        abandonment = await abandon_llm_cost(
            conn,
            run_id=row["run_id"],
            call_key=row["call_key"],
            global_daily_cap_usd=global_daily_cap_usd,
        )
        if not abandonment.already_finalized:
            abandoned_count += 1
    return abandoned_count


async def check_daily_spend_cap(
    conn: AsyncConnection[Any],
    *,
    global_daily_cap_usd: Decimal,
    day: date | None = None,
    now: datetime | None = None,
) -> DailySpendStatus:
    """Compare what the service spent and reserved on ``day`` (default: today) with the cap."""
    now = now or datetime.now(UTC)
    target_day = now.date() if day is None else day
    cap = await _daily_cap(conn, global_daily_cap_usd, target_day)
    cur = await conn.execute(
        "SELECT spent_usd, reserved_usd FROM daily_spend WHERE day = %s",
        (target_day,),
    )
    row = await cur.fetchone()
    spent = row["spent_usd"] if row is not None else _ZERO
    reserved = row["reserved_usd"] if row is not None else _ZERO
    return DailySpendStatus(
        day=target_day,
        spent_usd=spent,
        reserved_usd=reserved,
        cap_usd=cap,
        is_capped=spent + reserved >= cap,
        retry_after_seconds=seconds_until_midnight_utc(now),
    )


async def raise_if_daily_spend_capped(
    conn: AsyncConnection[Any],
    *,
    global_daily_cap_usd: Decimal,
    day: date | None = None,
    now: datetime | None = None,
) -> DailySpendStatus:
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


async def reserve_daily_spend(
    conn: AsyncConnection[Any], amount_usd: Decimal, *, global_daily_cap_usd: Decimal
) -> None:
    """Reserve money for a call that belongs to no run, or raise when the daily cap is reached."""
    day = _utc_today()
    await _lock_day(conn, day)
    await raise_if_daily_spend_capped(conn, global_daily_cap_usd=global_daily_cap_usd, day=day)
    await conn.execute(
        "UPDATE daily_spend SET reserved_usd = reserved_usd + %s WHERE day = %s", (amount_usd, day)
    )


async def settle_daily_spend(
    conn: AsyncConnection[Any],
    reserved_at: datetime,
    *,
    reserved_usd: Decimal,
    actual_usd: Decimal,
    global_daily_cap_usd: Decimal,
) -> None:
    """Replace a reservation of ``reserve_daily_spend`` with the real price."""
    day = reserved_at.astimezone(UTC).date()
    await _lock_day(conn, day)
    await _move_daily_spend(
        conn, day, release=reserved_usd, spend=actual_usd, daily_cap_usd=global_daily_cap_usd
    )


def _utc_today() -> date:
    return datetime.now(UTC).date()


async def _lock_run(conn: AsyncConnection[Any], run_id: UUID) -> dict[str, Any]:
    cur = await conn.execute(
        "SELECT cost_usd, cost_cap_usd FROM runs WHERE id = %s FOR UPDATE", (run_id,)
    )
    row: dict[str, Any] | None = await cur.fetchone()
    if row is None:
        raise LookupError(f"Run {run_id} not found")
    return row


async def _lock_day(conn: AsyncConnection[Any], day: date) -> dict[str, Any]:
    await conn.execute(
        "INSERT INTO daily_spend (day) VALUES (%s) ON CONFLICT (day) DO NOTHING",
        (day,),
    )
    cur = await conn.execute("SELECT capped_at FROM daily_spend WHERE day = %s FOR UPDATE", (day,))
    row: dict[str, Any] | None = await cur.fetchone()
    assert row is not None
    return row


async def _find_call(
    conn: AsyncConnection[Any], run_id: UUID, call_key: str
) -> dict[str, Any] | None:
    """The call's row; ``day`` is the UTC day that holds its reservation, maybe yesterday."""
    cur = await conn.execute(
        """
        SELECT state, reserved_usd, (created_at AT TIME ZONE 'UTC')::date AS day
        FROM llm_usage
        WHERE run_id = %s AND call_key = %s
        """,
        (run_id, call_key),
    )
    row: dict[str, Any] | None = await cur.fetchone()
    return row


async def _get_call(conn: AsyncConnection[Any], run_id: UUID, call_key: str) -> dict[str, Any]:
    call = await _find_call(conn, run_id, call_key)
    if call is None:
        raise LookupError(f"llm_usage row ({run_id}, {call_key}) not found")
    return call


async def _add_run_cost(conn: AsyncConnection[Any], run_id: UUID, amount: Decimal) -> None:
    await conn.execute(
        "UPDATE runs SET cost_usd = GREATEST(0, cost_usd + %s) WHERE id = %s",
        (amount, run_id),
    )


async def _move_daily_spend(
    conn: AsyncConnection[Any],
    day: date,
    *,
    release: Decimal,
    spend: Decimal,
    daily_cap_usd: Decimal | None,
) -> bool:
    """Release a reservation and book the real cost; true when the daily cap is reached."""
    cur = await conn.execute(
        """
        UPDATE daily_spend
        SET reserved_usd = GREATEST(0, reserved_usd - %s),
            spent_usd = spent_usd + %s
        WHERE day = %s
        RETURNING spent_usd + reserved_usd AS total_usd
        """,
        (release, spend, day),
    )
    row = await cur.fetchone()
    assert row is not None
    if daily_cap_usd is None or row["total_usd"] < await _daily_cap(conn, daily_cap_usd, day):
        return False
    await _mark_spend_capped(conn, day)
    return True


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
        "UPDATE daily_spend SET capped_at = COALESCE(capped_at, now()) WHERE day = %s", (day,)
    )
    if day != _utc_today():
        return  # a late settle for a past day must not pause today
    await set_service_flag(conn, "spend_capped", True)
    wk_spend_capped.set(1)
