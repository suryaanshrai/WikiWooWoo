"""Shared setup for tests that index articles."""

from __future__ import annotations

import math
from typing import Any
from uuid import UUID

import psycopg

from wikiwoowoo.core.ids import new_uuid7


def make_vector(seed: int, dims: int = 1536) -> list[float]:
    raw = [0.0] * dims
    raw[seed % dims] = 1.0
    raw[(seed + 1) % dims] = 0.25
    norm = math.sqrt(sum(x * x for x in raw))
    return [x / norm for x in raw]


class KeywordEmbeddingBackend:
    """Offline embedding backend mapping keywords to orthogonal-ish unit vectors."""

    async def aembed_documents(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            low = t.lower()
            if "solar" in low:
                out.append(make_vector(1))
            elif "quantum" in low:
                out.append(make_vector(20))
            elif "expired" in low:
                out.append(make_vector(40))
            else:
                out.append(make_vector(80))
        return out

    async def aembed_query(self, text: str, **kwargs: Any) -> list[float]:
        return (await self.aembed_documents([text]))[0]


def seed_run(
    conn: psycopg.Connection[dict[str, object]],
    *,
    status: str = "running",
) -> tuple[UUID, UUID, UUID]:
    user_id = new_uuid7()
    chat_id = new_uuid7()
    run_id = new_uuid7()
    email = f"m2-{user_id}@example.com"
    conn.execute(
        """
        INSERT INTO users (id, email, email_verified_at, password_hash, status)
        VALUES (%s, %s, now(), 'hash', 'active')
        """,
        (user_id, email),
    )
    conn.execute(
        "INSERT INTO chats (id, user_id, title) VALUES (%s, %s, 'M2 Test')",
        (chat_id, user_id),
    )
    lease_owner = "worker-test" if status == "running" else None
    lease_sql = "now() + interval '60 seconds'" if status == "running" else "NULL"
    conn.execute(
        f"""
        INSERT INTO runs (
            id, user_id, chat_id, chat_ordinal, request_id, request_fingerprint,
            submitted_via, question, mode, preset_id, models, embedding_model,
            interactive, flow_version, status, queue_ts, lease_owner, lease_expires_at,
            cost_cap_usd
        )
        VALUES (
            %s, %s, %s, 1, %s, '\\x01'::bytea,
            'session', 'test question', 'fast', 'fast-v1', '{{}}'::jsonb,
            'openai:text-embedding-3-small', true, 1, %s, now(), %s, {lease_sql}, 0.50
        )
        """,  # noqa: S608
        (run_id, user_id, chat_id, f"req-{run_id}", status, lease_owner),
    )
    return user_id, chat_id, run_id


def clean_collection(conn: psycopg.Connection[dict[str, object]]) -> None:
    conn.execute(
        "TRUNCATE TABLE run_evidence, run_articles, chunks, sections, article_sources, "
        "articles, rate_counters, runs, chats, users CASCADE"
    )
    conn.execute(
        "UPDATE wiki_permits SET holder = NULL, run_id = NULL, acquired_at = NULL, "
        "lease_expires_at = NULL"
    )
    conn.execute(
        "UPDATE wiki_limiter SET tokens = 10, capacity = 10, refill_per_sec = 2.5, "
        "updated_at = now(), blocked_until = NULL WHERE id = 1"
    )
