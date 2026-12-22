"""Queries for the research map: a user's answered questions, the articles cited and the topics."""

from __future__ import annotations

import uuid
from typing import Any

from psycopg import AsyncConnection

from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import chats as chats_repo

MAX_QUESTIONS = 50


async def get_research_map(
    conn: AsyncConnection[Any], ctx: UserContext, chat_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Return the newest answered questions of one chat, or of all chats, with what they cite."""
    ctx.require_scope("runs:read")
    chat = await chats_repo.get_chat_summary(conn, ctx, chat_id) if chat_id else None

    cur = await conn.execute(
        """
        SELECT r.id AS run_id, r.chat_id, r.question, r.status, r.created_at, a.summary,
               count(*) OVER ()::int AS total
        FROM runs r
        JOIN answers a ON a.run_id = r.id
        WHERE r.user_id = %(user_id)s
          AND (%(chat_id)s::uuid IS NULL OR r.chat_id = %(chat_id)s)
        ORDER BY r.created_at DESC, r.id DESC
        LIMIT %(limit)s
        """,
        {"user_id": ctx.user_id, "chat_id": chat_id, "limit": MAX_QUESTIONS},
    )
    questions = {
        row["run_id"]: {**row, "page_ids": [], "topic_ids": [], "claims": []}
        for row in await cur.fetchall()
    }
    run_ids = list(questions)

    # A page keeps the title of the newest revision that was cited.
    cur = await conn.execute(
        """
        SELECT run_id, citation_no, page_id, title, split_part(url, '#', 1) AS url
        FROM citations
        WHERE run_id = ANY(%s)
        ORDER BY rev_id, run_id, citation_no
        """,
        (run_ids,),
    )
    articles: dict[int, dict[str, Any]] = {}
    cited_page: dict[tuple[uuid.UUID, int], int] = {}
    for row in await cur.fetchall():
        page_id = row["page_id"]
        articles[page_id] = {"page_id": page_id, "title": row["title"], "url": row["url"]}
        cited_page[row["run_id"], row["citation_no"]] = page_id
        page_ids = questions[row["run_id"]]["page_ids"]
        if page_id not in page_ids:
            page_ids.append(page_id)

    cur = await conn.execute(
        """
        SELECT run_id, claim_no, text, citation_nos
        FROM answer_claims
        WHERE run_id = ANY(%s) AND is_key
        ORDER BY run_id, claim_no
        """,
        (run_ids,),
    )
    for row in await cur.fetchall():
        pages = [cited_page[row["run_id"], number] for number in row["citation_nos"]]
        questions[row["run_id"]]["claims"].append(
            {"text": row["text"], "page_ids": list(dict.fromkeys(pages))}
        )

    cur = await conn.execute(
        """
        SELECT rt.run_id, t.id, t.label
        FROM run_topics rt
        JOIN topics t ON t.id = rt.topic_id
        WHERE rt.run_id = ANY(%s)
        ORDER BY t.label, t.id
        """,
        (run_ids,),
    )
    topics: dict[uuid.UUID, dict[str, Any]] = {}
    for row in await cur.fetchall():
        topics[row["id"]] = {"id": row["id"], "label": row["label"]}
        questions[row["run_id"]]["topic_ids"].append(row["id"])

    return {
        "chat_title": chat["title"] if chat else None,
        "questions": list(questions.values()),
        "articles": list(articles.values()),
        "topics": list(topics.values()),
        "total_questions": next((q["total"] for q in questions.values()), 0),
    }
