"""Runs repository implementing the full run state machine (T1..T10) and MU-1 isolation."""

from __future__ import annotations

import base64
import json
import re
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from wikiwoowoo.core.errors import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    RateLimitedError,
    ServiceCapacityError,
    ValidationAppError,
)
from wikiwoowoo.core.ids import compute_request_fingerprint, new_uuid7
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import chats as chats_repo
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import notifications as notif_repo
from wikiwoowoo.db.repos import users as users_repo
from wikiwoowoo.db.repos.ledger import raise_if_daily_spend_capped, seconds_until_midnight_utc

ADMISSION_LOCK_KEY = 7001
MAX_RUN_ATTEMPTS = 3
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

RunMode = Literal["fast", "detailed"]
RunStatus = Literal[
    "queued",
    "running",
    "awaiting_clarification",
    "completed",
    "completed_with_gaps",
    "failed",
    "cancelled",
]
TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"completed", "completed_with_gaps", "failed", "cancelled"}
)


def _strip_control_chars(text: str) -> str:
    """Remove NUL and ASCII control chars (preserving spaces/tabs/newlines normalized)."""
    return "".join(ch for ch in text if ch in ("\t", "\n", "\r") or (ch >= " " and ch != "\x7f"))


def validate_request_id(request_id: str) -> str:
    """Validate client idempotency key per SEC-2."""
    if not _REQUEST_ID_RE.match(request_id):
        raise ValidationAppError(
            "request_id must be 1..128 characters matching ^[A-Za-z0-9._:-]+$.",
            code="validation_error",
            details={"field": "request_id"},
        )
    return request_id


def normalize_and_validate_question(question: str) -> str:
    """Normalize NFC, strip NUL/control chars, trim, and check 3..2000 char bounds."""
    normalized = unicodedata.normalize("NFC", _strip_control_chars(question)).strip()
    if len(normalized) < 3 or len(normalized) > 2000:
        raise ValidationAppError(
            "question must be between 3 and 2000 characters.",
            code="validation_error",
            details={"field": "question"},
        )
    return normalized


def validate_clarification_free_text(free_text: str) -> str:
    """Normalize NFC, strip control chars, trim, and check 1..200 char bounds."""
    cleaned = unicodedata.normalize("NFC", _strip_control_chars(free_text)).strip()
    if len(cleaned) < 1 or len(cleaned) > 200:
        raise ValidationAppError(
            "free_text must be between 1 and 200 characters.",
            code="validation_error",
            details={"field": "free_text"},
        )
    return cleaned


def encode_run_cursor(created_at: datetime, run_id: uuid.UUID) -> str:
    raw = json.dumps(
        {"ts": created_at.isoformat(), "id": str(run_id)},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_run_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict) or "ts" not in payload or "id" not in payload:
            raise ValueError("missing keys")
        return datetime.fromisoformat(str(payload["ts"])), uuid.UUID(str(payload["id"]))
    except Exception as exc:
        raise BadRequestError("Invalid pagination cursor.", code="invalid_cursor") from exc


def _default_chat_title(question: str) -> str:
    if len(question) <= 80:
        return question
    return question[:77].rstrip() + "..."


async def compute_queue_info(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    user_id: uuid.UUID,
    status: str,
    per_user_max_active_runs: int = 2,
    spend_capped: bool = False,
) -> tuple[int | None, str | None]:
    """Compute ``(queue_position, queue_wait_reason)`` for a run (concurrency-and-budgets.md §2.4).

    Never stored; returns ``(None, None)`` when not queued.
    """
    if status != "queued":
        return None, None
    if spend_capped:
        return None, "spend_capped"

    user_run_cur = await conn.execute(
        "SELECT count(*)::int AS cnt FROM runs WHERE user_id = %s AND status = 'running'",
        (user_id,),
    )
    user_run_row = await user_run_cur.fetchone()
    user_running = int(user_run_row["cnt"]) if user_run_row is not None else 0
    if user_running >= per_user_max_active_runs:
        return None, "user_cap"

    pos_cur = await conn.execute(
        """
        WITH target AS (
            SELECT queue_ts, id FROM runs WHERE id = %s AND status = 'queued'
        ),
        user_active AS (
            SELECT user_id, count(*)::int AS cnt
            FROM runs
            WHERE status = 'running'
            GROUP BY user_id
        )
        SELECT (count(*)::int + 1) AS position
        FROM runs r
        CROSS JOIN target t
        LEFT JOIN user_active ua ON ua.user_id = r.user_id
        WHERE r.status = 'queued'
          AND r.cancel_requested_at IS NULL
          AND COALESCE(ua.cnt, 0) < %s
          AND (r.queue_ts, r.id) < (t.queue_ts, t.id)
        """,
        (run_id, per_user_max_active_runs),
    )
    pos_row = await pos_cur.fetchone()
    pos = int(pos_row["position"]) if pos_row is not None else 1
    return pos, "global_cap"


async def list_queue_positions(
    conn: AsyncConnection[Any],
    *,
    per_user_max_active_runs: int = 2,
    spend_capped: bool = False,
) -> list[dict[str, Any]]:
    """Compute queue position and wait reason for all currently queued runs."""
    cur = await conn.execute(
        """
        WITH user_active AS (
            SELECT user_id, count(*)::int AS cnt
            FROM runs
            WHERE status = 'running'
            GROUP BY user_id
        )
        SELECT r.id, r.user_id, COALESCE(ua.cnt, 0) AS user_running
        FROM runs r
        LEFT JOIN user_active ua ON ua.user_id = r.user_id
        WHERE r.status = 'queued' AND r.cancel_requested_at IS NULL
        ORDER BY r.queue_ts ASC, r.id ASC
        """
    )
    rows = await cur.fetchall()
    results: list[dict[str, Any]] = []
    eligible_idx = 0
    for row in rows:
        user_running = int(row["user_running"])
        if spend_capped:
            pos: int | None = None
            reason = "spend_capped"
        elif user_running >= per_user_max_active_runs:
            pos = None
            reason = "user_cap"
        else:
            eligible_idx += 1
            pos = eligible_idx
            reason = "global_cap"
        results.append(
            {
                "run_id": row["id"],
                "user_id": row["user_id"],
                "queue_position": pos,
                "queue_wait_reason": reason,
            }
        )
    return results


async def submit_run(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    *,
    request_id: str,
    question: str,
    mode: RunMode,
    interactive: bool,
    chat_id: uuid.UUID | None,
    preset_id: str,
    models: dict[str, Any],
    embedding_model: str,
    cost_cap_usd: Decimal,
    default_daily_quota: int,
    global_daily_cap_usd: Decimal,
    per_user_max_active_runs: int = 2,
    flow_version: int = 1,
) -> tuple[dict[str, Any], bool]:
    """Transition T1: submit a new run or return an idempotent duplicate.

    Returns ``(run_submit_dict, is_created)`` where ``is_created=True`` maps to HTTP 201
    and ``is_created=False`` maps to HTTP 200.
    """
    ctx.require_scope("runs:write")
    req_id = validate_request_id(request_id)
    norm_question = normalize_and_validate_question(question)
    fingerprint = compute_request_fingerprint(
        question=norm_question,
        mode=mode,
        interactive=interactive,
        chat_id=chat_id,
    )

    # Serialize concurrent submissions for the same (user_id, request_id) to guarantee
    # strictly 1x 201 and Nx 200 with zero quota double-charging.
    lock_key = f"submit:{ctx.user_id}:{req_id}"
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (lock_key,))

    flags = await users_repo.get_service_flags(conn)

    # Idempotency check happens BEFORE daily quota / spend cap checks so retries succeed.
    dup_cur = await conn.execute(
        """
        SELECT id, request_id, request_fingerprint, chat_id, chat_ordinal,
               status, phase, queued_reason, mode, interactive, created_at
        FROM runs
        WHERE user_id = %s AND request_id = %s
        """,
        (ctx.user_id, req_id),
    )
    dup = await dup_cur.fetchone()
    if dup is not None:
        stored_fp = bytes(dup["request_fingerprint"])
        if stored_fp != fingerprint:
            raise ConflictError(
                "request_id was already used with different request parameters.",
                code="request_id_conflict",
            )
        q_pos, q_reason = await compute_queue_info(
            conn,
            run_id=dup["id"],
            user_id=ctx.user_id,
            status=str(dup["status"]),
            per_user_max_active_runs=per_user_max_active_runs,
            spend_capped=flags.spend_capped,
        )
        return (
            {
                "run_id": dup["id"],
                "request_id": str(dup["request_id"]),
                "chat_id": dup["chat_id"],
                "chat_ordinal": int(dup["chat_ordinal"]),
                "status": str(dup["status"]),
                "phase": dup["phase"],
                "queued_reason": dup["queued_reason"],
                "queue_position": q_pos,
                "queue_wait_reason": q_reason,
                "mode": str(dup["mode"]),
                "interactive": bool(dup["interactive"]),
                "created_at": dup["created_at"],
                "stream_url": f"/v1/runs/{dup['id']}/events",
            },
            False,
        )

    # Global daily spend cap check (D-67) before consuming daily quota.
    if flags.spend_capped:
        raise ServiceCapacityError(
            "Paused until 00:00 UTC",
            code="service_capacity_reached",
            retry_after_seconds=seconds_until_midnight_utc(),
        )
    await raise_if_daily_spend_capped(conn, global_daily_cap_usd=global_daily_cap_usd)

    # Serialize per-user daily quota check.
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"quota:{ctx.user_id}",),
    )
    user_row = await users_repo.get_user_by_id(conn, ctx.user_id)
    if user_row is None:
        raise NotFoundError("User not found.")
    daily_limit = (
        int(user_row["daily_run_quota"])
        if user_row.get("daily_run_quota") is not None
        else default_daily_quota
    )
    daily_used = await users_repo.count_daily_runs_used(conn, ctx)
    if daily_used >= daily_limit:
        retry_after = seconds_until_midnight_utc()
        raise RateLimitedError(
            "Daily research run quota exceeded. Resets at 00:00 UTC.",
            code="daily_quota_exceeded",
            retry_after_seconds=retry_after,
            details={"daily_runs_used": daily_used, "daily_runs_limit": daily_limit},
        )

    # Validate or create chat atomically (MU-1 + 409 chat_archived).
    if chat_id is not None:
        chat_row = await chats_repo.ensure_chat_active_for_run(conn, ctx, chat_id)
        target_chat_id: uuid.UUID = chat_row["id"]
        ordinal = int(chat_row["next_ordinal"])
        await conn.execute(
            """
            UPDATE chats
            SET next_ordinal = next_ordinal + 1,
                last_run_at = now(),
                updated_at = now()
            WHERE id = %s AND user_id = %s
            """,
            (target_chat_id, ctx.user_id),
        )
    else:
        created_chat = await chats_repo.create_chat(
            conn, ctx, title=_default_chat_title(norm_question)
        )
        target_chat_id = created_chat["id"]
        ordinal = 1
        await conn.execute(
            """
            UPDATE chats
            SET next_ordinal = 2,
                last_run_at = now(),
                updated_at = now()
            WHERE id = %s AND user_id = %s
            """,
            (target_chat_id, ctx.user_id),
        )

    run_id = new_uuid7()
    ins_cur = await conn.execute(
        """
        INSERT INTO runs (
            id, user_id, chat_id, chat_ordinal, request_id, request_fingerprint,
            submitted_via, question, mode, preset_id, models, embedding_model,
            interactive, flow_version, status, phase, queued_reason, queue_ts,
            cost_cap_usd
        )
        VALUES (
            %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s,
            %s, %s, 'queued', NULL, 'new', now(),
            %s
        )
        RETURNING created_at
        """,
        (
            run_id,
            ctx.user_id,
            target_chat_id,
            ordinal,
            req_id,
            fingerprint,
            ctx.auth_via,
            norm_question,
            mode,
            preset_id,
            Jsonb(models),
            embedding_model,
            interactive,
            flow_version,
            cost_cap_usd,
        ),
    )
    ins_row = await ins_cur.fetchone()
    assert ins_row is not None
    created_at: datetime = ins_row["created_at"]

    q_pos, q_reason = await compute_queue_info(
        conn,
        run_id=run_id,
        user_id=ctx.user_id,
        status="queued",
        per_user_max_active_runs=per_user_max_active_runs,
        spend_capped=False,
    )
    headline = events_repo.format_queued_headline(
        "new", queue_position=q_pos, queue_wait_reason=q_reason
    )
    await events_repo.append_event(
        conn,
        run_id,
        event_key="run:queued:0",
        event_type="run.queued",
        visibility="headline",
        phase=None,
        headline=headline,
        payload={
            "queued_reason": "new",
            "queue_position": q_pos,
            "queue_wait_reason": q_reason,
        },
    )
    await events_repo.notify_user_signal(
        conn,
        ctx.user_id,
        "run.status_changed",
        {
            "run_id": str(run_id),
            "chat_id": str(target_chat_id),
            "status": "queued",
            "phase": None,
            "headline": headline,
        },
    )
    await conn.execute("SELECT pg_notify('wk_queue', %s)", (str(run_id),))

    return (
        {
            "run_id": run_id,
            "request_id": req_id,
            "chat_id": target_chat_id,
            "chat_ordinal": ordinal,
            "status": "queued",
            "phase": None,
            "queued_reason": "new",
            "queue_position": q_pos,
            "queue_wait_reason": q_reason,
            "mode": mode,
            "interactive": interactive,
            "created_at": created_at,
            "stream_url": f"/v1/runs/{run_id}/events",
        },
        True,
    )


async def list_runs(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    *,
    chat_id: uuid.UUID | None = None,
    status: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """List runs owned by ``ctx.user_id`` with cursor pagination."""
    ctx.require_scope("runs:read")
    conditions = ["user_id = %s"]
    params: list[Any] = [ctx.user_id]

    if chat_id is not None:
        conditions.append("chat_id = %s")
        params.append(chat_id)
    if status is not None:
        conditions.append("status = %s")
        params.append(status)
    if cursor is not None:
        c_ts, c_id = decode_run_cursor(cursor)
        if chat_id is not None:
            conditions.append("(created_at, id) > (%s, %s)")
        else:
            conditions.append("(created_at, id) < (%s, %s)")
        params.extend([c_ts, c_id])

    order_sql = "chat_ordinal ASC, id ASC" if chat_id is not None else "created_at DESC, id DESC"
    params.append(limit + 1)

    cur = await conn.execute(
        f"""
        SELECT id, request_id, chat_id, chat_ordinal, question, mode, interactive,
               status, phase, queued_reason, end_reason, created_at, started_at, finished_at
        FROM runs
        WHERE {' AND '.join(conditions)}
        ORDER BY {order_sql}
        LIMIT %s
        """,  # noqa: S608
        tuple(params),
    )
    rows = await cur.fetchall()
    has_more = len(rows) > limit
    page = [dict(r) for r in rows[:limit]]
    next_cursor: str | None = None
    if has_more and page:
        last = page[-1]
        next_cursor = encode_run_cursor(last["created_at"], last["id"])
    return page, next_cursor, has_more


async def get_run_owner_and_status(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    run_id: uuid.UUID,
) -> dict[str, Any]:
    """Verify MU-1 ownership and return minimal run metadata for SSE setup."""
    ctx.require_scope("runs:read")
    cur = await conn.execute(
        """
        SELECT id, user_id, chat_id, status, last_event_seq
        FROM runs
        WHERE id = %s AND user_id = %s
        """,
        (run_id, ctx.user_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError("Run not found.")
    return dict(row)


async def get_run_detail(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    run_id: uuid.UUID,
    *,
    include_events: bool = True,
    per_user_max_active_runs: int = 2,
    spend_capped: bool = False,
) -> dict[str, Any]:
    """Return full ``RunDetail`` scoped to ``ctx.user_id`` (MU-1 404)."""
    ctx.require_scope("runs:read")
    cur = await conn.execute(
        """
        SELECT id, request_id, chat_id, chat_ordinal, question, mode, preset_id,
               interactive, status, phase, queued_reason, end_reason, error,
               created_at, started_at, finished_at, active_ms, last_event_seq,
               searches_used, fetches_used, fetch_failures, lookups_used,
               cost_usd, cost_cap_usd
        FROM runs
        WHERE id = %s AND user_id = %s
        """,
        (run_id, ctx.user_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError("Run not found.")

    q_pos, q_reason = await compute_queue_info(
        conn,
        run_id=run_id,
        user_id=ctx.user_id,
        status=str(row["status"]),
        per_user_max_active_runs=per_user_max_active_runs,
        spend_capped=spend_capped,
    )

    clar_cur = await conn.execute(
        """
        SELECT prompt, options, status, requested_at, expires_at, answered_at, answer
        FROM clarifications
        WHERE run_id = %s
        """,
        (run_id,),
    )
    clar_row = await clar_cur.fetchone()

    sq_cur = await conn.execute(
        "SELECT sq_id, text, coverage FROM sub_questions WHERE run_id = %s ORDER BY sq_id ASC",
        (run_id,),
    )
    sub_questions = [dict(r) for r in await sq_cur.fetchall()]

    art_cur = await conn.execute(
        """
        SELECT page_id, title, url, rev_id, array_agg(relation ORDER BY relation) AS relations
        FROM run_articles
        WHERE run_id = %s
        GROUP BY page_id, title, url, rev_id
        ORDER BY min(created_at) ASC
        """,
        (run_id,),
    )
    articles = [dict(r) for r in await art_cur.fetchall()]

    ans_cur = await conn.execute(
        """
        SELECT interpretation, assumptions, other_interpretations, body, gaps, summary,
               validation_report, judge_verdict
        FROM answers
        WHERE run_id = %s
        """,
        (run_id,),
    )
    ans_row = await ans_cur.fetchone()
    answer_obj: dict[str, Any] | None = None
    if ans_row is not None:
        cit_cur = await conn.execute(
            """
            SELECT citation_no, page_id, rev_id, title, url, permalink,
                   section_path, passage_text, evidence_label
            FROM citations
            WHERE run_id = %s
            ORDER BY citation_no ASC
            """,
            (run_id,),
        )
        citations = [dict(r) for r in await cit_cur.fetchall()]
        body = ans_row["body"] if isinstance(ans_row["body"], dict) else {}
        answer_obj = {
            "interpretation": ans_row["interpretation"],
            "assumptions": ans_row["assumptions"] or [],
            "other_interpretations": ans_row["other_interpretations"] or [],
            "sections": body.get("sections", []),
            "citations": citations,
            "gaps": ans_row["gaps"] or [],
            "summary": str(ans_row["summary"]),
        }

    notif_row = await notif_repo.get_notification_for_run(conn, run_id)
    events: list[dict[str, Any]] | None = None
    if include_events:
        events = await events_repo.list_events_for_run(conn, run_id, after_seq=0, limit=1000)

    return {
        "run_id": row["id"],
        "request_id": str(row["request_id"]),
        "chat_id": row["chat_id"],
        "chat_ordinal": int(row["chat_ordinal"]),
        "question": str(row["question"]),
        "mode": str(row["mode"]),
        "preset_id": str(row["preset_id"]),
        "interactive": bool(row["interactive"]),
        "status": str(row["status"]),
        "phase": row["phase"],
        "queued_reason": row["queued_reason"],
        "end_reason": row["end_reason"],
        "queue_position": q_pos,
        "queue_wait_reason": q_reason,
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "active_ms": int(row["active_ms"]),
        "budget": {
            "searches_used": int(row["searches_used"]),
            "searches_max": 3,
            "fetches_used": int(row["fetches_used"]),
            "fetches_max": 3,
            "fetch_failures": int(row["fetch_failures"]),
            "fetch_failures_max": 3,
            "lookups_used": int(row["lookups_used"]),
            "lookups_max": 3,
            "cost_usd": float(row["cost_usd"]),
            "cost_cap_usd": float(row["cost_cap_usd"]),
        },
        "clarification": dict(clar_row) if clar_row is not None else None,
        "sub_questions": sub_questions,
        "articles": articles,
        "answer": answer_obj,
        "notification": notif_row,
        "error": row["error"],
        "last_event_seq": int(row["last_event_seq"]),
        "events": events,
    }


async def list_active_runs_for_user(
    conn: AsyncConnection[Any],
    user_id: uuid.UUID,
    *,
    per_user_max_active_runs: int = 2,
    spend_capped: bool = False,
) -> list[dict[str, Any]]:
    """Return non-terminal runs for ``/v1/stream`` ``hello`` reconciliation."""
    cur = await conn.execute(
        """
        SELECT id, chat_id, status, phase
        FROM runs
        WHERE user_id = %s AND status IN ('queued', 'running', 'awaiting_clarification')
        ORDER BY created_at ASC
        """,
        (user_id,),
    )
    rows = await cur.fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        q_pos, _ = await compute_queue_info(
            conn,
            run_id=r["id"],
            user_id=user_id,
            status=str(r["status"]),
            per_user_max_active_runs=per_user_max_active_runs,
            spend_capped=spend_capped,
        )
        out.append(
            {
                "run_id": str(r["id"]),
                "chat_id": str(r["chat_id"]),
                "status": str(r["status"]),
                "phase": r["phase"],
                "queue_position": q_pos,
            }
        )
    return out


async def admit_next_run(
    conn: AsyncConnection[Any],
    *,
    worker_id: str,
    global_max_active_runs: int = 10,
    per_user_max_active_runs: int = 2,
    lease_seconds: int = 60,
) -> dict[str, Any] | None:
    """Transition T2: atomically admit the oldest eligible queued run under advisory lock 7001."""
    await conn.execute("SELECT pg_advisory_xact_lock(%s)", (ADMISSION_LOCK_KEY,))

    flags = await users_repo.get_service_flags(conn)
    if flags.admission_paused or flags.spend_capped:
        return None

    cnt_cur = await conn.execute(
        "SELECT count(*)::int AS active FROM runs WHERE status = 'running'"
    )
    cnt_row = await cnt_cur.fetchone()
    active_count = int(cnt_row["active"]) if cnt_row is not None else 0
    if active_count >= global_max_active_runs:
        return None

    pick_cur = await conn.execute(
        """
        SELECT r.id
        FROM runs r
        WHERE r.status = 'queued'
          AND r.cancel_requested_at IS NULL
          AND (
              SELECT count(*) FROM runs x
              WHERE x.user_id = r.user_id AND x.status = 'running'
          ) < %s
        ORDER BY r.queue_ts ASC, r.id ASC
        LIMIT 1
        FOR UPDATE OF r SKIP LOCKED
        """,
        (per_user_max_active_runs,),
    )
    picked = await pick_cur.fetchone()
    if picked is None:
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
        (worker_id, lease_seconds, picked["id"]),
    )
    run_row = await upd_cur.fetchone()
    if run_row is None:
        return None

    prev_reason = str(run_row["queued_reason"] or "new")
    await conn.execute("UPDATE runs SET queued_reason = NULL WHERE id = %s", (run_row["id"],))

    attempts = int(run_row["attempts"])
    if prev_reason == "new" and attempts == 1:
        await events_repo.append_event(
            conn,
            run_row["id"],
            event_key="run:started",
            event_type="run.started",
            visibility="headline",
            phase="starting",
            headline="Getting started",
            payload={
                "mode": str(run_row["mode"]),
                "preset_id": str(run_row["preset_id"]),
                "models_summary": run_row["models"] if isinstance(run_row["models"], dict) else {},
                "budget_max": {"searches": 3, "fetches": 3, "fetch_failures": 3},
            },
        )
    else:
        await events_repo.append_event(
            conn,
            run_row["id"],
            event_key=f"run:resumed:{attempts}",
            event_type="run.resumed",
            visibility="headline",
            phase="starting",
            headline="Resuming after an interruption"
            if prev_reason in ("resume_crash", "resume_drain")
            else "Getting started",
            payload={
                "queued_reason": prev_reason,
                "restarted_after_deploy": prev_reason == "resume_drain",
            },
        )

    await events_repo.notify_user_signal(
        conn,
        run_row["user_id"],
        "run.status_changed",
        {
            "run_id": str(run_row["id"]),
            "chat_id": str(run_row["chat_id"]),
            "status": "running",
            "phase": "starting",
            "headline": "Getting started",
        },
    )
    result = dict(run_row)
    result["previous_queued_reason"] = prev_reason
    return result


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
    """Transition T3: pause a running run into ``awaiting_clarification`` and release slot."""
    now = datetime.now(UTC)
    expires_at = now + ttl
    upd_cur = await conn.execute(
        """
        UPDATE runs
        SET status = 'awaiting_clarification',
            phase = NULL,
            active_ms = active_ms + GREATEST(
                0,
                (EXTRACT(EPOCH FROM (now() - COALESCE(segment_started_at, now()))) * 1000)::bigint
            ),
            segment_started_at = NULL,
            lease_owner = NULL,
            lease_expires_at = NULL
        WHERE id = %s AND status = 'running' AND lease_owner = %s
        RETURNING user_id, chat_id
        """,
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
    await events_repo.notify_user_signal(
        conn,
        row["user_id"],
        "run.status_changed",
        {
            "run_id": str(run_id),
            "chat_id": str(row["chat_id"]),
            "status": "awaiting_clarification",
            "phase": None,
            "headline": headline,
        },
    )
    await conn.execute("SELECT pg_notify('wk_queue', %s)", (str(run_id),))
    return True


def _extract_clarification_options(raw_options: Any) -> tuple[list[dict[str, Any]], bool]:
    if isinstance(raw_options, dict):
        items = raw_options.get("items", [])
        allow_free = bool(raw_options.get("allow_free_text", True))
        return list(items) if isinstance(items, list) else [], allow_free
    if isinstance(raw_options, list):
        return raw_options, True
    return [], True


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
    """Transition T4: answer a clarification and re-queue keeping original ``queue_ts`` (D-66).

    Returns ``(response_dict, is_accepted_first)`` (202 on first valid reply, 200 on replay).
    """
    ctx.require_scope("runs:write")
    if (option_id is None) == (free_text is None):
        raise ValidationAppError(
            "Provide exactly one of option_id or free_text.",
            code="validation_error",
        )

    cleaned_free: str | None = None
    if free_text is not None:
        cleaned_free = validate_clarification_free_text(free_text)

    run_cur = await conn.execute(
        """
        SELECT id, user_id, chat_id, status, queued_reason
        FROM runs
        WHERE id = %s AND user_id = %s
        FOR UPDATE
        """,
        (run_id, ctx.user_id),
    )
    run_row = await run_cur.fetchone()
    if run_row is None:
        raise NotFoundError("Run not found.")

    clar_cur = await conn.execute(
        """
        SELECT prompt, options, status, expires_at, answer
        FROM clarifications
        WHERE run_id = %s
        FOR UPDATE
        """,
        (run_id,),
    )
    clar = await clar_cur.fetchone()
    if clar is None:
        raise ConflictError("Run is not awaiting clarification.", code="invalid_state")

    options_list, allow_free_text = _extract_clarification_options(clar["options"])
    reply_payload = (
        {"option_id": option_id} if option_id is not None else {"free_text": cleaned_free}
    )

    if clar["status"] == "answered":
        prev_answer = clar["answer"] if isinstance(clar["answer"], dict) else {}
        same_option = option_id is not None and prev_answer.get("option_id") == option_id
        same_free = cleaned_free is not None and prev_answer.get("free_text") == cleaned_free
        if same_option or same_free:
            q_pos, _ = await compute_queue_info(
                conn,
                run_id=run_id,
                user_id=ctx.user_id,
                status=str(run_row["status"]),
                per_user_max_active_runs=per_user_max_active_runs,
                spend_capped=spend_capped,
            )
            return (
                {
                    "run_id": run_id,
                    "status": str(run_row["status"]),
                    "queued_reason": run_row["queued_reason"],
                    "queue_position": q_pos,
                },
                False,
            )
        raise ConflictError("Clarification was already answered.", code="already_answered")

    if clar["status"] == "expired" or (
        clar["status"] == "open" and clar["expires_at"] <= datetime.now(UTC)
    ):
        raise ConflictError(
            "Clarification window has expired.",
            code="run_expired",
            details={"expired_at": clar["expires_at"].isoformat()},
        )

    if run_row["status"] != "awaiting_clarification" or clar["status"] != "open":
        raise ConflictError("Run is not awaiting clarification.", code="invalid_state")

    selected_label: str | None = None
    if option_id is not None:
        matched = next(
            (o for o in options_list if isinstance(o, dict) and o.get("option_id") == option_id),
            None,
        )
        if matched is None:
            raise ValidationAppError(
                "option_id is not in the offered clarification options.",
                code="validation_error",
                details={"field": "option_id"},
            )
        selected_label = str(matched.get("label", ""))
    elif not allow_free_text:
        raise ValidationAppError(
            "Free-text replies are not enabled for this clarification.",
            code="validation_error",
            details={"field": "free_text"},
        )

    stored_answer = dict(reply_payload)
    if selected_label is not None:
        stored_answer["label"] = selected_label

    await conn.execute(
        """
        UPDATE clarifications
        SET status = 'answered', answered_at = now(), answer = %s
        WHERE run_id = %s AND status = 'open'
        """,
        (Jsonb(stored_answer), run_id),
    )
    # Keep original queue_ts so resumed run is admitted first (D-66).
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
        payload=stored_answer,
    )
    await events_repo.notify_user_signal(
        conn,
        ctx.user_id,
        "run.status_changed",
        {
            "run_id": str(run_id),
            "chat_id": str(run_row["chat_id"]),
            "status": "queued",
            "phase": None,
            "headline": headline,
        },
    )
    await conn.execute("SELECT pg_notify('wk_queue', %s)", (str(run_id),))

    q_pos, _ = await compute_queue_info(
        conn,
        run_id=run_id,
        user_id=ctx.user_id,
        status="queued",
        per_user_max_active_runs=per_user_max_active_runs,
        spend_capped=spend_capped,
    )
    return (
        {
            "run_id": run_id,
            "status": "queued",
            "queued_reason": "resume_clarification",
            "queue_position": q_pos,
        },
        True,
    )


async def delete_checkpoint_thread(conn: AsyncConnection[Any], run_id: uuid.UUID) -> None:
    """Delete LangGraph PostgresSaver rows for a run thread if tables exist."""
    thread_id = str(run_id)
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        await conn.execute(
            f"DELETE FROM {table} WHERE thread_id = %s",  # noqa: S608
            (thread_id,),
        )


async def _commit_cancelled(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    user_id: uuid.UUID,
    chat_id: uuid.UUID,
    end_reason: Literal["user_cancelled", "operator_cancelled"],
    browser_ack_seconds: int = 30,
    delete_cp: bool = False,
) -> tuple[uuid.UUID, str]:
    """Finalize cancellation metadata, notification, and event inside current tx."""
    if delete_cp:
        await delete_checkpoint_thread(conn, run_id)

    notif_id, notif_status = await notif_repo.create_notification_for_terminal_run(
        conn,
        run_id=run_id,
        user_id=user_id,
        run_status="cancelled",
        end_reason=end_reason,
        browser_ack_seconds=browser_ack_seconds,
    )
    headline = events_repo.format_terminal_headline("cancelled", end_reason)
    payload: dict[str, Any] = {"status": "cancelled", "end_reason": end_reason}
    if notif_status != "skipped":
        payload["notification_id"] = str(notif_id)
    await events_repo.append_event(
        conn,
        run_id,
        event_key="run:cancelled",
        event_type="run.cancelled",
        visibility="headline",
        phase=None,
        headline=headline,
        payload=payload,
    )
    await events_repo.notify_user_signal(
        conn,
        user_id,
        "run.status_changed",
        {
            "run_id": str(run_id),
            "chat_id": str(chat_id),
            "status": "cancelled",
            "phase": None,
            "end_reason": end_reason,
            "headline": headline,
        },
    )
    if notif_status == "pending_browser":
        q_cur = await conn.execute("SELECT question FROM runs WHERE id = %s", (run_id,))
        q_row = await q_cur.fetchone()
        await events_repo.notify_user_signal(
            conn,
            user_id,
            "notification.due",
            notif_repo.format_notification_payload(
                notification_id=notif_id,
                run_id=run_id,
                chat_id=chat_id,
                status="cancelled",
                end_reason=end_reason,
                question=str(q_row["question"]) if q_row else "",
            ),
        )
    await conn.execute("SELECT pg_notify('wk_queue', %s)", (str(run_id),))
    return notif_id, notif_status


async def cancel_run(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    run_id: uuid.UUID,
) -> tuple[dict[str, Any], int]:
    """Transitions T8/T9-request/T10a for ``POST /v1/runs/{id}/cancel``.

    Returns ``(response_dict, http_status)`` (200 for immediate/idempotent, 202 for cancelling).
    """
    ctx.require_scope("runs:write")
    cur = await conn.execute(
        """
        SELECT id, user_id, chat_id, status, end_reason
        FROM runs
        WHERE id = %s AND user_id = %s
        FOR UPDATE
        """,
        (run_id, ctx.user_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError("Run not found.")

    status = str(row["status"])
    end_reason = row["end_reason"]

    if status == "cancelled" and end_reason == "user_cancelled":
        return {"run_id": run_id, "status": "cancelled", "end_reason": "user_cancelled"}, 200

    if status in TERMINAL_STATUSES:
        raise ConflictError(
            "Run has already finished.",
            code="already_finished",
            details={"status": status, "end_reason": end_reason},
        )

    if status in ("queued", "awaiting_clarification"):
        if status == "awaiting_clarification":
            await conn.execute(
                """
                UPDATE clarifications
                SET status = 'cancelled'
                WHERE run_id = %s AND status = 'open'
                """,
                (run_id,),
            )
        await conn.execute(
            """
            UPDATE runs
            SET status = 'cancelled',
                end_reason = 'user_cancelled',
                phase = NULL,
                queued_reason = NULL,
                finished_at = now(),
                lease_owner = NULL,
                lease_expires_at = NULL,
                cancel_requested_at = COALESCE(cancel_requested_at, now())
            WHERE id = %s AND status = %s
            """,
            (run_id, status),
        )
        await _commit_cancelled(
            conn,
            run_id=run_id,
            user_id=row["user_id"],
            chat_id=row["chat_id"],
            end_reason="user_cancelled",
            delete_cp=(status == "awaiting_clarification"),
        )
        return {"run_id": run_id, "status": "cancelled", "end_reason": "user_cancelled"}, 200

    # status == 'running': request cooperative cancel (T9)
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


async def finalize_run_cancelled(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    end_reason: Literal["user_cancelled", "operator_cancelled"] = "user_cancelled",
    worker_id: str | None = None,
    browser_ack_seconds: int = 30,
) -> bool:
    """Transition T9: runner or leader moves a running run to ``cancelled``."""
    where = "id = %s AND status = 'running'"
    params: list[Any] = [end_reason, run_id]
    if worker_id is not None:
        where += " AND lease_owner = %s"
        params.append(worker_id)

    cur = await conn.execute(
        f"""
        UPDATE runs
        SET status = 'cancelled',
            end_reason = %s,
            phase = NULL,
            queued_reason = NULL,
            active_ms = active_ms + GREATEST(
                0,
                (EXTRACT(EPOCH FROM (now() - COALESCE(segment_started_at, now()))) * 1000)::bigint
            ),
            segment_started_at = NULL,
            lease_owner = NULL,
            lease_expires_at = NULL,
            finished_at = now()
        WHERE {where}
        RETURNING user_id, chat_id
        """,  # noqa: S608
        tuple(params),
    )
    row = await cur.fetchone()
    if row is None:
        return False
    await _commit_cancelled(
        conn,
        run_id=run_id,
        user_id=row["user_id"],
        chat_id=row["chat_id"],
        end_reason=end_reason,
        browser_ack_seconds=browser_ack_seconds,
    )
    return True


async def complete_run(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    end_reason: Literal[
        "answered", "gaps_reported", "budget_exhausted", "cost_cap", "no_evidence"
    ],
    answer_payload: dict[str, Any],
    validation_report: dict[str, Any] | None = None,
    judge_verdict: dict[str, Any] | None = None,
    claims: list[dict[str, Any]] | None = None,
    citations: list[dict[str, Any]] | None = None,
    worker_id: str | None = None,
    browser_ack_seconds: int = 30,
) -> bool:
    """Transition T6: persist validated answer + notification + ``run.finished``."""
    target_status = "completed" if end_reason == "answered" else "completed_with_gaps"
    where = "id = %s AND status = 'running'"
    params: list[Any] = [target_status, end_reason, run_id]
    if worker_id is not None:
        where += " AND lease_owner = %s"
        params.append(worker_id)

    cur = await conn.execute(
        f"""
        UPDATE runs
        SET status = %s,
            end_reason = %s,
            phase = NULL,
            queued_reason = NULL,
            active_ms = active_ms + GREATEST(
                0,
                (EXTRACT(EPOCH FROM (now() - COALESCE(segment_started_at, now()))) * 1000)::bigint
            ),
            segment_started_at = NULL,
            lease_owner = NULL,
            lease_expires_at = NULL,
            finished_at = now()
        WHERE {where}
        RETURNING user_id, chat_id, question
        """,  # noqa: S608
        tuple(params),
    )
    row = await cur.fetchone()
    if row is None:
        return False

    body_obj = {"sections": answer_payload.get("sections", [])}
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
            answer_payload.get("interpretation"),
            Jsonb(answer_payload.get("assumptions", [])),
            Jsonb(answer_payload.get("other_interpretations", [])),
            Jsonb(body_obj),
            Jsonb(answer_payload.get("gaps", [])),
            str(answer_payload.get("summary", "")),
            Jsonb(validation_report or {}),
            Jsonb(judge_verdict) if judge_verdict is not None else None,
        ),
    )

    for cl in claims or []:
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
                int(cl["claim_no"]),
                cl.get("sub_question_id"),
                str(cl["text"]),
                bool(cl.get("is_key", False)),
                cl.get("support"),
                list(cl.get("citation_nos", [])),
            ),
        )

    for cit in citations or []:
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
                int(cit["citation_no"]),
                int(cit["page_id"]),
                int(cit["rev_id"]),
                str(cit["title"]),
                str(cit["url"]),
                str(cit["permalink"]),
                list(cit.get("section_path", [])),
                str(cit["passage_text"]),
                str(cit["evidence_label"]),
            ),
        )

    notif_id, _ = await notif_repo.create_notification_for_terminal_run(
        conn,
        run_id=run_id,
        user_id=row["user_id"],
        run_status=target_status,
        end_reason=end_reason,
        browser_ack_seconds=browser_ack_seconds,
    )

    await events_repo.append_event(
        conn,
        run_id,
        event_key="answer:ready",
        event_type="answer.ready",
        visibility="headline",
        phase="finalizing",
        headline="Checking final answer",
        payload=answer_payload,
    )
    headline = events_repo.format_terminal_headline(target_status, end_reason)
    await events_repo.append_event(
        conn,
        run_id,
        event_key="run:finished",
        event_type="run.finished",
        visibility="headline",
        phase=None,
        headline=headline,
        payload={
            "status": target_status,
            "end_reason": end_reason,
            "notification_id": str(notif_id),
        },
    )
    await events_repo.notify_user_signal(
        conn,
        row["user_id"],
        "run.status_changed",
        {
            "run_id": str(run_id),
            "chat_id": str(row["chat_id"]),
            "status": target_status,
            "phase": None,
            "end_reason": end_reason,
            "headline": headline,
        },
    )
    await events_repo.notify_user_signal(
        conn,
        row["user_id"],
        "notification.due",
        notif_repo.format_notification_payload(
            notification_id=notif_id,
            run_id=run_id,
            chat_id=row["chat_id"],
            status=target_status,
            end_reason=end_reason,
            question=str(row["question"]),
        ),
    )
    await conn.execute("SELECT pg_notify('wk_queue', %s)", (str(run_id),))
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
    """Transition T7: move a running run to ``failed`` with notification + event."""
    where = "id = %s AND status = 'running'"
    params: list[Any] = [end_reason, Jsonb(error_payload), run_id]
    if worker_id is not None:
        where += " AND lease_owner = %s"
        params.append(worker_id)

    cur = await conn.execute(
        f"""
        UPDATE runs
        SET status = 'failed',
            end_reason = %s,
            error = %s,
            phase = NULL,
            queued_reason = NULL,
            active_ms = active_ms + GREATEST(
                0,
                (EXTRACT(EPOCH FROM (now() - COALESCE(segment_started_at, now()))) * 1000)::bigint
            ),
            segment_started_at = NULL,
            lease_owner = NULL,
            lease_expires_at = NULL,
            finished_at = now()
        WHERE {where}
        RETURNING user_id, chat_id, question
        """,  # noqa: S608
        tuple(params),
    )
    row = await cur.fetchone()
    if row is None:
        return False

    notif_id, _ = await notif_repo.create_notification_for_terminal_run(
        conn,
        run_id=run_id,
        user_id=row["user_id"],
        run_status="failed",
        end_reason=end_reason,
        browser_ack_seconds=browser_ack_seconds,
    )
    headline = events_repo.format_terminal_headline("failed", end_reason)
    await events_repo.append_event(
        conn,
        run_id,
        event_key="run:finished",
        event_type="run.finished",
        visibility="headline",
        phase=None,
        headline=headline,
        payload={
            "status": "failed",
            "end_reason": end_reason,
            "notification_id": str(notif_id),
            "error": error_payload,
        },
    )
    await events_repo.notify_user_signal(
        conn,
        row["user_id"],
        "run.status_changed",
        {
            "run_id": str(run_id),
            "chat_id": str(row["chat_id"]),
            "status": "failed",
            "phase": None,
            "end_reason": end_reason,
            "headline": headline,
        },
    )
    await events_repo.notify_user_signal(
        conn,
        row["user_id"],
        "notification.due",
        notif_repo.format_notification_payload(
            notification_id=notif_id,
            run_id=run_id,
            chat_id=row["chat_id"],
            status="failed",
            end_reason=end_reason,
            question=str(row["question"]),
        ),
    )
    await conn.execute("SELECT pg_notify('wk_queue', %s)", (str(run_id),))
    return True


async def requeue_run_on_drain(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    worker_id: str,
) -> bool:
    """Transition T5b: worker SIGTERM drain returns a running run to ``queued``."""
    cur = await conn.execute(
        """
        UPDATE runs
        SET status = 'queued',
            queued_reason = 'resume_drain',
            phase = NULL,
            active_ms = active_ms + GREATEST(
                0,
                (EXTRACT(EPOCH FROM (now() - COALESCE(segment_started_at, now()))) * 1000)::bigint
            ),
            segment_started_at = NULL,
            lease_owner = NULL,
            lease_expires_at = NULL
        WHERE id = %s AND status = 'running' AND lease_owner = %s
        RETURNING attempts, user_id, chat_id
        """,
        (run_id, worker_id),
    )
    row = await cur.fetchone()
    if row is None:
        return False

    attempt = int(row["attempts"])
    await events_repo.append_event(
        conn,
        run_id,
        event_key=f"run:interrupted:{attempt}",
        event_type="run.interrupted",
        visibility="detail",
        phase=None,
        headline="Resuming after an interruption",
        payload={"reason": "worker_drain", "attempt": attempt},
    )
    await events_repo.notify_user_signal(
        conn,
        row["user_id"],
        "run.status_changed",
        {
            "run_id": str(run_id),
            "chat_id": str(row["chat_id"]),
            "status": "queued",
            "phase": None,
            "headline": "Resuming after an interruption",
        },
    )
    await conn.execute("SELECT pg_notify('wk_queue', %s)", (str(run_id),))
    return True


async def sweep_expired_leases(
    conn: AsyncConnection[Any],
    *,
    max_attempts: int = MAX_RUN_ATTEMPTS,
    browser_ack_seconds: int = 30,
) -> dict[str, int]:
    """Leader 10s sweep: T5a requeue, T9 pending cancel, or T7 crash_loop."""
    cur = await conn.execute(
        """
        SELECT id, user_id, chat_id, attempts, cancel_requested_at
        FROM runs
        WHERE status = 'running' AND lease_expires_at < now()
        ORDER BY lease_expires_at ASC
        FOR UPDATE SKIP LOCKED
        """
    )
    rows = await cur.fetchall()
    counts = {"requeued": 0, "cancelled": 0, "crash_loop": 0}
    for row in rows:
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
        elif attempts >= max_attempts:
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
        else:
            await conn.execute(
                """
                UPDATE runs
                SET status = 'queued',
                    queued_reason = 'resume_crash',
                    phase = NULL,
                    active_ms = active_ms + GREATEST(
                        0,
                        (EXTRACT(EPOCH FROM (
                            now() - COALESCE(segment_started_at, now())
                        )) * 1000)::bigint
                    ),
                    segment_started_at = NULL,
                    lease_owner = NULL,
                    lease_expires_at = NULL
                WHERE id = %s AND status = 'running'
                """,
                (run_id,),
            )
            await events_repo.append_event(
                conn,
                run_id,
                event_key=f"run:interrupted:{attempts}",
                event_type="run.interrupted",
                visibility="detail",
                phase=None,
                headline="Resuming after an interruption",
                payload={"reason": "lease_expired", "attempt": attempts},
            )
            await events_repo.notify_user_signal(
                conn,
                row["user_id"],
                "run.status_changed",
                {
                    "run_id": str(run_id),
                    "chat_id": str(row["chat_id"]),
                    "status": "queued",
                    "phase": None,
                    "headline": "Resuming after an interruption",
                },
            )
            await conn.execute("SELECT pg_notify('wk_queue', %s)", (str(run_id),))
            counts["requeued"] += 1
    return counts


async def sweep_rel5_timeouts(
    conn: AsyncConnection[Any],
    *,
    fast_max_seconds: int = 300,
    detailed_max_seconds: int = 900,
    browser_ack_seconds: int = 30,
) -> int:
    """Leader 10s sweep: enforce REL-5 active-time limits (fast 300s, detailed 900s)."""
    cur = await conn.execute(
        """
        SELECT id, mode
        FROM runs
        WHERE status = 'running'
          AND (
              active_ms + GREATEST(
                  0,
                  (EXTRACT(EPOCH FROM (now() - COALESCE(segment_started_at, now()))) * 1000)::bigint
              )
          ) > (
              CASE mode WHEN 'fast' THEN %s ELSE %s END * 1000
          )
        FOR UPDATE SKIP LOCKED
        """,
        (fast_max_seconds, detailed_max_seconds),
    )
    rows = await cur.fetchall()
    timed_out = 0
    for row in rows:
        limit_s = fast_max_seconds if row["mode"] == "fast" else detailed_max_seconds
        if await fail_run(
            conn,
            run_id=row["id"],
            end_reason="timeout",
            error_payload={
                "code": "timeout",
                "message": f"Run exceeded maximum active time ({limit_s}s).",
                "limit_seconds": limit_s,
            },
            browser_ack_seconds=browser_ack_seconds,
        ):
            timed_out += 1
    return timed_out


async def sweep_clarification_reminders(
    conn: AsyncConnection[Any],
    *,
    reminder_before: timedelta = timedelta(minutes=30),
) -> int:
    """Leader 60s job: browser-only ``clarification.reminder`` signal (D-66)."""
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


async def sweep_expired_clarifications(
    conn: AsyncConnection[Any],
    *,
    browser_ack_seconds: int = 30,
    delete_checkpoint_fn: Callable[[uuid.UUID], Awaitable[None]] | None = None,
) -> int:
    """Leader 60s job: T10b expire open clarifications past ``CLARIFICATION_TTL`` (D-53)."""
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
    expired_count = 0
    for row in rows:
        run_id: uuid.UUID = row["run_id"]
        upd = await conn.execute(
            """
            UPDATE clarifications
            SET status = 'expired'
            WHERE run_id = %s AND status = 'open'
            """,
            (run_id,),
        )
        if upd.rowcount == 0:
            continue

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

        if delete_checkpoint_fn is not None:
            await delete_checkpoint_fn(run_id)
        else:
            await delete_checkpoint_thread(conn, run_id)

        notif_id, _ = await notif_repo.create_notification_for_terminal_run(
            conn,
            run_id=run_id,
            user_id=row["user_id"],
            run_status="cancelled",
            end_reason="inactivity_timeout",
            browser_ack_seconds=browser_ack_seconds,
        )
        headline = events_repo.format_terminal_headline("cancelled", "inactivity_timeout")
        expired_at = datetime.now(UTC)
        await events_repo.append_event(
            conn,
            run_id,
            event_key="run:expired",
            event_type="run.expired",
            visibility="headline",
            phase=None,
            headline=headline,
            payload={
                "status": "cancelled",
                "end_reason": "inactivity_timeout",
                "notification_id": str(notif_id),
                "requested_at": row["requested_at"].isoformat(),
                "expired_at": expired_at.isoformat(),
            },
        )
        await events_repo.notify_user_signal(
            conn,
            row["user_id"],
            "run.status_changed",
            {
                "run_id": str(run_id),
                "chat_id": str(row["chat_id"]),
                "status": "cancelled",
                "phase": None,
                "end_reason": "inactivity_timeout",
                "headline": headline,
            },
        )
        await events_repo.notify_user_signal(
            conn,
            row["user_id"],
            "notification.due",
            notif_repo.format_notification_payload(
                notification_id=notif_id,
                run_id=run_id,
                chat_id=row["chat_id"],
                status="cancelled",
                end_reason="inactivity_timeout",
                question=str(row["question"]),
            ),
        )
        expired_count += 1
    return expired_count
