"""The run queue: who is next, admission under the caps, leases, and putting runs back."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from psycopg import AsyncConnection

from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos.run_endings import (
    LEAVE_RUNNING_SQL,
    cancel_if_requested,
    fail_run,
    finalize_run_cancelled,
)
from wikiwoowoo.db.repos.service_flags import get_service_flags
from wikiwoowoo.db.repos.tool_budget import (
    MAX_FAILED_FETCHES_PER_RUN,
    MAX_FETCHES_PER_RUN,
    MAX_SEARCHES_PER_RUN,
)

ADMISSION_LOCK_KEY = 7001
MAX_RUN_ATTEMPTS = 3


async def compute_queue_info(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    status: str,
    per_user_max_active_runs: int = 2,
    spend_capped: bool = False,
) -> tuple[int | None, str | None]:
    """Return ``(queue_position, queue_wait_reason)``, or ``(None, None)`` when not queued."""
    if status != "queued":
        return None, None
    positions = await list_queue_positions(
        conn, per_user_max_active_runs=per_user_max_active_runs, spend_capped=spend_capped
    )
    for item in positions:
        if item["run_id"] == run_id:
            return item["queue_position"], item["queue_wait_reason"]
    return None, None


async def list_queue_positions(
    conn: AsyncConnection[Any],
    *,
    per_user_max_active_runs: int = 2,
    spend_capped: bool = False,
) -> list[dict[str, Any]]:
    """List every queued run with its position and the reason it waits.

    Same order as ``admit_next_run``: ``turn`` is how many runs the user would have active.
    """
    cur = await conn.execute(
        """
        WITH user_active AS (
            SELECT user_id, count(*)::int AS cnt
            FROM runs
            WHERE status = 'running'
            GROUP BY user_id
        )
        SELECT r.id, r.user_id, COALESCE(ua.cnt, 0) AS user_running,
               COALESCE(ua.cnt, 0)
                   + row_number() OVER (PARTITION BY r.user_id ORDER BY r.queue_ts, r.id) AS turn
        FROM runs r
        LEFT JOIN user_active ua ON ua.user_id = r.user_id
        WHERE r.status = 'queued' AND r.cancel_requested_at IS NULL
        ORDER BY turn ASC, r.queue_ts ASC, r.id ASC
        """
    )
    results: list[dict[str, Any]] = []
    runs_ahead = 0
    for row in await cur.fetchall():
        position: int | None = None
        if spend_capped:
            reason = "spend_capped"
        elif row["user_running"] >= per_user_max_active_runs:
            reason = "user_cap"
        else:
            runs_ahead += 1
            position = runs_ahead
            reason = "global_cap"
        results.append(
            {
                "run_id": row["id"],
                "user_id": row["user_id"],
                "queue_position": position,
                "queue_wait_reason": reason,
            }
        )
    return results


async def _pick_next_run(
    conn: AsyncConnection[Any], per_user_max_active_runs: int
) -> uuid.UUID | None:
    """Users with fewer active runs go first, then the oldest run.

    Plain age order would let one user's backlog take every freed slot.
    """
    cur = await conn.execute(
        """
        SELECT r.id
        FROM runs r
        CROSS JOIN LATERAL (
            SELECT count(*) AS cnt FROM runs x
            WHERE x.user_id = r.user_id AND x.status = 'running'
        ) active
        WHERE r.status = 'queued'
          AND r.cancel_requested_at IS NULL
          AND active.cnt < %s
        ORDER BY active.cnt ASC, r.queue_ts ASC, r.id ASC
        LIMIT 1
        FOR UPDATE OF r SKIP LOCKED
        """,
        (per_user_max_active_runs,),
    )
    picked = await cur.fetchone()
    return picked["id"] if picked is not None else None


async def _append_admission_event(
    conn: AsyncConnection[Any], run: dict[str, Any], queued_reason: str
) -> None:
    attempts = int(run["attempts"])
    if queued_reason == "new" and attempts == 1:
        await events_repo.append_event(
            conn,
            run["id"],
            event_key="run:started",
            event_type="run.started",
            visibility="headline",
            phase="starting",
            headline="Getting started",
            payload={
                "mode": str(run["mode"]),
                "preset_id": str(run["preset_id"]),
                "models_summary": run["models"],
                "budget_max": {
                    "searches": MAX_SEARCHES_PER_RUN,
                    "fetches": MAX_FETCHES_PER_RUN,
                    "fetch_failures": MAX_FAILED_FETCHES_PER_RUN,
                },
            },
        )
        return

    resumed = queued_reason in ("resume_crash", "resume_drain")
    await events_repo.append_event(
        conn,
        run["id"],
        event_key=f"run:resumed:{attempts}",
        event_type="run.resumed",
        visibility="headline",
        phase="starting",
        headline="Resuming after an interruption" if resumed else "Getting started",
        payload={
            "queued_reason": queued_reason,
            "restarted_after_deploy": queued_reason == "resume_drain",
        },
    )


async def admit_next_run(
    conn: AsyncConnection[Any],
    *,
    worker_id: str,
    global_max_active_runs: int = 2,
    per_user_max_active_runs: int = 2,
    lease_seconds: int = 60,
) -> dict[str, Any] | None:
    """Start the next queued run, or return ``None``; one admission at a time across workers."""
    await conn.execute("SELECT pg_advisory_xact_lock(%s)", (ADMISSION_LOCK_KEY,))

    flags = await get_service_flags(conn)
    if flags.admission_paused or flags.spend_capped:
        return None

    cnt_cur = await conn.execute(
        "SELECT count(*)::int AS active FROM runs WHERE status = 'running'"
    )
    cnt_row = await cnt_cur.fetchone()
    assert cnt_row is not None
    if cnt_row["active"] >= global_max_active_runs:
        return None

    next_run_id = await _pick_next_run(conn, per_user_max_active_runs)
    if next_run_id is None:
        return None

    upd_cur = await conn.execute(
        """
        UPDATE runs
        SET status = 'running',
            phase = 'starting',
            lease_owner = %s,
            lease_expires_at = now() + make_interval(secs => %s),
            segment_started_at = now(),
            attempts = attempts + 1,
            started_at = COALESCE(started_at, now())
        WHERE id = %s AND status = 'queued'
        RETURNING id, user_id, chat_id, question, mode, preset_id, models,
                  embedding_model, interactive, queued_reason, attempts, active_ms
        """,
        (worker_id, lease_seconds, next_run_id),
    )
    run_row = await upd_cur.fetchone()
    if run_row is None:
        return None

    prev_reason = str(run_row["queued_reason"] or "new")
    await conn.execute("UPDATE runs SET queued_reason = NULL WHERE id = %s", (run_row["id"],))

    await _append_admission_event(conn, run_row, prev_reason)
    await events_repo.signal_run_status(
        conn,
        user_id=run_row["user_id"],
        run_id=run_row["id"],
        chat_id=run_row["chat_id"],
        status="running",
        phase="starting",
        headline="Getting started",
    )
    return {**run_row, "previous_queued_reason": prev_reason}


async def renew_run_lease(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    worker_id: str,
    lease_seconds: int = 60,
) -> tuple[bool, bool]:
    """Extend a running run's lease; returns ``(still_owned, cancel_requested)``."""
    cur = await conn.execute(
        """
        UPDATE runs
        SET lease_expires_at = now() + make_interval(secs => %s)
        WHERE id = %s AND status = 'running' AND lease_owner = %s
        RETURNING cancel_requested_at IS NOT NULL AS cancel_requested
        """,
        (lease_seconds, run_id, worker_id),
    )
    row = await cur.fetchone()
    if row is None:
        return False, False
    return True, bool(row["cancel_requested"])


async def _requeue_running(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    queued_reason: Literal["resume_drain", "resume_crash"],
    interrupted_by: Literal["worker_drain", "lease_expired"],
    worker_id: str | None = None,
) -> bool:
    """Give an interrupted run back to the queue; it keeps its place in line."""
    cur = await conn.execute(
        f"""
        UPDATE runs
        SET status = 'queued',
            queued_reason = %s,
            {LEAVE_RUNNING_SQL}
        WHERE id = %s AND status = 'running' AND (%s::text IS NULL OR lease_owner = %s)
        RETURNING attempts, user_id, chat_id
        """,  # noqa: S608
        (queued_reason, run_id, worker_id, worker_id),
    )
    row = await cur.fetchone()
    if row is None:
        return False

    attempt = int(row["attempts"])
    headline = "Resuming after an interruption"
    await events_repo.append_event(
        conn,
        run_id,
        event_key=f"run:interrupted:{attempt}",
        event_type="run.interrupted",
        visibility="detail",
        phase=None,
        headline=headline,
        payload={"reason": interrupted_by, "attempt": attempt},
    )
    await events_repo.signal_run_status(
        conn,
        user_id=row["user_id"],
        run_id=run_id,
        chat_id=row["chat_id"],
        status="queued",
        headline=headline,
    )
    await events_repo.wake_workers(conn, run_id)
    return True


async def requeue_run_on_drain(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    worker_id: str,
) -> bool:
    """Put a run back in the queue because its worker is shutting down."""
    if await cancel_if_requested(conn, run_id=run_id, worker_id=worker_id):
        return False
    return await _requeue_running(
        conn,
        run_id=run_id,
        queued_reason="resume_drain",
        interrupted_by="worker_drain",
        worker_id=worker_id,
    )


async def sweep_expired_leases(
    conn: AsyncConnection[Any],
    *,
    browser_ack_seconds: int = 30,
) -> dict[str, int]:
    """Handle runs whose worker died: finish a requested cancel, give up, or queue again."""
    cur = await conn.execute(
        """
        SELECT id, attempts, cancel_requested_at
        FROM runs
        WHERE status = 'running' AND lease_expires_at < now()
        ORDER BY lease_expires_at ASC
        FOR UPDATE SKIP LOCKED
        """
    )
    counts = {"requeued": 0, "cancelled": 0, "crash_loop": 0}
    for row in await cur.fetchall():
        run_id: uuid.UUID = row["id"]
        attempts = int(row["attempts"])
        if row["cancel_requested_at"] is not None:
            if await finalize_run_cancelled(
                conn,
                run_id=run_id,
                end_reason="user_cancelled",
                browser_ack_seconds=browser_ack_seconds,
            ):
                counts["cancelled"] += 1
        elif attempts >= MAX_RUN_ATTEMPTS:
            if await fail_run(
                conn,
                run_id=run_id,
                end_reason="crash_loop",
                error_payload={
                    "code": "crash_loop",
                    "message": "Run interrupted repeatedly and could not be resumed.",
                    "attempts": attempts,
                },
                browser_ack_seconds=browser_ack_seconds,
            ):
                counts["crash_loop"] += 1
        elif await _requeue_running(
            conn, run_id=run_id, queued_reason="resume_crash", interrupted_by="lease_expired"
        ):
            counts["requeued"] += 1
    return counts
