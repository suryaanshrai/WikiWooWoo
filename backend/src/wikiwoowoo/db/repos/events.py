"""The event log of each run, and Postgres notifications to the API and the workers."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from wikiwoowoo.core.errors import NotFoundError
from wikiwoowoo.core.logging import get_logger

logger = get_logger(__name__)

MAX_EVENT_PAYLOAD_BYTES = 16 * 1024
_LOGGED_CODES = ("status", "end_reason", "reason", "queued_reason", "mode", "verdict")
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


def _serialize_event_row(row: dict[str, Any]) -> dict[str, Any]:
    created_at = row["created_at"]
    created_iso = created_at.isoformat() if isinstance(created_at, datetime) else str(created_at)
    return {
        "seq": int(row["seq"]),
        "event_key": str(row["event_key"]),
        "type": str(row["type"]),
        "visibility": str(row["visibility"]),
        "phase": row["phase"],
        "headline": row["headline"],
        "created_at": created_iso,
        "payload": row["payload"] if isinstance(row["payload"], dict) else {},
    }


def _payload_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8"))


def payload_fits(payload: dict[str, Any]) -> bool:
    return _payload_size(payload) <= MAX_EVENT_PAYLOAD_BYTES


def _check_payload_size(payload: dict[str, Any]) -> None:
    size = _payload_size(payload)
    if size > MAX_EVENT_PAYLOAD_BYTES:
        raise ValueError(
            f"Run event payload exceeds {MAX_EVENT_PAYLOAD_BYTES} bytes ({size} bytes)"
        )


async def notify_user_signal(
    conn: AsyncConnection[Any],
    user_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    """Send a signal to the user's open tabs; it is not stored."""
    envelope = json.dumps(
        {
            "user_id": str(user_id),
            "event": event_type,
            "data": payload,
        },
        separators=(",", ":"),
        default=str,
    )
    if len(envelope.encode("utf-8")) > 7500:
        # Postgres refuses payloads of 8000 bytes or more.
        envelope = json.dumps(
            {
                "user_id": str(user_id),
                "event": event_type,
                "data": {"truncated": True},
            },
            separators=(",", ":"),
        )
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
) -> tuple[dict[str, Any], bool]:
    """Append an event with the next ``seq`` of the run; returns ``(event, created)``.

    The same ``event_key`` is stored only once, so a repeated step does not repeat its events.
    """
    _check_payload_size(payload)

    # The lock keeps seq without gaps or doubles.
    run_cur = await conn.execute(
        "SELECT last_event_seq FROM runs WHERE id = %s FOR UPDATE",
        (run_id,),
    )
    run_row = await run_cur.fetchone()
    if run_row is None:
        raise NotFoundError("Run not found.")

    existing_cur = await conn.execute(
        """
        SELECT seq, event_key, type, visibility, phase, headline, payload, created_at
        FROM run_events
        WHERE run_id = %s AND event_key = %s
        """,
        (run_id, event_key),
    )
    existing = await existing_cur.fetchone()
    if existing is not None:
        return _serialize_event_row(dict(existing)), False

    next_seq = int(run_row["last_event_seq"]) + 1
    safe_headline = sanitize_template_text(headline, max_len=240) if headline else None

    ins_cur = await conn.execute(
        """
        INSERT INTO run_events (
            run_id, seq, event_key, type, visibility, phase, headline, payload
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING seq, event_key, type, visibility, phase, headline, payload, created_at
        """,
        (run_id, next_seq, event_key, event_type, visibility, phase, safe_headline, Jsonb(payload)),
    )
    inserted = await ins_cur.fetchone()
    assert inserted is not None

    await conn.execute(
        "UPDATE runs SET last_event_seq = %s WHERE id = %s",
        (next_seq, run_id),
    )
    event = _serialize_event_row(dict(inserted))
    logger.info(
        "run_step",
        run_id=str(run_id),
        step=event_type,
        key=event_key,
        # Only numbers and codes: other values can quote the question, the answer or an article.
        details={
            name: value
            for name, value in payload.items()
            if isinstance(value, int | float) or name in _LOGGED_CODES
        },
    )

    hint = json.dumps(
        {"run_id": str(run_id), "seq": next_seq, "type": event_type}, separators=(",", ":")
    )
    await conn.execute("SELECT pg_notify('wk_events', %s)", (hint,))
    return event, True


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
    rows = await cur.fetchall()
    return [_serialize_event_row(dict(r)) for r in rows]
