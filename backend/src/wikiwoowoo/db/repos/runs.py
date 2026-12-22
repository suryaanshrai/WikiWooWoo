"""Read queries for runs."""

from __future__ import annotations

import uuid
from typing import Any

from psycopg import AsyncConnection

from wikiwoowoo.core.errors import NotFoundError
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.cursor import decode_cursor, encode_cursor
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import notifications as notif_repo
from wikiwoowoo.db.repos.run_queue import compute_queue_info
from wikiwoowoo.db.repos.tool_budget import (
    MAX_FAILED_FETCHES_PER_RUN,
    MAX_FETCHES_PER_RUN,
    MAX_LOOKUPS_PER_RUN,
    MAX_SEARCHES_PER_RUN,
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
    ctx.require_scope("runs:read")
    oldest_first = chat_id is not None
    conditions = ["user_id = %s"]
    params: list[Any] = [ctx.user_id]

    if chat_id is not None:
        conditions.append("chat_id = %s")
        params.append(chat_id)
    if status is not None:
        conditions.append("status = %s")
        params.append(status)
    if cursor is not None:
        sort_time, last_id = decode_cursor(cursor)
        comparison = ">" if oldest_first else "<"
        conditions.append(f"(created_at, id) {comparison} (%s, %s)")
        params.extend([sort_time, last_id])

    order_sql = "chat_ordinal ASC, id ASC" if oldest_first else "created_at DESC, id DESC"
    params.append(limit + 1)

    cur = await conn.execute(
        f"""
        SELECT id, request_id, chat_id, chat_ordinal, question, mode, interactive,
               status, phase, queued_reason, end_reason, created_at, started_at, finished_at
        FROM runs
        WHERE {" AND ".join(conditions)}
        ORDER BY {order_sql}
        LIMIT %s
        """,  # noqa: S608
        tuple(params),
    )
    rows = await cur.fetchall()
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor: str | None = None
    if has_more:
        last = page[-1]
        next_cursor = encode_cursor(last["created_at"], last["id"])
    return page, next_cursor, has_more


async def ensure_run_owned(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    run_id: uuid.UUID,
) -> None:
    """Raise 404 unless the run belongs to the user."""
    ctx.require_scope("runs:read")
    cur = await conn.execute(
        "SELECT 1 FROM runs WHERE id = %s AND user_id = %s", (run_id, ctx.user_id)
    )
    if await cur.fetchone() is None:
        raise NotFoundError("Run not found.")


async def get_run_detail(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    run_id: uuid.UUID,
    *,
    include_events: bool = True,
    per_user_max_active_runs: int = 2,
) -> dict[str, Any]:
    """Return a run with its budget, clarification, articles, answer and notification."""
    ctx.require_scope("runs:read")
    cur = await conn.execute(
        """
        SELECT id AS run_id, request_id, chat_id, chat_ordinal, question, mode, preset_id,
               interactive, status, phase, queued_reason, end_reason, error,
               created_at, started_at, finished_at, active_ms, last_event_seq,
               searches_used, fetches_used, fetch_failures, lookups_used,
               cost_usd, cost_cap_usd
        FROM runs
        WHERE id = %s AND user_id = %s
        """,
        (run_id, ctx.user_id),
    )
    run = await cur.fetchone()
    if run is None:
        raise NotFoundError("Run not found.")

    budget = {
        "searches_used": run.pop("searches_used"),
        "searches_max": MAX_SEARCHES_PER_RUN,
        "fetches_used": run.pop("fetches_used"),
        "fetches_max": MAX_FETCHES_PER_RUN,
        "fetch_failures": run.pop("fetch_failures"),
        "fetch_failures_max": MAX_FAILED_FETCHES_PER_RUN,
        "lookups_used": run.pop("lookups_used"),
        "lookups_max": MAX_LOOKUPS_PER_RUN,
        "cost_usd": float(run.pop("cost_usd")),
        "cost_cap_usd": float(run.pop("cost_cap_usd")),
    }
    queue_position, queue_wait_reason = await compute_queue_info(
        conn,
        run_id=run_id,
        status=run["status"],
        per_user_max_active_runs=per_user_max_active_runs,
    )
    events = None
    if include_events:
        events = await events_repo.list_events_for_run(conn, run_id, after_seq=0, limit=1000)
    return {
        **run,
        "queue_position": queue_position,
        "queue_wait_reason": queue_wait_reason,
        "budget": budget,
        "clarification": await _get_clarification(conn, run_id),
        "sub_questions": await _list_sub_questions(conn, run_id),
        "articles": await _list_articles(conn, run_id),
        "answer": await _get_answer(conn, run_id),
        "notification": await notif_repo.get_notification_for_run(conn, run_id),
        "events": events,
    }


async def _get_clarification(
    conn: AsyncConnection[Any], run_id: uuid.UUID
) -> dict[str, Any] | None:
    cur = await conn.execute(
        """
        SELECT prompt, options, status, requested_at, expires_at, answered_at, answer
        FROM clarifications
        WHERE run_id = %s
        """,
        (run_id,),
    )
    return await cur.fetchone()


async def _list_sub_questions(
    conn: AsyncConnection[Any], run_id: uuid.UUID
) -> list[dict[str, Any]]:
    cur = await conn.execute(
        "SELECT sq_id, text, coverage FROM sub_questions WHERE run_id = %s ORDER BY sq_id ASC",
        (run_id,),
    )
    return await cur.fetchall()


async def _list_articles(conn: AsyncConnection[Any], run_id: uuid.UUID) -> list[dict[str, Any]]:
    cur = await conn.execute(
        """
        SELECT page_id, title, url, rev_id, array_agg(relation ORDER BY relation) AS relations
        FROM run_articles
        WHERE run_id = %s
        GROUP BY page_id, title, url, rev_id
        ORDER BY min(created_at) ASC, page_id ASC
        """,
        (run_id,),
    )
    return await cur.fetchall()


async def _get_answer(conn: AsyncConnection[Any], run_id: uuid.UUID) -> dict[str, Any] | None:
    answer_cur = await conn.execute(
        """
        SELECT interpretation, assumptions, other_interpretations, body, gaps, summary
        FROM answers
        WHERE run_id = %s
        """,
        (run_id,),
    )
    answer = await answer_cur.fetchone()
    if answer is None:
        return None
    citations_cur = await conn.execute(
        """
        SELECT c.citation_no, c.page_id, c.rev_id, c.title, c.url, c.permalink,
               c.section_path, c.passage_text, c.evidence_label, a.picture
        FROM citations c
        LEFT JOIN articles a ON a.page_id = c.page_id
        WHERE c.run_id = %s
        ORDER BY c.citation_no ASC
        """,
        (run_id,),
    )
    return {
        "interpretation": answer["interpretation"],
        "assumptions": answer["assumptions"] or [],
        "other_interpretations": answer["other_interpretations"] or [],
        "sections": answer["body"].get("sections", []),
        "citations": await citations_cur.fetchall(),
        "gaps": answer["gaps"] or [],
        "summary": answer["summary"],
    }


async def list_earlier_answers(
    conn: AsyncConnection[Any], run_id: uuid.UUID, *, limit: int
) -> list[dict[str, Any]]:
    """The answered questions before this run in the same chat, newest first."""
    cur = await conn.execute(
        """
        SELECT r.question, a.summary, a.body, a.gaps
        FROM runs this
        JOIN runs r ON r.chat_id = this.chat_id AND r.user_id = this.user_id
                   AND r.chat_ordinal < this.chat_ordinal
        JOIN answers a ON a.run_id = r.id
        WHERE this.id = %s
        ORDER BY r.chat_ordinal DESC
        LIMIT %s
        """,
        (run_id, limit),
    )
    return await cur.fetchall()


async def list_active_runs_for_user(
    conn: AsyncConnection[Any],
    user_id: uuid.UUID,
    *,
    per_user_max_active_runs: int = 2,
) -> list[dict[str, Any]]:
    """List the runs that are not finished yet, oldest first."""
    cur = await conn.execute(
        """
        SELECT id, chat_id, status, phase
        FROM runs
        WHERE user_id = %s AND status IN ('queued', 'running', 'awaiting_clarification')
        ORDER BY created_at ASC
        """,
        (user_id,),
    )
    active_runs: list[dict[str, Any]] = []
    for run in await cur.fetchall():
        queue_position, _ = await compute_queue_info(
            conn,
            run_id=run["id"],
            status=run["status"],
            per_user_max_active_runs=per_user_max_active_runs,
        )
        active_runs.append(
            {
                "run_id": str(run["id"]),
                "chat_id": str(run["chat_id"]),
                "status": run["status"],
                "phase": run["phase"],
                "queue_position": queue_position,
            }
        )
    return active_runs
