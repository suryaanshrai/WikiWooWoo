"""Chats repository enforcing MU-1 UserContext isolation and cursor pagination (FR-17)."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import datetime
from typing import Any, Literal

from psycopg import AsyncConnection

from wikiwoowoo.core.errors import BadRequestError, ConflictError, NotFoundError
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext

ChatStatusFilter = Literal["active", "archived", "all"]
ChatStatus = Literal["active", "archived"]

_SUMMARY_SELECT = """
    SELECT
        c.id,
        c.title,
        c.status,
        c.last_run_at,
        c.created_at,
        c.updated_at,
        COALESCE(r.run_count, 0) AS run_count,
        COALESCE(r.active_run_count, 0) AS active_run_count
    FROM chats c
    LEFT JOIN (
        SELECT
            chat_id,
            count(*)::int AS run_count,
            count(*) FILTER (
                WHERE status IN ('queued', 'running', 'awaiting_clarification')
            )::int AS active_run_count
        FROM runs
        GROUP BY chat_id
    ) r ON r.chat_id = c.id
"""


def encode_chat_cursor(sort_ts: datetime, chat_id: uuid.UUID) -> str:
    """Encode an opaque base64url cursor from ``(sort_ts, chat_id)``."""
    raw = json.dumps(
        {"ts": sort_ts.isoformat(), "id": str(chat_id)},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_chat_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Decode a chat pagination cursor or raise BadRequestError('invalid_cursor')."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict) or "ts" not in payload or "id" not in payload:
            raise ValueError("Missing cursor keys")
        ts = datetime.fromisoformat(str(payload["ts"]))
        chat_id = uuid.UUID(str(payload["id"]))
        return ts, chat_id
    except Exception as exc:
        raise BadRequestError("Invalid pagination cursor.", code="invalid_cursor") from exc


async def create_chat(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    *,
    title: str = "New research",
) -> dict[str, Any]:
    """Create a new active chat owned by ``ctx.user_id``."""
    ctx.require_scope("runs:write")
    chat_id = new_uuid7()
    cur = await conn.execute(
        """
        INSERT INTO chats (id, user_id, title, status)
        VALUES (%s, %s, %s, 'active')
        RETURNING id, title, status, last_run_at, created_at, updated_at
        """,
        (chat_id, ctx.user_id, title),
    )
    row = await cur.fetchone()
    assert row is not None
    result: dict[str, Any] = dict(row)
    result["run_count"] = 0
    result["active_run_count"] = 0
    return result


async def list_chats(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    *,
    status: ChatStatusFilter = "active",
    limit: int = 20,
    cursor: str | None = None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Return a page of chats owned by ``ctx.user_id`` ordered by recency."""
    ctx.require_scope("runs:read")
    conditions = ["c.user_id = %s"]
    params: list[Any] = [ctx.user_id]

    if status != "all":
        conditions.append("c.status = %s")
        params.append(status)

    if cursor is not None:
        sort_ts, cursor_id = decode_chat_cursor(cursor)
        conditions.append("(COALESCE(c.last_run_at, c.created_at), c.id) < (%s, %s)")
        params.extend([sort_ts, cursor_id])

    where_sql = " AND ".join(conditions)
    params.append(limit + 1)

    cur = await conn.execute(
        f"""
        {_SUMMARY_SELECT}
        WHERE {where_sql}
        ORDER BY COALESCE(c.last_run_at, c.created_at) DESC, c.id DESC
        LIMIT %s
        """,  # noqa: S608
        tuple(params),
    )
    rows = await cur.fetchall()
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor: str | None = None
    if has_more and page:
        last = page[-1]
        sort_val: datetime = last["last_run_at"] or last["created_at"]
        next_cursor = encode_chat_cursor(sort_val, last["id"])
    return page, next_cursor, has_more


async def get_chat_summary(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    chat_id: uuid.UUID,
) -> dict[str, Any]:
    """Fetch one chat summary scoped to ``ctx.user_id`` (MU-1 404)."""
    ctx.require_scope("runs:read")
    cur = await conn.execute(
        f"""
        {_SUMMARY_SELECT}
        WHERE c.id = %s AND c.user_id = %s
        """,  # noqa: S608
        (chat_id, ctx.user_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError("Chat not found.")
    return dict(row)


async def get_chat_detail(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    chat_id: uuid.UUID,
) -> dict[str, Any]:
    """Fetch chat metadata plus ordered run summaries scoped to ``ctx.user_id``."""
    summary = await get_chat_summary(conn, ctx, chat_id)
    runs_cur = await conn.execute(
        """
        SELECT id, chat_id, chat_ordinal, question, mode, status, phase, end_reason,
               created_at, started_at, finished_at
        FROM runs
        WHERE chat_id = %s AND user_id = %s
        ORDER BY chat_ordinal ASC
        """,
        (chat_id, ctx.user_id),
    )
    summary["runs"] = await runs_cur.fetchall()
    return summary


async def update_chat(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    chat_id: uuid.UUID,
    *,
    title: str | None = None,
    status: ChatStatus | None = None,
) -> dict[str, Any]:
    """Rename or archive/unarchive a chat owned by ``ctx.user_id`` (MU-1 404)."""
    ctx.require_scope("runs:write")
    sets: list[str] = ["updated_at = now()"]
    params: list[Any] = []
    if title is not None:
        sets.append("title = %s")
        params.append(title)
    if status is not None:
        sets.append("status = %s")
        params.append(status)

    params.extend([chat_id, ctx.user_id])
    cur = await conn.execute(
        f"""
        UPDATE chats
        SET {', '.join(sets)}
        WHERE id = %s AND user_id = %s
        RETURNING id
        """,  # noqa: S608
        tuple(params),
    )
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError("Chat not found.")
    return await get_chat_summary(conn, ctx, chat_id)


async def ensure_chat_active_for_run(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    chat_id: uuid.UUID,
) -> dict[str, Any]:
    """Validate that a chat exists, belongs to ``ctx.user_id``, and is active (409 if archived)."""
    ctx.require_scope("runs:write")
    cur = await conn.execute(
        """
        SELECT id, title, status, next_ordinal
        FROM chats
        WHERE id = %s AND user_id = %s
        FOR UPDATE
        """,
        (chat_id, ctx.user_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError("Chat not found.")
    if row["status"] == "archived":
        raise ConflictError(
            "Cannot submit a run to an archived chat.",
            code="chat_archived",
        )
    return dict(row)
