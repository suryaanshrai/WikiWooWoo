"""Per-run budget of Wikipedia searches, article fetches and title lookups.

Every unit is one ``budget_ledger`` row. A run that restarts after a crash finds the rows it
already has, so it never pays for, or repeats, the same unit twice.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

MAX_SEARCHES_PER_RUN = 3
MAX_FETCHES_PER_RUN = 3
MAX_FAILED_FETCHES_PER_RUN = 3
MAX_LOOKUPS_PER_RUN = 3

UnitKind = Literal["search", "fetch", "lookup"]

_SET_USED_SQL: dict[UnitKind, str] = {
    "search": "UPDATE runs SET searches_used = %s WHERE id = %s",
    "fetch": "UPDATE runs SET fetches_used = %s WHERE id = %s",
    "lookup": "UPDATE runs SET lookups_used = %s WHERE id = %s",
}


@dataclass(frozen=True, slots=True)
class UnitReservation:
    """``is_replay`` is true when the unit was reserved before; ``result`` is then its outcome."""

    allowed: bool
    unit_key: str
    state: str
    is_replay: bool
    result: dict[str, Any] | None = None
    reason: str | None = None


def compute_lookup_unit_key(titles: Sequence[str]) -> str:
    """The same titles in any order give the same key."""
    canonical = json.dumps(sorted(titles), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def reserve_search(
    conn: AsyncConnection[Any], *, run_id: UUID, unit_key: str
) -> UnitReservation:
    """Reserve one search. A failed search still counts."""
    await _lock_run(conn, run_id)
    existing = await _find_unit(conn, run_id, "search", unit_key)
    if existing is not None:
        return existing
    used = await _count_units(conn, run_id, "search")
    if used >= MAX_SEARCHES_PER_RUN:
        return _denied(unit_key, "search_budget_exhausted")
    return await _insert_unit(conn, run_id, "search", unit_key, used=used + 1)


async def reserve_lookup(
    conn: AsyncConnection[Any], *, run_id: UUID, titles: Sequence[str]
) -> UnitReservation:
    """Reserve one title lookup. A failed lookup still counts."""
    unit_key = compute_lookup_unit_key(titles)
    await _lock_run(conn, run_id)
    existing = await _find_unit(conn, run_id, "lookup", unit_key)
    if existing is not None:
        return existing
    used = await _count_units(conn, run_id, "lookup")
    if used >= MAX_LOOKUPS_PER_RUN:
        return _denied(unit_key, "lookup_budget_exhausted")
    return await _insert_unit(conn, run_id, "lookup", unit_key, used=used + 1)


async def reserve_fetch(
    conn: AsyncConnection[Any], *, run_id: UUID, page_id: int
) -> UnitReservation:
    """Reserve one article fetch. A failed fetch gives its place back, up to 3 failures.

    A reserved fetch may still fail, so it takes up room in both limits. An article that
    failed is never fetched again in the same run.
    """
    unit_key = str(page_id)
    await _lock_run(conn, run_id)
    existing = await _find_unit(conn, run_id, "fetch", unit_key)
    if existing is not None:
        return existing

    cur = await conn.execute(
        """
        SELECT count(*) FILTER (WHERE state IN ('reserved', 'succeeded')) AS used,
               count(*) FILTER (WHERE state IN ('reserved', 'failed'))    AS may_fail
        FROM budget_ledger
        WHERE run_id = %s AND kind = 'fetch'
        """,
        (run_id,),
    )
    counts = await cur.fetchone()
    assert counts is not None
    if counts["used"] >= MAX_FETCHES_PER_RUN:
        return _denied(unit_key, "fetch_budget_exhausted")
    if counts["may_fail"] >= MAX_FAILED_FETCHES_PER_RUN:
        return _denied(unit_key, "fetch_failure_cap_reached")
    return await _insert_unit(conn, run_id, "fetch", unit_key, used=counts["used"] + 1)


async def settle_search(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    unit_key: str,
    succeeded: bool,
    result: dict[str, Any] | None = None,
    reason: str | None = None,
) -> None:
    await _settle_unit(conn, run_id, "search", unit_key, succeeded, result, reason)


async def settle_lookup(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    unit_key: str,
    succeeded: bool,
    result: dict[str, Any] | None = None,
    reason: str | None = None,
) -> None:
    await _settle_unit(conn, run_id, "lookup", unit_key, succeeded, result, reason)


async def settle_fetch(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    page_id: int,
    succeeded: bool,
    result: dict[str, Any] | None = None,
    reason: str | None = None,
) -> None:
    """Settle a reserved fetch once; a failure gives its place back and counts as a failure."""
    unit_key = str(page_id)
    await _lock_run(conn, run_id)
    existing = await _find_unit(conn, run_id, "fetch", unit_key)
    if existing is None or existing.state != "reserved":
        return
    await _settle_unit(conn, run_id, "fetch", unit_key, succeeded, result, reason)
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


async def _lock_run(conn: AsyncConnection[Any], run_id: UUID) -> None:
    """Make parallel reservations of one run wait for each other."""
    cur = await conn.execute("SELECT id FROM runs WHERE id = %s FOR UPDATE", (run_id,))
    if await cur.fetchone() is None:
        raise LookupError(f"Run {run_id} not found")


async def _find_unit(
    conn: AsyncConnection[Any], run_id: UUID, kind: UnitKind, unit_key: str
) -> UnitReservation | None:
    cur = await conn.execute(
        """
        SELECT state, result, reason
        FROM budget_ledger
        WHERE run_id = %s AND kind = %s AND unit_key = %s
        """,
        (run_id, kind, unit_key),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return UnitReservation(
        allowed=not (kind == "fetch" and row["state"] == "failed"),
        unit_key=unit_key,
        state=row["state"],
        is_replay=True,
        result=row["result"],
        reason=row["reason"],
    )


async def _count_units(conn: AsyncConnection[Any], run_id: UUID, kind: UnitKind) -> int:
    cur = await conn.execute(
        "SELECT count(*) AS used FROM budget_ledger WHERE run_id = %s AND kind = %s",
        (run_id, kind),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row["used"])


def _denied(unit_key: str, reason: str) -> UnitReservation:
    return UnitReservation(
        allowed=False, unit_key=unit_key, state="denied", is_replay=False, reason=reason
    )


async def _insert_unit(
    conn: AsyncConnection[Any], run_id: UUID, kind: UnitKind, unit_key: str, *, used: int
) -> UnitReservation:
    await conn.execute(
        """
        INSERT INTO budget_ledger (run_id, kind, unit_key, state)
        VALUES (%s, %s, %s, 'reserved')
        """,
        (run_id, kind, unit_key),
    )
    await conn.execute(_SET_USED_SQL[kind], (used, run_id))
    return UnitReservation(allowed=True, unit_key=unit_key, state="reserved", is_replay=False)


async def _settle_unit(
    conn: AsyncConnection[Any],
    run_id: UUID,
    kind: UnitKind,
    unit_key: str,
    succeeded: bool,
    result: dict[str, Any] | None,
    reason: str | None,
) -> None:
    await conn.execute(
        """
        UPDATE budget_ledger
        SET state = %s,
            reason = %s,
            result = %s,
            attempts = attempts + 1,
            settled_at = now()
        WHERE run_id = %s AND kind = %s AND unit_key = %s
        """,
        (
            "succeeded" if succeeded else "failed",
            reason,
            Jsonb(result) if result is not None else None,
            run_id,
            kind,
            unit_key,
        ),
    )
