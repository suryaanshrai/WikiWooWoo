"""What a finished run was about: its sub-questions and topics."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.core.text import one_line

MAX_TOPICS_PER_RUN = 5
MAX_TOPIC_CHARS = 100


async def save_sub_questions(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    sub_questions: Sequence[Mapping[str, Any]],
    coverage: Mapping[str, str],
) -> None:
    for sub_question in sub_questions:
        text = sub_question["text"].strip()
        if not text:
            continue
        await conn.execute(
            """
            INSERT INTO sub_questions (run_id, sq_id, text, coverage)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (run_id, sq_id) DO UPDATE
                SET text = EXCLUDED.text,
                    coverage = COALESCE(EXCLUDED.coverage, sub_questions.coverage)
            """,
            (run_id, sub_question["sq_id"], text, coverage.get(sub_question["sq_id"])),
        )


def normalize_topic_label(label: str) -> str:
    return " ".join(label.lower().split())[:MAX_TOPIC_CHARS]


async def save_topics(
    conn: AsyncConnection[Any], *, run_id: UUID, user_id: UUID, topics: Sequence[str]
) -> None:
    """Link the run to its topics; a user's topics differing only in case or spaces are one."""
    for topic in topics[:MAX_TOPICS_PER_RUN]:
        label = one_line(topic)[:MAX_TOPIC_CHARS]
        normalized = normalize_topic_label(label)
        if not normalized:
            continue
        cur = await conn.execute(
            """
            INSERT INTO topics (id, user_id, label, norm_label)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (user_id, norm_label) DO UPDATE
                SET label = topics.label
            RETURNING id
            """,
            (new_uuid7(), user_id, label, normalized),
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.execute(
            """
            INSERT INTO run_topics (run_id, topic_id, weight)
            VALUES (%s, %s, 1.0)
            ON CONFLICT (run_id, topic_id) DO NOTHING
            """,
            (run_id, row["id"]),
        )
