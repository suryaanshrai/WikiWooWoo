"""Shared collection repository (no user_id scoping; MU-1, D-51, ADR-010)."""

from __future__ import annotations

import asyncio
import gzip
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from pgvector import HalfVector
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from wikiwoowoo.sources.extractor import ExtractedArticle, ExtractedSection

ACTIVE_RUN_STATUSES = ("queued", "running", "awaiting_clarification")


@dataclass(frozen=True, slots=True)
class ArticleStatus:
    """Summary row from ``articles``."""

    page_id: int
    title: str
    canonical_url: str
    rev_id: int | None
    status: str
    ingested_at: datetime | None
    expires_at: datetime | None
    purged_at: datetime | None
    last_error: str | None
    truncated: bool
    chunk_count: int | None
    embedding_model: str | None
    extraction_source: str | None
    lease_lapsed: bool = False


@dataclass(frozen=True, slots=True)
class ChunkWrite:
    """Prepared chunk ready for insertion into ``chunks``."""

    section_index: int
    ordinal: int
    context_prefix: str
    text: str
    token_count: int
    embedding: Sequence[float]


def _row_to_article_status(row: dict[str, Any]) -> ArticleStatus:
    return ArticleStatus(
        page_id=int(row["page_id"]),
        title=str(row["title"]),
        canonical_url=str(row["canonical_url"]),
        rev_id=int(row["rev_id"]) if row.get("rev_id") is not None else None,
        status=str(row["status"]),
        ingested_at=row.get("ingested_at"),
        expires_at=row.get("expires_at"),
        purged_at=row.get("purged_at"),
        last_error=row.get("last_error"),
        truncated=bool(row.get("truncated", False)),
        chunk_count=int(row["chunk_count"]) if row.get("chunk_count") is not None else None,
        embedding_model=row.get("embedding_model"),
        extraction_source=row.get("extraction_source"),
        lease_lapsed=bool(row.get("lease_lapsed")),
    )


async def get_article_status(
    conn: AsyncConnection[Any],
    page_id: int,
) -> ArticleStatus | None:
    """Fetch current status of a collection article."""
    cur = await conn.execute(
        """
        SELECT page_id, title, canonical_url, rev_id, status, ingested_at, expires_at,
               purged_at, last_error, truncated, chunk_count, embedding_model, extraction_source,
               ingest_lease_expires_at < now() AS lease_lapsed
        FROM articles
        WHERE page_id = %s
        """,
        (page_id,),
    )
    row = await cur.fetchone()
    return _row_to_article_status(row) if row is not None else None


async def lookup_collection_status(
    conn: AsyncConnection[Any],
    page_ids: Sequence[int],
) -> dict[int, dict[str, Any]]:
    """Return ``in_collection`` annotations for search candidates (FR-12)."""
    ids = [int(pid) for pid in page_ids]
    if not ids:
        return {}
    cur = await conn.execute(
        """
        SELECT page_id, rev_id, ingested_at, expires_at,
               (status = 'ready' AND expires_at > now()) AS reusable
        FROM articles
        WHERE page_id = ANY(%s)
          AND status = 'ready'
        """,
        (ids,),
    )
    rows = await cur.fetchall()
    out: dict[int, dict[str, Any]] = {}
    for row in rows:
        ingested_at: datetime | None = row.get("ingested_at")
        out[int(row["page_id"])] = {
            "rev_id": int(row["rev_id"]) if row.get("rev_id") is not None else None,
            "ingested_at": ingested_at.isoformat() if ingested_at else None,
            "reusable": bool(row.get("reusable", False)),
        }
    return out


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
    """Idempotently record a run-to-article relation (no FK to collection)."""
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
    for_share: bool = True,
) -> ArticleStatus | None:
    """Return article if ``ready`` and unexpired; optionally lock ``FOR SHARE`` & link.

    When ``run_id`` is provided, inserts ``run_articles(relation='reused')`` in the same
    transaction so purge cannot race between reuse check and link (concurrency-and-budgets.md §4.4).
    """
    lock_clause = "FOR SHARE" if for_share else ""
    cur = await conn.execute(
        f"""
        SELECT page_id, title, canonical_url, rev_id, status, ingested_at, expires_at,
               purged_at, last_error, truncated, chunk_count, embedding_model, extraction_source
        FROM articles
        WHERE page_id = %s
          AND status = 'ready'
          AND expires_at > now()
        {lock_clause}
        """,  # noqa: S608
        (page_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    status = _row_to_article_status(row)
    if run_id is not None:
        await link_run_article(
            conn,
            run_id=run_id,
            page_id=status.page_id,
            relation="reused",
            title=status.title,
            url=status.canonical_url,
            rev_id=status.rev_id,
        )
    return status


async def try_claim_article(
    conn: AsyncConnection[Any],
    *,
    page_id: int,
    title: str,
    canonical_url: str,
    run_id: UUID,
    lease_seconds: int = 120,
) -> bool:
    """Attempt to claim ingestion ownership via ``ON CONFLICT DO UPDATE`` (ADR-010)."""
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
                ingest_owner_run = %s,
                ingest_lease_expires_at = now() + (%s * interval '1 second'),
                last_error = NULL
            WHERE articles.status IN ('failed', 'purged')
               OR (articles.status = 'ready' AND articles.expires_at <= now())
               OR (articles.status = 'ingesting' AND articles.ingest_lease_expires_at < now())
        RETURNING page_id
        """,
        (page_id, title, canonical_url, run_id, lease_seconds, run_id, lease_seconds),
    )
    return (await cur.fetchone()) is not None


async def renew_article_lease(
    conn: AsyncConnection[Any],
    *,
    page_id: int,
    run_id: UUID,
    lease_seconds: int = 120,
) -> bool:
    """Refresh an active ingestion lease if still owned by ``run_id``."""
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
    sections: Sequence[ExtractedSection],
    chunks: Sequence[ChunkWrite],
    raw_html: bytes | None,
    embedding_model: str,
    run_id: UUID,
    index_ttl: timedelta = timedelta(days=7),
    truncated: bool = False,
) -> bool:
    """Atomically publish extracted sections, chunks, raw HTML, and article row.

    Verifies ``ingest_owner_run == run_id`` under ``FOR UPDATE`` first; returns ``False``
    if ownership was lost (e.g. lease expired during pause).
    """
    # Megabytes of HTML: off the event loop, and before the row lock is taken.
    raw_gz = await asyncio.to_thread(gzip.compress, raw_html, 6) if raw_html is not None else None
    owner_cur = await conn.execute(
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
    if await owner_cur.fetchone() is None:
        return False

    ttl_seconds = max(1, int(index_ttl.total_seconds()))
    exp_cur = await conn.execute(
        "SELECT now() + (%s * interval '1 second') AS expires_at",
        (ttl_seconds,),
    )
    exp_row = await exp_cur.fetchone()
    expires_at = exp_row["expires_at"] if exp_row else None

    await conn.execute("DELETE FROM chunks WHERE page_id = %s", (article.page_id,))
    await conn.execute("DELETE FROM sections WHERE page_id = %s", (article.page_id,))

    section_ids: list[int] = []
    for ord_idx, sec in enumerate(sections):
        scur = await conn.execute(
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
                ord_idx,
                list(sec.path),
                sec.anchor,
                sec.anchor_verified,
                sec.level,
                sec.has_table,
            ),
        )
        srow = await scur.fetchone()
        assert srow is not None
        section_ids.append(int(srow["id"]))

    for ch in chunks:
        sec_id = section_ids[ch.section_index]
        await conn.execute(
            """
            INSERT INTO chunks (
                page_id, rev_id, section_id, ordinal, context_prefix,
                text, token_count, embedding, expires_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                article.page_id,
                article.rev_id,
                sec_id,
                ch.ordinal,
                ch.context_prefix,
                ch.text,
                ch.token_count,
                HalfVector(ch.embedding),
                expires_at,
            ),
        )

    if raw_gz is not None and raw_html is not None:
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
            expires_at = %s,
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
            bool(truncated or article.truncated),
            embedding_model,
            len(chunks),
            expires_at,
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


async def mark_article_failed(
    conn: AsyncConnection[Any],
    *,
    page_id: int,
    run_id: UUID,
    reason: str,
) -> bool:
    """Release an ingestion claim as ``failed`` and notify waiting runs."""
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
    """Purge up to ``batch_size`` expired articles not used by active runs (D-51).

    A failed or abandoned re-fetch keeps the old rows and their ``expires_at``, so those count too.
    """
    vcur = await conn.execute(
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
    rows = await vcur.fetchall()
    if not rows:
        return 0
    victim_ids = [int(r["page_id"]) for r in rows]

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


async def purge_single_article(
    conn: AsyncConnection[Any],
    page_id: int,
) -> str:
    """Purge one article if no active run references it.

    Returns ``'purged'``, ``'active_run'``, or ``'not_found'``.
    """
    locked = await conn.execute(
        """
        SELECT page_id
        FROM articles
        WHERE page_id = %s
        FOR UPDATE
        """,
        (page_id,),
    )
    if await locked.fetchone() is None:
        return "not_found"

    active = await conn.execute(
        """
        SELECT r.id
        FROM run_articles ra
        JOIN runs r ON r.id = ra.run_id
        WHERE ra.page_id = %s
          AND r.status = ANY(%s)
        LIMIT 1
        """,
        (page_id, list(ACTIVE_RUN_STATUSES)),
    )
    if await active.fetchone() is not None:
        return "active_run"

    await conn.execute("DELETE FROM chunks WHERE page_id = %s", (page_id,))
    await conn.execute("DELETE FROM sections WHERE page_id = %s", (page_id,))
    await conn.execute("DELETE FROM article_sources WHERE page_id = %s", (page_id,))
    await conn.execute(
        """
        UPDATE articles
        SET status = 'purged',
            purged_at = now(),
            chunk_count = 0,
            expires_at = NULL
        WHERE page_id = %s
        """,
        (page_id,),
    )
    return "purged"
