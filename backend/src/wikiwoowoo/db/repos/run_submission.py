"""Accept a new run: validate it, honour retries of the same request, check limits, queue it."""

from __future__ import annotations

import re
import uuid
from decimal import Decimal
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from wikiwoowoo.core.clock import seconds_until_midnight_utc
from wikiwoowoo.core.errors import (
    ConflictError,
    NotFoundError,
    RateLimitedError,
    ServiceCapacityError,
    ValidationAppError,
)
from wikiwoowoo.core.ids import compute_request_fingerprint, new_uuid7
from wikiwoowoo.core.text import clean_user_text, one_line
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import chats as chats_repo
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import users as users_repo
from wikiwoowoo.db.repos.llm_costs import raise_if_daily_spend_capped
from wikiwoowoo.db.repos.run_queue import compute_queue_info
from wikiwoowoo.db.repos.service_flags import get_service_flags

_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_FLOW_VERSION = 1
MAX_QUESTION_CHARS = 4000

RunMode = Literal["fast", "detailed"]


def validate_request_id(request_id: str) -> str:
    if not _REQUEST_ID_RE.fullmatch(request_id):
        raise ValidationAppError(
            "request_id must be 1..128 characters matching ^[A-Za-z0-9._:-]+$.",
            code="validation_error",
            details={"field": "request_id"},
        )
    return request_id


def normalize_and_validate_question(question: str) -> str:
    normalized = clean_user_text(question)
    if not 3 <= len(normalized) <= MAX_QUESTION_CHARS:
        raise ValidationAppError(
            f"The question must have between 3 and {MAX_QUESTION_CHARS} characters.",
            code="validation_error",
            details={"field": "question"},
        )
    return normalized


def _default_chat_title(question: str) -> str:
    title = one_line(question)
    return title if len(title) <= 80 else title[:77].rstrip() + "..."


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
) -> tuple[dict[str, Any], bool]:
    """Queue a new run; returns ``(run, created)``.

    Sending the same ``request_id`` again returns the first run, even when a limit is reached.
    """
    ctx.require_scope("runs:write")
    validate_request_id(request_id)
    question = normalize_and_validate_question(question)
    fingerprint = compute_request_fingerprint(
        question=question,
        mode=mode,
        interactive=interactive,
        chat_id=chat_id,
    )

    # Two copies of one request sent at the same time must create one run, not two.
    await _lock_until_commit(conn, f"submit:{ctx.user_id}:{request_id}")
    flags = await get_service_flags(conn)

    async def response(run: dict[str, Any], *, spend_capped: bool) -> dict[str, Any]:
        queue_position, queue_wait_reason = await compute_queue_info(
            conn,
            run_id=run["run_id"],
            status=run["status"],
            per_user_max_active_runs=per_user_max_active_runs,
            spend_capped=spend_capped,
        )
        return {
            **run,
            "queue_position": queue_position,
            "queue_wait_reason": queue_wait_reason,
            "stream_url": f"/v1/runs/{run['run_id']}/events",
        }

    earlier = await _find_run_by_request_id(conn, ctx, request_id)
    if earlier is not None:
        if earlier.pop("request_fingerprint") != fingerprint:
            raise ConflictError(
                "request_id was already used with different request parameters.",
                code="request_id_conflict",
            )
        return await response(earlier, spend_capped=flags.spend_capped), False

    if flags.spend_capped:
        raise ServiceCapacityError(
            "Paused until 00:00 UTC",
            code="service_capacity_reached",
            retry_after_seconds=seconds_until_midnight_utc(),
        )
    await raise_if_daily_spend_capped(conn, global_daily_cap_usd=global_daily_cap_usd)
    await _check_daily_quota(conn, ctx, default_daily_quota)
    chat_id, chat_ordinal = await _take_chat_ordinal(conn, ctx, chat_id, question)

    insert_cur = await conn.execute(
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
        RETURNING id AS run_id, request_id, chat_id, chat_ordinal, status, phase,
                  queued_reason, mode, interactive, created_at
        """,
        (
            new_uuid7(),
            ctx.user_id,
            chat_id,
            chat_ordinal,
            request_id,
            fingerprint,
            ctx.auth_via,
            question,
            mode,
            preset_id,
            Jsonb(models),
            embedding_model,
            interactive,
            _FLOW_VERSION,
            cost_cap_usd,
        ),
    )
    inserted = await insert_cur.fetchone()
    assert inserted is not None
    run = await response(inserted, spend_capped=False)
    await _announce_queued(conn, ctx, run)
    return run, True


async def _lock_until_commit(conn: AsyncConnection[Any], key: str) -> None:
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))


async def _find_run_by_request_id(
    conn: AsyncConnection[Any], ctx: UserContext, request_id: str
) -> dict[str, Any] | None:
    cur = await conn.execute(
        """
        SELECT id AS run_id, request_id, request_fingerprint, chat_id, chat_ordinal,
               status, phase, queued_reason, mode, interactive, created_at
        FROM runs
        WHERE user_id = %s AND request_id = %s
        """,
        (ctx.user_id, request_id),
    )
    return await cur.fetchone()


async def _check_daily_quota(
    conn: AsyncConnection[Any], ctx: UserContext, default_daily_quota: int
) -> None:
    # Two different requests sent at the same time must not both take the last run of the day.
    await _lock_until_commit(conn, f"quota:{ctx.user_id}")
    user = await users_repo.get_user_by_id(conn, ctx.user_id)
    if user is None:
        raise NotFoundError("User not found.")
    limit = users_repo.daily_run_limit(user, default_daily_quota)
    used = await users_repo.count_daily_runs_used(conn, ctx)
    if used >= limit:
        raise RateLimitedError(
            "Daily research run quota exceeded. Resets at 00:00 UTC.",
            code="daily_quota_exceeded",
            retry_after_seconds=seconds_until_midnight_utc(),
            details={"daily_runs_used": used, "daily_runs_limit": limit},
        )


async def _take_chat_ordinal(
    conn: AsyncConnection[Any], ctx: UserContext, chat_id: uuid.UUID | None, question: str
) -> tuple[uuid.UUID, int]:
    """Return the chat of the new run, created if needed, and the run's place in it."""
    if chat_id is None:
        chat = await chats_repo.create_chat(conn, ctx, title=_default_chat_title(question))
        chat_id = chat["id"]
    else:
        await chats_repo.ensure_chat_active_for_run(conn, ctx, chat_id)
    cur = await conn.execute(
        """
        UPDATE chats
        SET next_ordinal = next_ordinal + 1,
            last_run_at = now(),
            updated_at = now()
        WHERE id = %s AND user_id = %s
        RETURNING id, next_ordinal - 1 AS ordinal
        """,
        (chat_id, ctx.user_id),
    )
    row = await cur.fetchone()
    assert row is not None
    return row["id"], row["ordinal"]


async def _announce_queued(
    conn: AsyncConnection[Any], ctx: UserContext, run: dict[str, Any]
) -> None:
    headline = events_repo.format_queued_headline(
        "new",
        queue_position=run["queue_position"],
        queue_wait_reason=run["queue_wait_reason"],
    )
    await events_repo.append_event(
        conn,
        run["run_id"],
        event_key="run:queued:0",
        event_type="run.queued",
        visibility="headline",
        phase=None,
        headline=headline,
        payload={
            "queued_reason": "new",
            "queue_position": run["queue_position"],
            "queue_wait_reason": run["queue_wait_reason"],
        },
    )
    await events_repo.signal_run_status(
        conn,
        user_id=ctx.user_id,
        run_id=run["run_id"],
        chat_id=run["chat_id"],
        status="queued",
        headline=headline,
    )
    await events_repo.wake_workers(conn, run["run_id"])
