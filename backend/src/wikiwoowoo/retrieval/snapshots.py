"""Copies the passages a run found, so its citations outlive the article collection."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import class_row

from wikiwoowoo.db.repos.collection import link_run_article
from wikiwoowoo.retrieval.strategies import RetrievedChunk
from wikiwoowoo.sources.extractor import build_anchor_url

MAX_RUN_EVIDENCE = 100


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    label: str
    chunk_id: int
    page_id: int
    rev_id: int
    title: str
    url: str
    section_path: Sequence[str]
    text: str


async def snapshot_evidence(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    chunks: Sequence[RetrievedChunk],
    query: str | None = None,
    max_evidence: int = MAX_RUN_EVIDENCE,
) -> list[EvidenceItem]:
    """Store the passages under the labels E1 to E100 and link their articles to the run."""
    if not chunks:
        return []

    pages = {ch.page_id: ch for ch in chunks}
    # The purge job must not delete these articles before they are linked to the run.
    await conn.execute(
        """
        SELECT page_id
        FROM articles
        WHERE page_id = ANY(%s)
          AND status = 'ready'
        ORDER BY page_id
        FOR SHARE
        """,
        (list(pages),),
    )
    for page_id, ch in pages.items():
        await link_run_article(
            conn,
            run_id=run_id,
            page_id=page_id,
            relation="retrieved",
            title=ch.title,
            url=ch.canonical_url,
            rev_id=ch.rev_id,
        )

    known = {item.chunk_id: item for item in await load_run_evidence(conn, run_id=run_id)}
    next_number = max((int(item.label[1:]) for item in known.values()), default=0) + 1
    for ch in chunks:
        if ch.chunk_id in known or next_number > max_evidence:
            continue
        item = EvidenceItem(
            label=f"E{next_number}",
            chunk_id=ch.chunk_id,
            page_id=ch.page_id,
            rev_id=ch.rev_id,
            title=ch.title,
            url=build_anchor_url(ch.canonical_url, ch.anchor, anchor_verified=ch.anchor_verified),
            section_path=ch.section_path,
            text=ch.text,
        )
        await conn.execute(
            """
            INSERT INTO run_evidence (
                run_id, label, chunk_id, page_id, rev_id, title, url,
                section_path, text, first_query, score
            )
            VALUES (
                %(run_id)s, %(label)s, %(chunk_id)s, %(page_id)s, %(rev_id)s, %(title)s, %(url)s,
                %(section_path)s, %(text)s, %(query)s, %(score)s
            )
            ON CONFLICT (run_id, chunk_id) DO NOTHING
            """,
            {**asdict(item), "run_id": run_id, "query": query, "score": ch.score},
        )
        known[ch.chunk_id] = item
        next_number += 1
    return [known[ch.chunk_id] for ch in chunks if ch.chunk_id in known]


async def load_run_evidence(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    labels: Sequence[str] | None = None,
) -> list[EvidenceItem]:
    """Return the passages of a run, or only those with these labels, in reading order."""
    async with conn.cursor(row_factory=class_row(EvidenceItem)) as cur:
        await cur.execute(
            """
            SELECT label, chunk_id, page_id, rev_id, title, url, section_path, text
            FROM run_evidence
            WHERE run_id = %s
              AND (%s::text[] IS NULL OR label = ANY(%s))
            ORDER BY page_id ASC, rev_id ASC, chunk_id ASC
            """,
            (run_id, None if labels is None else list(labels), list(labels or [])),
        )
        return await cur.fetchall()
