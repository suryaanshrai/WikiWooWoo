"""Queries for the research map: a user's answered questions, the articles cited and the topics."""

from __future__ import annotations

import uuid
from collections import Counter
from typing import Any

from psycopg import AsyncConnection

from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import chats as chats_repo

MAX_QUESTIONS = 50
# Cosine similarity from which two answers count as related. Passages on different subjects stay
# far below it, passages on one subject are above it.
RELATED_FROM = 0.6
MAX_RELATIONS_PER_QUESTION = 3


async def get_research_map(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    chat_id: uuid.UUID | None = None,
    only: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    """Return the newest answered questions with what they cite.

    Without a chat they come from all chats; ``only`` limits them to these run ids.
    """
    ctx.require_scope("runs:read")
    chat = await chats_repo.get_chat_summary(conn, ctx, chat_id) if chat_id else None

    cur = await conn.execute(
        """
        SELECT r.id AS run_id, r.chat_id, c.title AS chat_title, r.question, r.status,
               r.created_at, a.summary, a.gaps,
               count(*) OVER ()::int AS total,
               row_number() OVER (ORDER BY r.created_at, r.id)::int AS number
        FROM runs r
        JOIN answers a ON a.run_id = r.id
        JOIN chats c ON c.id = r.chat_id
        WHERE r.user_id = %(user_id)s
          AND (%(chat_id)s::uuid IS NULL OR r.chat_id = %(chat_id)s)
          AND (%(only)s::uuid[] IS NULL OR r.id = ANY(%(only)s))
        ORDER BY r.created_at DESC, r.id DESC
        LIMIT %(limit)s
        """,
        {"user_id": ctx.user_id, "chat_id": chat_id, "only": only, "limit": MAX_QUESTIONS},
    )
    questions = {
        row["run_id"]: {
            **row,
            "gaps": [gap["detail"] for gap in row["gaps"]],
            "page_ids": [],
            "topic_ids": [],
            "claims": [],
        }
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

    scores = await _similarities(conn, run_ids)
    return {
        "chat_title": chat["title"] if chat else None,
        "chat_archived": chat is not None and chat["status"] == "archived",
        "questions": list(questions.values()),
        "articles": list(articles.values()),
        "topics": list(topics.values()),
        "similar": [
            {"run_ids": pair, "score": score}
            for pair, score in scores.items()
            if score >= RELATED_FROM
        ],
        "relations": _strongest_relations(scores, questions),
        "groups": [
            {"label": _group_label(group, questions, articles, topics), "run_ids": group}
            for group in _group_related(run_ids[::-1], scores)
        ],
        "total_questions": next((q["total"] for q in questions.values()), 0),
    }


type Pair = tuple[uuid.UUID, uuid.UUID]


async def _similarities(conn: AsyncConnection[Any], run_ids: list[uuid.UUID]) -> dict[Pair, float]:
    """How close in content the cited passages of each two answers are; the smaller id first."""
    cur = await conn.execute(
        """
        SELECT a.run_id AS first, b.run_id AS second,
               round((1 - (a.embedding <=> b.embedding))::numeric, 2)::float AS score
        FROM answers a
        JOIN answers b ON b.run_id > a.run_id
        JOIN runs ra ON ra.id = a.run_id
        JOIN runs rb ON rb.id = b.run_id
        WHERE a.run_id = ANY(%(run_ids)s) AND b.run_id = ANY(%(run_ids)s)
          AND a.embedding IS NOT NULL AND b.embedding IS NOT NULL
          AND ra.embedding_model = rb.embedding_model
        ORDER BY score DESC, first, second
        """,
        {"run_ids": run_ids},
    )
    return {(row["first"], row["second"]): row["score"] for row in await cur.fetchall()}


def _strongest_relations(
    scores: dict[Pair, float], questions: dict[uuid.UUID, dict[str, Any]]
) -> list[dict[str, Any]]:
    """The best pairs first; a pair with a common article is already linked on the map."""
    relations = []
    used: Counter[uuid.UUID] = Counter()
    for (first, second), score in scores.items():
        if score < RELATED_FROM:
            break
        if set(questions[first]["page_ids"]) & set(questions[second]["page_ids"]):
            continue
        if max(used[first], used[second]) < MAX_RELATIONS_PER_QUESTION:
            used.update((first, second))
            relations.append({"run_ids": (first, second), "score": score})
    return relations


def _group_related(run_ids: list[uuid.UUID], scores: dict[Pair, float]) -> list[list[uuid.UUID]]:
    """Put each question into the group it is closest to on average, or start a new group."""

    def closeness(run_id: uuid.UUID, group: list[uuid.UUID]) -> float:
        pairs = [(min(run_id, other), max(run_id, other)) for other in group]
        return sum(scores.get(pair, 0.0) for pair in pairs) / len(pairs)

    groups: list[list[uuid.UUID]] = []
    for run_id in run_ids:
        best = max(groups, key=lambda group: closeness(run_id, group), default=None)
        if best is not None and closeness(run_id, best) >= RELATED_FROM:
            best.append(run_id)
        else:
            groups.append([run_id])
    return [group for group in groups if len(group) > 1]


def _group_label(
    group: list[uuid.UUID],
    questions: dict[uuid.UUID, dict[str, Any]],
    articles: dict[int, dict[str, Any]],
    topics: dict[uuid.UUID, dict[str, Any]],
) -> str:
    """Name a group after the topic or the article that most of its questions share."""
    topic_counts = Counter(t for run_id in group for t in questions[run_id]["topic_ids"])
    page_counts = Counter(p for run_id in group for p in questions[run_id]["page_ids"])
    page_id, cited_by = page_counts.most_common(1)[0]
    if topic_counts:
        topic_id, used_by = topic_counts.most_common(1)[0]
        if used_by > 1 and used_by >= cited_by:
            return str(topics[topic_id]["label"])
    return str(articles[page_id]["title"])
