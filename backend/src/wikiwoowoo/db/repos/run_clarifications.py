"""Clarifications: pause a run to ask its user, take the reply, remind, and expire."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from wikiwoowoo.core.errors import ConflictError, NotFoundError, ValidationAppError
from wikiwoowoo.core.text import clean_user_text
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos.run_endings import (
    LEAVE_RUNNING_SQL,
    announce_end,
    cancel_if_requested,
    delete_checkpoint_thread,
)
from wikiwoowoo.db.repos.run_queue import compute_queue_info


def validate_clarification_free_text(free_text: str) -> str:
    cleaned = clean_user_text(free_text)
    if not 1 <= len(cleaned) <= 200:
        raise ValidationAppError(
            "free_text must be between 1 and 200 characters.",
            code="validation_error",
            details={"field": "free_text"},
        )
    return cleaned


async def pause_for_clarification(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    worker_id: str,
    prompt: str,
    options: list[dict[str, Any]],
    allow_free_text: bool = True,
    ttl: timedelta = timedelta(hours=3),
) -> bool:
    """Pause a running run until its user replies; false if it was cancelled or is not ours."""
    if await cancel_if_requested(conn, run_id=run_id, worker_id=worker_id):
        return False
    now = datetime.now(UTC)
    expires_at = now + ttl
    upd_cur = await conn.execute(
        f"""
        UPDATE runs
        SET status = 'awaiting_clarification',
            {LEAVE_RUNNING_SQL}
        WHERE id = %s AND status = 'running' AND lease_owner = %s
        RETURNING user_id, chat_id
        """,  # noqa: S608
        (run_id, worker_id),
    )
    row = await upd_cur.fetchone()
    if row is None:
        return False

    opts_payload = {"items": options, "allow_free_text": allow_free_text}
    await conn.execute(
        """
        INSERT INTO clarifications (run_id, prompt, options, status, requested_at, expires_at)
        VALUES (%s, %s, %s, 'open', %s, %s)
        ON CONFLICT (run_id) DO UPDATE
            SET prompt = EXCLUDED.prompt,
                options = EXCLUDED.options,
                status = 'open',
                requested_at = EXCLUDED.requested_at,
                expires_at = EXCLUDED.expires_at,
                reminder_sent_at = NULL,
                answered_at = NULL,
                answer = NULL
        """,
        (run_id, prompt, Jsonb(opts_payload), now, expires_at),
    )

    headline = "Need your input to continue"
    await events_repo.append_event(
        conn,
        run_id,
        event_key="clarify:requested",
        event_type="clarification.requested",
        visibility="headline",
        phase=None,
        headline=headline,
        payload={
            "prompt": prompt,
            "options": options,
            "allow_free_text": allow_free_text,
            "expires_at": expires_at.isoformat(),
        },
    )
    await events_repo.signal_run_status(
        conn,
        user_id=row["user_id"],
        run_id=run_id,
        chat_id=row["chat_id"],
        status="awaiting_clarification",
        headline=headline,
    )
    await events_repo.wake_workers(conn, run_id)
    return True


async def _lock_run_and_clarification(
    conn: AsyncConnection[Any], ctx: UserContext, run_id: uuid.UUID
) -> tuple[dict[str, Any], dict[str, Any]]:
    run_cur = await conn.execute(
        """
        SELECT chat_id, status, queued_reason
        FROM runs
        WHERE id = %s AND user_id = %s
        FOR UPDATE
        """,
        (run_id, ctx.user_id),
    )
    run = await run_cur.fetchone()
    if run is None:
        raise NotFoundError("Run not found.")

    clarification_cur = await conn.execute(
        """
        SELECT options, status, expires_at, answer
        FROM clarifications
        WHERE run_id = %s
        FOR UPDATE
        """,
        (run_id,),
    )
    clarification = await clarification_cur.fetchone()
    if clarification is None:
        raise ConflictError("Run is not awaiting clarification.", code="invalid_state")
    return run, clarification


def _require_open(run: dict[str, Any], clarification: dict[str, Any]) -> None:
    status = clarification["status"]
    expires_at: datetime = clarification["expires_at"]
    if status == "expired" or (status == "open" and expires_at <= datetime.now(UTC)):
        raise ConflictError(
            "Clarification window has expired.",
            code="run_expired",
            details={"expired_at": expires_at.isoformat()},
        )
    if run["status"] != "awaiting_clarification" or status != "open":
        raise ConflictError("Run is not awaiting clarification.", code="invalid_state")


def _match_offered_option(reply: dict[str, str], offered: dict[str, Any]) -> dict[str, str]:
    """Return the answer to store: free text as it is, a chosen option with its label."""
    if "free_text" in reply:
        if not offered["allow_free_text"]:
            raise ValidationAppError(
                "Free-text replies are not enabled for this clarification.",
                code="validation_error",
                details={"field": "free_text"},
            )
        return reply
    for option in offered["items"]:
        if option["option_id"] == reply["option_id"]:
            return {**reply, "label": str(option.get("label", ""))}
    raise ValidationAppError(
        "option_id is not in the offered clarification options.",
        code="validation_error",
        details={"field": "option_id"},
    )


async def reply_clarification(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    run_id: uuid.UUID,
    *,
    option_id: str | None = None,
    free_text: str | None = None,
    per_user_max_active_runs: int = 2,
    spend_capped: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Answer an open clarification and queue the run again.

    Returns ``(response, accepted)``; ``accepted`` is false when the same reply was sent twice.
    """
    ctx.require_scope("runs:write")
    if (option_id is None) == (free_text is None):
        raise ValidationAppError(
            "Provide exactly one of option_id or free_text.",
            code="validation_error",
        )
    if free_text is not None:
        reply = {"free_text": validate_clarification_free_text(free_text)}
    else:
        reply = {"option_id": str(option_id)}

    run, clarification = await _lock_run_and_clarification(conn, ctx, run_id)

    async def response(status: str, queued_reason: str | None) -> dict[str, Any]:
        queue_position, _ = await compute_queue_info(
            conn,
            run_id=run_id,
            status=status,
            per_user_max_active_runs=per_user_max_active_runs,
            spend_capped=spend_capped,
        )
        return {
            "run_id": run_id,
            "status": status,
            "queued_reason": queued_reason,
            "queue_position": queue_position,
        }

    if clarification["status"] == "answered":
        if not reply.items() <= clarification["answer"].items():
            raise ConflictError("Clarification was already answered.", code="already_answered")
        return await response(run["status"], run["queued_reason"]), False

    _require_open(run, clarification)
    answer = _match_offered_option(reply, clarification["options"])

    await conn.execute(
        """
        UPDATE clarifications
        SET status = 'answered', answered_at = now(), answer = %s
        WHERE run_id = %s AND status = 'open'
        """,
        (Jsonb(answer), run_id),
    )
    # queue_ts stays as it was, so the run does not go to the back of the line.
    await conn.execute(
        """
        UPDATE runs
        SET status = 'queued', queued_reason = 'resume_clarification', phase = NULL
        WHERE id = %s AND status = 'awaiting_clarification'
        """,
        (run_id,),
    )

    headline = events_repo.format_queued_headline("resume_clarification")
    await events_repo.append_event(
        conn,
        run_id,
        event_key="clarify:answered",
        event_type="clarification.answered",
        visibility="headline",
        phase=None,
        headline=headline,
        payload=answer,
    )
    await events_repo.signal_run_status(
        conn,
        user_id=ctx.user_id,
        run_id=run_id,
        chat_id=run["chat_id"],
        status="queued",
        headline=headline,
    )
    await events_repo.wake_workers(conn, run_id)
    return await response("queued", "resume_clarification"), True


async def send_clarification_reminders(
    conn: AsyncConnection[Any],
    *,
    reminder_before: timedelta = timedelta(minutes=30),
) -> int:
    """Remind users in their open tabs that a clarification is about to expire."""
    cur = await conn.execute(
        """
        UPDATE clarifications c
        SET reminder_sent_at = now()
        FROM runs r
        WHERE c.run_id = r.id
          AND c.status = 'open'
          AND c.reminder_sent_at IS NULL
          AND c.expires_at > now()
          AND c.expires_at <= now() + make_interval(secs => %s)
        RETURNING c.run_id, r.user_id, r.chat_id, c.expires_at
        """,
        (int(reminder_before.total_seconds()),),
    )
    rows = await cur.fetchall()
    now = datetime.now(UTC)
    for row in rows:
        minutes_left = max(1, int((row["expires_at"] - now).total_seconds() // 60))
        await events_repo.notify_user_signal(
            conn,
            row["user_id"],
            "clarification.reminder",
            {
                "run_id": str(row["run_id"]),
                "chat_id": str(row["chat_id"]),
                "expires_at": row["expires_at"].isoformat(),
                "minutes_left": minutes_left,
            },
        )
    return len(rows)


async def expire_clarifications(
    conn: AsyncConnection[Any],
    *,
    browser_ack_seconds: int = 30,
) -> int:
    """End runs whose user never replied."""
    cur = await conn.execute(
        """
        SELECT c.run_id, c.requested_at, c.expires_at, r.user_id, r.chat_id, r.question
        FROM clarifications c
        JOIN runs r ON r.id = c.run_id
        WHERE c.status = 'open' AND c.expires_at <= now()
        ORDER BY c.expires_at ASC
        FOR UPDATE OF c, r SKIP LOCKED
        """
    )
    rows = await cur.fetchall()
    for row in rows:
        run_id: uuid.UUID = row["run_id"]
        await conn.execute(
            "UPDATE clarifications SET status = 'expired' WHERE run_id = %s", (run_id,)
        )
        await conn.execute(
            """
            UPDATE runs
            SET status = 'cancelled',
                end_reason = 'inactivity_timeout',
                phase = NULL,
                queued_reason = NULL,
                lease_owner = NULL,
                lease_expires_at = NULL,
                finished_at = now()
            WHERE id = %s AND status = 'awaiting_clarification'
            """,
            (run_id,),
        )
        await delete_checkpoint_thread(conn, run_id)
        await announce_end(
            conn,
            run_id=run_id,
            run=row,
            status="cancelled",
            end_reason="inactivity_timeout",
            event_key="run:expired",
            event_type="run.expired",
            browser_ack_seconds=browser_ack_seconds,
            extra_payload={
                "requested_at": row["requested_at"].isoformat(),
                "expired_at": datetime.now(UTC).isoformat(),
            },
        )
    return len(rows)
