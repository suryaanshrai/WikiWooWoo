"""The event log of each run, and Postgres notifications to the API and the workers."""

from __future__ import annotations

import json
import uuid
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from wikiwoowoo.core.errors import NotFoundError
from wikiwoowoo.core.logging import get_logger

logger = get_logger(__name__)

MAX_EVENT_PAYLOAD_BYTES = 16 * 1024
MAX_LOGGED_CHARS = 200
EventVisibility = Literal["headline", "detail"]

_TERMINAL_END_REASONS_PLAIN: dict[str, str] = {
    "answered": "done",
    "gaps_reported": "some gaps remain",
    "budget_exhausted": "research limit reached",
    "cost_cap": "run cost limit reached",
    "no_evidence": "no usable evidence found",
    "timeout": "timed out",
    "provider_unavailable": "AI provider unavailable",
    "invalid_model_output": "invalid model output",
    "crash_loop": "repeated interruptions",
    "internal_error": "internal error",
    "collection_reset": "article collection was reset",
    "user_cancelled": "cancelled",
    "inactivity_timeout": "ended due to inactivity",
    "operator_cancelled": "cancelled by operator",
}


def sanitize_template_text(value: str, *, max_len: int = 120) -> str:
    """One short line without control characters, safe to put in a headline."""
    cleaned = "".join(ch if ch >= " " and ch != "\x7f" else " " for ch in value)
    collapsed = " ".join(cleaned.split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max(0, max_len - 3)].rstrip() + "..."


def plain_end_reason(end_reason: str | None) -> str:
    if not end_reason:
        return "finished"
    return _TERMINAL_END_REASONS_PLAIN.get(end_reason, end_reason.replace("_", " "))


def format_queued_headline(
    queued_reason: str,
    *,
    queue_position: int | None = None,
    queue_wait_reason: str | None = None,
) -> str:
    if queued_reason == "resume_clarification":
        return "Got your answer, picking up where we left off"
    if queued_reason in ("resume_crash", "resume_drain"):
        return "Resuming after an interruption"
    if queue_wait_reason == "user_cap":
        return "Waiting: you already have 2 research runs going"
    if queue_wait_reason == "spend_capped":
        return "Paused: daily service capacity reached, resumes at 00:00 UTC"
    if queue_position is not None:
        return f"Waiting in line (position {queue_position})"
    return "Waiting in line"


def format_terminal_headline(status: str, end_reason: str | None) -> str:
    if status == "completed":
        return "Done"
    if status == "completed_with_gaps":
        return f"Done, with gaps: {plain_end_reason(end_reason)}"
    if status == "failed":
        return f"Something went wrong: {plain_end_reason(end_reason)}"
    if status == "cancelled" and end_reason == "inactivity_timeout":
        return "Ended due to inactivity"
    return "Cancelled"


def payload_fits(payload: dict[str, Any]) -> bool:
    size = len(json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8"))
    return size <= MAX_EVENT_PAYLOAD_BYTES


async def notify_user_signal(
    conn: AsyncConnection[Any],
    user_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    """Send a signal to the user's open tabs; it is not stored."""
    signal = {"user_id": str(user_id), "event": event_type, "data": payload}
    envelope = json.dumps(signal, separators=(",", ":"), default=str)
    if len(envelope.encode("utf-8")) > 7500:
        # Postgres refuses payloads of 8000 bytes or more.
        envelope = json.dumps({**signal, "data": {"truncated": True}}, separators=(",", ":"))
    await conn.execute("SELECT pg_notify('wk_user', %s)", (envelope,))


async def signal_run_status(
    conn: AsyncConnection[Any],
    *,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
    chat_id: uuid.UUID,
    status: str,
    headline: str,
    phase: str | None = None,
    end_reason: str | None = None,
) -> None:
    """Tell the user's open tabs that a run changed status."""
    payload: dict[str, Any] = {
        "run_id": str(run_id),
        "chat_id": str(chat_id),
        "status": status,
        "phase": phase,
        "headline": headline,
    }
    if end_reason is not None:
        payload["end_reason"] = end_reason
    await notify_user_signal(conn, user_id, "run.status_changed", payload)


async def wake_workers(conn: AsyncConnection[Any], run_id: uuid.UUID) -> None:
    """Make workers look at the queue now: a run was added or a slot became free."""
    await conn.execute("SELECT pg_notify('wk_queue', %s)", (str(run_id),))


async def append_event(
    conn: AsyncConnection[Any],
    run_id: uuid.UUID,
    *,
    event_key: str,
    event_type: str,
    visibility: EventVisibility,
    phase: str | None,
    headline: str | None,
    payload: dict[str, Any],
) -> None:
    """Append an event with the next ``seq`` of the run.

    The same ``event_key`` is stored only once, so a repeated step does not repeat its events.
    """
    if not payload_fits(payload):
        raise ValueError(f"Run event payload exceeds {MAX_EVENT_PAYLOAD_BYTES} bytes")

    # The lock keeps seq without gaps or doubles.
    cur = await conn.execute("SELECT last_event_seq FROM runs WHERE id = %s FOR UPDATE", (run_id,))
    run = await cur.fetchone()
    if run is None:
        raise NotFoundError("Run not found.")
    seq = run["last_event_seq"] + 1
    safe_headline = sanitize_template_text(headline, max_len=240) if headline else None

    cur = await conn.execute(
        """
        INSERT INTO run_events (
            run_id, seq, event_key, type, visibility, phase, headline, payload
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (run_id, event_key) DO NOTHING
        """,
        (run_id, seq, event_key, event_type, visibility, phase, safe_headline, Jsonb(payload)),
    )
    if cur.rowcount == 0:
        return
    await conn.execute("UPDATE runs SET last_event_seq = %s WHERE id = %s", (seq, run_id))
    hint = {"run_id": str(run_id), "seq": seq, "type": event_type}
    await conn.execute(
        "SELECT pg_notify('wk_events', %s)", (json.dumps(hint, separators=(",", ":")),)
    )
    logger.info(
        "run_step",
        run_id=str(run_id),
        step=event_type,
        key=event_key,
        headline=safe_headline,
        details={
            name: sanitize_template_text(value, max_len=MAX_LOGGED_CHARS)
            if isinstance(value, str)
            else value
            for name, value in payload.items()
            if isinstance(value, str | int | float)
        },
    )


async def list_events_for_run(
    conn: AsyncConnection[Any],
    run_id: uuid.UUID,
    *,
    after_seq: int = 0,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Return the events after ``after_seq``; the caller checks who may read them."""
    cur = await conn.execute(
        """
        SELECT seq, event_key, type, visibility, phase, headline, payload, created_at
        FROM run_events
        WHERE run_id = %s AND seq > %s
        ORDER BY seq ASC
        LIMIT %s
        """,
        (run_id, after_seq, limit),
    )
    return [{**row, "created_at": row["created_at"].isoformat()} for row in await cur.fetchall()]
