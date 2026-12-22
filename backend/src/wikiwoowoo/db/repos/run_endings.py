"""How a run ends: answered, failed, cancelled or timed out, and what is announced then."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from wikiwoowoo.core.errors import ConflictError, NotFoundError
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import notifications as notif_repo

TERMINAL_STATUSES = frozenset({"completed", "completed_with_gaps", "failed", "cancelled"})

# Milliseconds since the run last started running.
_SEGMENT_MS_SQL = """GREATEST(
                0,
                (EXTRACT(EPOCH FROM (now() - COALESCE(segment_started_at, now()))) * 1000)::bigint
            )"""

# Leaving ``running``: add the time just spent and give up the lease.
LEAVE_RUNNING_SQL = f"""phase = NULL,
            active_ms = active_ms + {_SEGMENT_MS_SQL},
            segment_started_at = NULL,
            lease_owner = NULL,
            lease_expires_at = NULL"""


async def delete_checkpoint_thread(conn: AsyncConnection[Any], run_id: uuid.UUID) -> None:
    """Delete the saved graph state of a run that will not continue."""
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        await conn.execute(
            f"DELETE FROM {table} WHERE thread_id = %s",  # noqa: S608
            (str(run_id),),
        )


async def _finish_running(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    status: str,
    end_reason: str,
    worker_id: str | None,
    error: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Move a running run to a terminal status; ``None`` if it is not running or not ours."""
    cur = await conn.execute(
        f"""
        UPDATE runs
        SET status = %s,
            end_reason = %s,
            error = %s,
            queued_reason = NULL,
            finished_at = now(),
            {LEAVE_RUNNING_SQL}
        WHERE id = %s AND status = 'running' AND (%s::text IS NULL OR lease_owner = %s)
        RETURNING user_id, chat_id, question
        """,  # noqa: S608
        (
            status,
            end_reason,
            Jsonb(error) if error is not None else None,
            run_id,
            worker_id,
            worker_id,
        ),
    )
    return await cur.fetchone()


async def announce_end(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    run: dict[str, Any],
    status: str,
    end_reason: str,
    event_key: str = "run:finished",
    event_type: str = "run.finished",
    browser_ack_seconds: int = 30,
    extra_payload: dict[str, Any] | None = None,
) -> None:
    """Create the notification, append the last event, tell open tabs and wake the workers."""
    notif_id, notif_status = await notif_repo.create_notification_for_terminal_run(
        conn,
        run_id=run_id,
        user_id=run["user_id"],
        run_status=status,
        end_reason=end_reason,
        browser_ack_seconds=browser_ack_seconds,
    )
    headline = events_repo.format_terminal_headline(status, end_reason)
    payload: dict[str, Any] = {"status": status, "end_reason": end_reason, **(extra_payload or {})}
    if notif_status != "skipped":
        payload["notification_id"] = str(notif_id)
    await events_repo.append_event(
        conn,
        run_id,
        event_key=event_key,
        event_type=event_type,
        visibility="headline",
        phase=None,
        headline=headline,
        payload=payload,
    )
    await events_repo.signal_run_status(
        conn,
        user_id=run["user_id"],
        run_id=run_id,
        chat_id=run["chat_id"],
        status=status,
        headline=headline,
        end_reason=end_reason,
    )
    if notif_status == "pending_browser":
        await events_repo.notify_user_signal(
            conn,
            run["user_id"],
            "notification.due",
            notif_repo.format_notification_payload(
                notification_id=notif_id,
                run_id=run_id,
                chat_id=run["chat_id"],
                status=status,
                end_reason=end_reason,
                question=str(run["question"]),
            ),
        )
    await events_repo.wake_workers(conn, run_id)


async def _save_answer(
    conn: AsyncConnection[Any],
    run_id: uuid.UUID,
    answer: dict[str, Any],
    validation_report: dict[str, Any] | None,
    judge_verdict: dict[str, Any] | None,
) -> None:
    await conn.execute(
        """
        INSERT INTO answers (
            run_id, interpretation, assumptions, other_interpretations, body,
            gaps, summary, validation_report, judge_verdict
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            run_id,
            answer.get("interpretation"),
            Jsonb(answer.get("assumptions", [])),
            Jsonb(answer.get("other_interpretations", [])),
            Jsonb({"sections": answer.get("sections", [])}),
            Jsonb(answer.get("gaps", [])),
            str(answer.get("summary", "")),
            Jsonb(validation_report or {}),
            Jsonb(judge_verdict) if judge_verdict is not None else None,
        ),
    )


async def _save_claims(
    conn: AsyncConnection[Any], run_id: uuid.UUID, claims: list[dict[str, Any]]
) -> None:
    for claim in claims:
        await conn.execute(
            """
            INSERT INTO answer_claims (
                run_id, claim_no, sub_question_id, text, is_key, support, citation_nos
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_id, claim_no) DO NOTHING
            """,
            (
                run_id,
                int(claim["claim_no"]),
                claim.get("sub_question_id"),
                str(claim["text"]),
                bool(claim.get("is_key", False)),
                claim.get("support"),
                list(claim.get("citation_nos", [])),
            ),
        )


async def _save_citations(
    conn: AsyncConnection[Any], run_id: uuid.UUID, citations: list[dict[str, Any]]
) -> None:
    for citation in citations:
        await conn.execute(
            """
            INSERT INTO citations (
                run_id, citation_no, page_id, rev_id, title, url, permalink,
                section_path, passage_text, evidence_label
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_id, citation_no) DO NOTHING
            """,
            (
                run_id,
                int(citation["citation_no"]),
                int(citation["page_id"]),
                int(citation["rev_id"]),
                str(citation["title"]),
                str(citation["url"]),
                str(citation["permalink"]),
                list(citation.get("section_path", [])),
                str(citation["passage_text"]),
                str(citation["evidence_label"]),
            ),
        )


async def _save_answer_embedding(conn: AsyncConnection[Any], run_id: uuid.UUID) -> None:
    """Keep the average vector of the cited passages, because articles are deleted later."""
    await conn.execute(
        """
        UPDATE answers
        SET embedding = (
            SELECT avg(ch.embedding)
            FROM citations ci
            JOIN run_evidence e ON e.run_id = ci.run_id AND e.label = ci.evidence_label
            JOIN chunks ch ON ch.id = e.chunk_id
            WHERE ci.run_id = %(run_id)s
        )
        WHERE run_id = %(run_id)s
        """,
        {"run_id": run_id},
    )


async def complete_run(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    end_reason: Literal["answered", "gaps_reported", "budget_exhausted", "cost_cap", "no_evidence"],
    answer_payload: dict[str, Any],
    validation_report: dict[str, Any] | None = None,
    judge_verdict: dict[str, Any] | None = None,
    claims: list[dict[str, Any]] | None = None,
    citations: list[dict[str, Any]] | None = None,
    worker_id: str | None = None,
    browser_ack_seconds: int = 30,
) -> bool:
    """Save the validated answer and finish the run."""
    target_status = "completed" if end_reason == "answered" else "completed_with_gaps"
    row = await _finish_running(
        conn, run_id=run_id, status=target_status, end_reason=end_reason, worker_id=worker_id
    )
    if row is None:
        return False

    await _save_answer(conn, run_id, answer_payload, validation_report, judge_verdict)
    await _save_claims(conn, run_id, claims or [])
    await _save_citations(conn, run_id, citations or [])
    await _save_answer_embedding(conn, run_id)

    await events_repo.append_event(
        conn,
        run_id,
        event_key="answer:ready",
        event_type="answer.ready",
        visibility="headline",
        phase="finalizing",
        headline="Checking final answer",
        # The answer itself is already saved above; clients read it from the run.
        payload=answer_payload
        if events_repo.payload_fits(answer_payload)
        else {"summary": str(answer_payload.get("summary", "")), "truncated": True},
    )
    await announce_end(
        conn,
        run_id=run_id,
        run=row,
        status=target_status,
        end_reason=end_reason,
        browser_ack_seconds=browser_ack_seconds,
    )
    return True


async def fail_run(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    end_reason: Literal[
        "timeout",
        "provider_unavailable",
        "invalid_model_output",
        "crash_loop",
        "internal_error",
        "collection_reset",
    ],
    error_payload: dict[str, Any],
    worker_id: str | None = None,
    browser_ack_seconds: int = 30,
) -> bool:
    row = await _finish_running(
        conn,
        run_id=run_id,
        status="failed",
        end_reason=end_reason,
        worker_id=worker_id,
        error=error_payload,
    )
    if row is None:
        return False
    await announce_end(
        conn,
        run_id=run_id,
        run=row,
        status="failed",
        end_reason=end_reason,
        browser_ack_seconds=browser_ack_seconds,
        extra_payload={"error": error_payload},
    )
    return True


async def finalize_run_cancelled(
    conn: AsyncConnection[Any], *, run_id: uuid.UUID, worker_id: str | None = None
) -> bool:
    """End a running run because its user cancelled it."""
    row = await _finish_running(
        conn, run_id=run_id, status="cancelled", end_reason="user_cancelled", worker_id=worker_id
    )
    if row is None:
        return False
    await announce_end(
        conn,
        run_id=run_id,
        run=row,
        status="cancelled",
        end_reason="user_cancelled",
        event_key="run:cancelled",
        event_type="run.cancelled",
    )
    return True


async def cancel_if_requested(
    conn: AsyncConnection[Any], *, run_id: uuid.UUID, worker_id: str
) -> bool:
    """Lock the run; if its user asked to cancel it, end it now (admission skips such runs)."""
    cur = await conn.execute(
        "SELECT cancel_requested_at FROM runs WHERE id = %s FOR UPDATE", (run_id,)
    )
    row = await cur.fetchone()
    if row is None or row["cancel_requested_at"] is None:
        return False
    return await finalize_run_cancelled(conn, run_id=run_id, worker_id=worker_id)


async def _cancel_waiting(
    conn: AsyncConnection[Any],
    run: dict[str, Any],
    *,
    end_reason: Literal["user_cancelled", "operator_cancelled"],
    browser_ack_seconds: int = 30,
) -> None:
    """Cancel a queued or paused run whose row the caller has locked."""
    run_id: uuid.UUID = run["id"]
    await conn.execute(
        "UPDATE clarifications SET status = 'cancelled' WHERE run_id = %s AND status = 'open'",
        (run_id,),
    )
    await conn.execute(
        """
        UPDATE runs
        SET status = 'cancelled',
            end_reason = %s,
            phase = NULL,
            queued_reason = NULL,
            finished_at = now(),
            cancel_requested_at = COALESCE(cancel_requested_at, now())
        WHERE id = %s AND status = %s
        """,
        (end_reason, run_id, run["status"]),
    )
    if run["status"] == "awaiting_clarification":
        await delete_checkpoint_thread(conn, run_id)
    await announce_end(
        conn,
        run_id=run_id,
        run=run,
        status="cancelled",
        end_reason=end_reason,
        event_key="run:cancelled",
        event_type="run.cancelled",
        browser_ack_seconds=browser_ack_seconds,
    )


async def cancel_run(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    run_id: uuid.UUID,
) -> tuple[dict[str, Any], int]:
    """Cancel a waiting run now, or ask the worker of a running one to stop.

    Returns the response and its HTTP status: 200 when cancelled, 202 when still cancelling.
    """
    ctx.require_scope("runs:write")
    cur = await conn.execute(
        """
        SELECT id, user_id, chat_id, question, status, end_reason
        FROM runs
        WHERE id = %s AND user_id = %s
        FOR UPDATE
        """,
        (run_id, ctx.user_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError("Run not found.")

    status = row["status"]
    end_reason = row["end_reason"]
    cancelled = {"run_id": run_id, "status": "cancelled", "end_reason": "user_cancelled"}

    if status == "cancelled" and end_reason == "user_cancelled":
        return cancelled, 200
    if status in TERMINAL_STATUSES:
        raise ConflictError(
            "Run has already finished.",
            code="already_finished",
            details={"status": status, "end_reason": end_reason},
        )

    if status in ("queued", "awaiting_clarification"):
        await _cancel_waiting(conn, row, end_reason="user_cancelled")
        return cancelled, 200

    await conn.execute(
        """
        UPDATE runs
        SET cancel_requested_at = COALESCE(cancel_requested_at, now())
        WHERE id = %s AND status = 'running'
        """,
        (run_id,),
    )
    await conn.execute("SELECT pg_notify('wk_cancel', %s)", (str(run_id),))
    return {"run_id": run_id, "status": "cancelling", "end_reason": None}, 202


async def cancel_waiting_runs_of_disabled_users(
    conn: AsyncConnection[Any], *, browser_ack_seconds: int = 30
) -> int:
    cur = await conn.execute(
        """
        SELECT r.id, r.user_id, r.chat_id, r.question, r.status
        FROM runs r
        JOIN users u ON u.id = r.user_id
        WHERE u.status = 'disabled' AND r.status IN ('queued', 'awaiting_clarification')
        FOR UPDATE OF r SKIP LOCKED
        """
    )
    rows = await cur.fetchall()
    for row in rows:
        await _cancel_waiting(
            conn, row, end_reason="operator_cancelled", browser_ack_seconds=browser_ack_seconds
        )
    return len(rows)


def timeout_error(limit_seconds: int) -> dict[str, Any]:
    return {
        "code": "timeout",
        "message": f"Run exceeded maximum active time ({limit_seconds}s).",
        "limit_seconds": limit_seconds,
    }


async def fail_overdue_runs(
    conn: AsyncConnection[Any],
    *,
    fast_max_seconds: int = 300,
    detailed_max_seconds: int = 900,
    browser_ack_seconds: int = 30,
) -> int:
    """Fail runs that used up their running time; waiting time does not count."""
    cur = await conn.execute(
        f"""
        SELECT id, mode
        FROM runs
        WHERE status = 'running'
          AND active_ms + {_SEGMENT_MS_SQL}
              > CASE mode WHEN 'fast' THEN %s ELSE %s END * 1000
        FOR UPDATE SKIP LOCKED
        """,  # noqa: S608
        (fast_max_seconds, detailed_max_seconds),
    )
    timed_out = 0
    for row in await cur.fetchall():
        limit_s = fast_max_seconds if row["mode"] == "fast" else detailed_max_seconds
        if await fail_run(
            conn,
            run_id=row["id"],
            end_reason="timeout",
            error_payload=timeout_error(limit_s),
            browser_ack_seconds=browser_ack_seconds,
        ):
            timed_out += 1
    return timed_out
