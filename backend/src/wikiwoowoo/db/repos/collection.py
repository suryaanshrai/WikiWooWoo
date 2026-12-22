"""Queries for the article collection that all users share."""

from __future__ import annotations

import asyncio
import gzip
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from pgvector import HalfVector
from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from wikiwoowoo.indexing.chunker import ChunkingOutput
from wikiwoowoo.sources.extractor import ExtractedArticle

ACTIVE_RUN_STATUSES = ("queued", "running", "awaiting_clarification")


@dataclass(frozen=True, slots=True)
class ArticleStatus:
    page_id: int
    title: str
    canonical_url: str
    rev_id: int | None
    status: str
    last_error: str | None
    truncated: bool
    chunk_count: int | None
    lease_lapsed: bool


_ARTICLE_SQL = """
    SELECT page_id, title, canonical_url, rev_id, status, last_error, truncated, chunk_count,
           COALESCE(ingest_lease_expires_at < now(), false) AS lease_lapsed
    FROM articles
    WHERE page_id = %s
"""


async def get_article_status(conn: AsyncConnection[Any], page_id: int) -> ArticleStatus | None:
    async with conn.cursor(row_factory=class_row(ArticleStatus)) as cur:
        await cur.execute(_ARTICLE_SQL, (page_id,))
        return await cur.fetchone()


async def lookup_collection_status(
    conn: AsyncConnection[Any],
    page_ids: Sequence[int],
) -> dict[int, dict[str, Any]]:
    """Tell for each page id whether the collection already holds the article."""
    cur = await conn.execute(
        """
        SELECT page_id, rev_id, ingested_at, COALESCE(expires_at > now(), false) AS reusable
        FROM articles
        WHERE page_id = ANY(%s)
          AND status = 'ready'
        """,
        (list(page_ids),),
    )
    return {
        row["page_id"]: {
            "rev_id": row["rev_id"],
            "ingested_at": row["ingested_at"].isoformat() if row["ingested_at"] else None,
            "reusable": row["reusable"],
        }
        for row in await cur.fetchall()
    }


async def link_run_article(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    page_id: int,
    relation: str,
    title: str,
    url: str,
    rev_id: int | None = None,
    reason: str | None = None,
) -> None:
    """Record what a run did with an article; repeating it changes nothing."""
    await conn.execute(
        """
        INSERT INTO run_articles (run_id, page_id, relation, title, url, rev_id, reason)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (run_id, page_id, relation) DO NOTHING
        """,
        (run_id, page_id, relation, title, url, rev_id, reason),
    )


async def get_reusable_article(
    conn: AsyncConnection[Any],
    *,
    page_id: int,
    run_id: UUID | None = None,
) -> ArticleStatus | None:
    """Return the article if it is ready and not expired.

    With ``run_id`` it is locked and linked to the run in the same transaction, so the purge job
    cannot delete it between the check and the link.
    """
    async with conn.cursor(row_factory=class_row(ArticleStatus)) as cur:
        await cur.execute(
            f"{_ARTICLE_SQL} AND status = 'ready' AND expires_at > now() FOR SHARE", (page_id,)
        )
        article = await cur.fetchone()
    if article is not None and run_id is not None:
        await link_run_article(
            conn,
            run_id=run_id,
            page_id=page_id,
            relation="reused",
            title=article.title,
            url=article.canonical_url,
            rev_id=article.rev_id,
        )
    return article


async def try_claim_article(
    conn: AsyncConnection[Any],
    *,
    page_id: int,
    title: str,
    canonical_url: str,
    run_id: UUID,
    lease_seconds: int = 120,
) -> bool:
    """Become the only run that downloads this article; false if another run already is."""
    cur = await conn.execute(
        """
        INSERT INTO articles (
            page_id, title, canonical_url, status, ingest_owner_run, ingest_lease_expires_at
        )
        VALUES (%s, %s, %s, 'ingesting', %s, now() + (%s * interval '1 second'))
        ON CONFLICT (page_id) DO UPDATE
            SET status = 'ingesting',
                title = EXCLUDED.title,
                canonical_url = EXCLUDED.canonical_url,
                ingest_owner_run = EXCLUDED.ingest_owner_run,
                ingest_lease_expires_at = EXCLUDED.ingest_lease_expires_at,
                last_error = NULL
            WHERE articles.status IN ('failed', 'purged')
               OR (articles.status = 'ready' AND articles.expires_at <= now())
               OR (articles.status = 'ingesting' AND articles.ingest_lease_expires_at < now())
        RETURNING page_id
        """,
        (page_id, title, canonical_url, run_id, lease_seconds),
    )
    return (await cur.fetchone()) is not None


async def renew_article_lease(
    conn: AsyncConnection[Any],
    *,
    page_id: int,
    run_id: UUID,
    lease_seconds: int = 120,
) -> bool:
    cur = await conn.execute(
        """
        UPDATE articles
        SET ingest_lease_expires_at = now() + (%s * interval '1 second')
        WHERE page_id = %s
          AND status = 'ingesting'
          AND ingest_owner_run = %s
        RETURNING page_id
        """,
        (lease_seconds, page_id, run_id),
    )
    return (await cur.fetchone()) is not None


async def publish_article(
    conn: AsyncConnection[Any],
    *,
    article: ExtractedArticle,
    chunked: ChunkingOutput,
    vectors: Sequence[Sequence[float]],
    raw_html: bytes | None,
    embedding_model: str,
    run_id: UUID,
    index_ttl: timedelta = timedelta(days=7),
) -> bool:
    """Save the article with its sections and chunks in one transaction.

    Returns false if another run has taken over the claim in the meantime.
    """
    # Megabytes of HTML: off the event loop, and before the row lock is taken.
    raw_gz = await asyncio.to_thread(gzip.compress, raw_html, 6) if raw_html is not None else None
    cur = await conn.execute(
        """
        SELECT 1
        FROM articles
        WHERE page_id = %s
          AND status = 'ingesting'
          AND ingest_owner_run = %s
        FOR UPDATE
        """,
        (article.page_id, run_id),
    )
    if await cur.fetchone() is None:
        return False

    await conn.execute("DELETE FROM chunks WHERE page_id = %s", (article.page_id,))
    await conn.execute("DELETE FROM sections WHERE page_id = %s", (article.page_id,))

    section_ids: list[int] = []
    for ordinal, section in enumerate(article.sections):
        cur = await conn.execute(
            """
            INSERT INTO sections (
                page_id, rev_id, ordinal, path, anchor, anchor_verified, level, has_table
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                article.page_id,
                article.rev_id,
                ordinal,
                list(section.path),
                section.anchor,
                section.anchor_verified,
                section.level,
                section.has_table,
            ),
        )
        section_row = await cur.fetchone()
        assert section_row is not None
        section_ids.append(section_row["id"])

    for chunk, vector in zip(chunked.chunks, vectors, strict=True):
        await conn.execute(
            """
            INSERT INTO chunks (
                page_id, rev_id, section_id, ordinal, context_prefix,
                text, token_count, embedding, expires_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now() + %s)
            """,
            (
                article.page_id,
                article.rev_id,
                section_ids[chunk.section_index],
                chunk.ordinal,
                chunk.context_prefix,
                chunk.text,
                chunk.token_count,
                HalfVector(vector),
                index_ttl,
            ),
        )

    if raw_html is not None:
        await conn.execute(
            """
            INSERT INTO article_sources (page_id, rev_id, raw_html_gz, raw_bytes, fetched_at)
            VALUES (%s, %s, %s, %s, now())
            ON CONFLICT (page_id) DO UPDATE
                SET rev_id = EXCLUDED.rev_id,
                    raw_html_gz = EXCLUDED.raw_html_gz,
                    raw_bytes = EXCLUDED.raw_bytes,
                    fetched_at = EXCLUDED.fetched_at
            """,
            (article.page_id, article.rev_id, raw_gz, len(raw_html)),
        )
    else:
        await conn.execute("DELETE FROM article_sources WHERE page_id = %s", (article.page_id,))

    await conn.execute(
        """
        UPDATE articles
        SET status = 'ready',
            title = %s,
            canonical_url = %s,
            rev_id = %s,
            hatnotes = %s,
            extraction_source = %s,
            extractor_version = %s,
            content_sha256 = %s,
            truncated = %s,
            embedding_model = %s,
            chunk_count = %s,
            ingest_owner_run = NULL,
            ingest_lease_expires_at = NULL,
            last_error = NULL,
            ingested_at = now(),
            expires_at = now() + %s,
            purged_at = NULL
        WHERE page_id = %s
        """,
        (
            article.title,
            article.canonical_url,
            article.rev_id,
            Jsonb(list(article.hatnotes)),
            article.extraction_source,
            article.extractor_version,
            article.content_sha256,
            chunked.truncated or article.truncated,
            embedding_model,
            len(chunked.chunks),
            index_ttl,
            article.page_id,
        ),
    )

    await link_run_article(
        conn,
        run_id=run_id,
        page_id=article.page_id,
        relation="added",
        title=article.title,
        url=article.canonical_url,
        rev_id=article.rev_id,
    )
    await conn.execute("SELECT pg_notify('wk_article', %s)", (str(article.page_id),))
    return True


async def save_picture(
    conn: AsyncConnection[Any], *, page_id: int, picture: dict[str, Any] | None
) -> None:
    value = Jsonb(picture) if picture else None
    await conn.execute(
        "UPDATE articles SET picture = %s WHERE page_id = %s AND picture IS DISTINCT FROM %s",
        (value, page_id, value),
    )


async def mark_article_failed(
    conn: AsyncConnection[Any],
    *,
    page_id: int,
    run_id: UUID,
    reason: str,
) -> bool:
    """Give up the claim and wake the runs that wait for this article."""
    cur = await conn.execute(
        """
        UPDATE articles
        SET status = 'failed',
            ingest_owner_run = NULL,
            ingest_lease_expires_at = NULL,
            last_error = %s
        WHERE page_id = %s
          AND status = 'ingesting'
          AND ingest_owner_run = %s
        RETURNING page_id
        """,
        (reason, page_id, run_id),
    )
    updated = (await cur.fetchone()) is not None
    if updated:
        await conn.execute("SELECT pg_notify('wk_article', %s)", (str(page_id),))
    return updated


async def purge_expired_batch(
    conn: AsyncConnection[Any],
    *,
    batch_size: int = 100,
) -> int:
    """Delete up to ``batch_size`` expired articles that no active run uses.

    A failed or abandoned re-fetch keeps the old rows and their ``expires_at``, so those count too.
    """
    cur = await conn.execute(
        """
        SELECT a.page_id
        FROM articles a
        WHERE (a.status IN ('ready', 'failed')
               OR (a.status = 'ingesting' AND a.ingest_lease_expires_at < now()))
          AND a.expires_at < now()
          AND NOT EXISTS (
              SELECT 1
              FROM run_articles ra
              JOIN runs r ON r.id = ra.run_id
              WHERE ra.page_id = a.page_id
                AND r.status = ANY(%s)
          )
        ORDER BY a.expires_at
        LIMIT %s
        FOR UPDATE OF a SKIP LOCKED
        """,
        (list(ACTIVE_RUN_STATUSES), batch_size),
    )
    victim_ids = [row["page_id"] for row in await cur.fetchall()]
    if not victim_ids:
        return 0

    await conn.execute("DELETE FROM chunks WHERE page_id = ANY(%s)", (victim_ids,))
    await conn.execute("DELETE FROM sections WHERE page_id = ANY(%s)", (victim_ids,))
    await conn.execute("DELETE FROM article_sources WHERE page_id = ANY(%s)", (victim_ids,))
    await conn.execute(
        """
        UPDATE articles
        SET status = 'purged',
            purged_at = now(),
            chunk_count = 0,
            expires_at = NULL
        WHERE page_id = ANY(%s)
        """,
        (victim_ids,),
    )
    return len(victim_ids)
