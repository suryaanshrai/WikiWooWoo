"""The written overview of a research map: one per chat and one for all chats of a user."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from wikiwoowoo.core.errors import ConflictError
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import chats as chats_repo
from wikiwoowoo.db.repos.llm_costs import reserve_daily_spend, settle_daily_spend

MIN_QUESTIONS = 2
# Longer than a model call can take, so whoever was writing is gone.
INTERRUPTED_AFTER_SECONDS = 600

_ANSWERS_SQL = """
    FROM answers a
    JOIN runs r ON r.id = a.run_id
    WHERE r.user_id = %(user_id)s
      AND (%(chat_id)s::uuid IS NULL OR r.chat_id = %(chat_id)s)
"""


async def get_overview(
    conn: AsyncConnection[Any], ctx: UserContext, chat_id: uuid.UUID | None
) -> dict[str, Any]:
    ctx.require_scope("runs:read")
    if chat_id:
        await chats_repo.get_chat_summary(conn, ctx, chat_id)
    cur = await conn.execute(
        f"""
        SELECT status, error, content, covers_until,
               EXISTS (SELECT 1 {_ANSWERS_SQL} AND a.created_at > covers_until) AS outdated
        FROM map_overviews
        WHERE user_id = %(user_id)s AND chat_id IS NOT DISTINCT FROM %(chat_id)s
        """,  # noqa: S608
        {"user_id": ctx.user_id, "chat_id": chat_id},
    )
    return await cur.fetchone() or {"status": "none"}


async def request_overview(
    conn: AsyncConnection[Any], ctx: UserContext, chat_id: uuid.UUID | None
) -> None:
    """Ask the worker for a new overview; the old text stays until the new one is ready."""
    ctx.require_scope("runs:write")
    params = {"id": new_uuid7(), "user_id": ctx.user_id, "chat_id": chat_id}
    cur = await conn.execute(f"SELECT count(*) AS total {_ANSWERS_SQL}", params)  # noqa: S608
    row = await cur.fetchone()
    assert row is not None
    if row["total"] < MIN_QUESTIONS:
        raise ConflictError(
            f"An overview needs at least {MIN_QUESTIONS} answered questions.",
            code="too_little_research",
        )
    # A second click finds the first request still open and changes nothing.
    await conn.execute(
        """
        INSERT INTO map_overviews (id, user_id, chat_id, status)
        VALUES (%(id)s, %(user_id)s, %(chat_id)s, 'queued')
        ON CONFLICT (user_id, chat_id) DO UPDATE
            SET status = 'queued', error = NULL, requested_at = now()
            WHERE map_overviews.status IN ('ready', 'failed')
        """,
        params,
    )


async def start_next(
    conn: AsyncConnection[Any], *, reserved_usd: Decimal, global_daily_cap_usd: Decimal
) -> dict[str, Any] | None:
    """Take the oldest request and reserve the money for it."""
    cur = await conn.execute(
        """
        UPDATE map_overviews
        SET status = 'writing', started_at = now(), reserved_usd = %s
        WHERE id = (
            SELECT id FROM map_overviews
            WHERE status = 'queued'
            ORDER BY requested_at
            LIMIT 1
            FOR UPDATE SKIP LOCKED
        ) AND status = 'queued'
        RETURNING id, user_id, chat_id, started_at, reserved_usd
        """,
        (reserved_usd,),
    )
    job = await cur.fetchone()
    if job is not None:
        await reserve_daily_spend(conn, reserved_usd, global_daily_cap_usd=global_daily_cap_usd)
    return job


async def refuse_queued(conn: AsyncConnection[Any]) -> None:
    """The daily budget is used up: tell everyone who is waiting."""
    await conn.execute(
        "UPDATE map_overviews SET status = 'failed', error = 'spend_capped' WHERE status = 'queued'"
    )


async def finish(
    conn: AsyncConnection[Any],
    job: dict[str, Any],
    *,
    content: dict[str, Any] | None,
    cost_usd: Decimal,
    model: str | None,
    global_daily_cap_usd: Decimal,
) -> None:
    """Save the text, or mark the overview as failed when there is none, and book the cost."""
    status: Literal["ready", "failed"] = "failed" if content is None else "ready"
    cur = await conn.execute(
        """
        UPDATE map_overviews
        SET status = %(status)s,
            error = CASE WHEN %(status)s = 'failed' THEN 'failed' END,
            content = COALESCE(%(content)s, content),
            covers_until = CASE WHEN %(status)s = 'ready' THEN started_at ELSE covers_until END,
            cost_usd = cost_usd + %(cost_usd)s,
            model = COALESCE(%(model)s, model)
        WHERE id = %(id)s AND status = 'writing' AND started_at = %(started_at)s
        """,
        {
            "id": job["id"],
            "started_at": job["started_at"],
            "status": status,
            "content": None if content is None else Jsonb(content),
            "cost_usd": cost_usd,
            "model": model,
        },
    )
    if cur.rowcount:
        await settle_daily_spend(
            conn,
            job["started_at"],
            reserved_usd=job["reserved_usd"],
            actual_usd=cost_usd,
            global_daily_cap_usd=global_daily_cap_usd,
        )


async def fail_interrupted(conn: AsyncConnection[Any], *, global_daily_cap_usd: Decimal) -> None:
    """Close overviews whose worker died while writing."""
    cur = await conn.execute(
        """
        SELECT id, started_at, reserved_usd FROM map_overviews
        WHERE status = 'writing' AND started_at < now() - make_interval(secs => %s)
        FOR UPDATE SKIP LOCKED
        """,
        (INTERRUPTED_AFTER_SECONDS,),
    )
    for job in await cur.fetchall():
        await finish(
            conn,
            job,
            content=None,
            cost_usd=job["reserved_usd"] / 2,  # The call may have been billed.
            model=None,
            global_daily_cap_usd=global_daily_cap_usd,
        )
