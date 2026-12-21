"""run_evidence and run_articles(retrieved) snapshotter (D-52, ADR-011)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

from wikiwoowoo.db.repos.collection import link_run_article
from wikiwoowoo.retrieval.strategies import RetrievedChunk
from wikiwoowoo.sources.extractor import build_anchor_url

MAX_RUN_EVIDENCE = 40


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """Immutable passage snapshot stored in ``run_evidence``."""

    run_id: UUID
    label: str
    chunk_id: int
    page_id: int
    rev_id: int
    title: str
    url: str
    section_path: tuple[str, ...]
    text: str
    first_query: str | None
    score: float | None


def _next_label_number(existing_labels: Sequence[str]) -> int:
    max_num = 0
    for lbl in existing_labels:
        if lbl.startswith("E") and lbl[1:].isdigit():
            max_num = max(max_num, int(lbl[1:]))
    return max_num + 1


class EvidenceSnapshotter:
    """Copies retrieved chunks into ``run_evidence`` while guarding against purge races."""

    def __init__(self, *, max_evidence: int = MAX_RUN_EVIDENCE) -> None:
        self._max_evidence = max(1, min(MAX_RUN_EVIDENCE, max_evidence))

    async def snapshot(
        self,
        conn: AsyncConnection[Any],
        *,
        run_id: UUID,
        chunks: Sequence[RetrievedChunk],
        query: str | None = None,
    ) -> list[EvidenceItem]:
        """Lock referenced articles ``FOR SHARE``, link ``retrieved``, persist ``E1..E40``."""
        if not chunks:
            return []

        page_ids = sorted({c.page_id for c in chunks})
        # Serialize against concurrent TTL purge batches (concurrency-and-budgets.md §4.4).
        await conn.execute(
            """
            SELECT page_id
            FROM articles
            WHERE page_id = ANY(%s)
              AND status = 'ready'
            ORDER BY page_id
            FOR SHARE
            """,
            (page_ids,),
        )

        # Link each referenced article as 'retrieved'
        seen_pages: set[int] = set()
        for ch in chunks:
            if ch.page_id in seen_pages:
                continue
            seen_pages.add(ch.page_id)
            await link_run_article(
                conn,
                run_id=run_id,
                page_id=ch.page_id,
                relation="retrieved",
                title=ch.title,
                url=ch.canonical_url,
                rev_id=ch.rev_id,
            )

        # Load existing run_evidence rows for dedupe + next label allocation
        ecur = await conn.execute(
            """
            SELECT label, chunk_id, page_id, rev_id, title, url, section_path, text,
                   first_query, score
            FROM run_evidence
            WHERE run_id = %s
            """,
            (run_id,),
        )
        existing_rows = await ecur.fetchall()
        by_chunk: dict[int, EvidenceItem] = {}
        existing_labels: list[str] = []
        for row in existing_rows:
            lbl = str(row["label"])
            existing_labels.append(lbl)
            cid = int(row["chunk_id"])
            by_chunk[cid] = EvidenceItem(
                run_id=run_id,
                label=lbl,
                chunk_id=cid,
                page_id=int(row["page_id"]),
                rev_id=int(row["rev_id"]),
                title=str(row["title"]),
                url=str(row["url"]),
                section_path=tuple(str(p) for p in (row.get("section_path") or ())),
                text=str(row["text"]),
                first_query=row.get("first_query"),
                score=float(row["score"]) if row.get("score") is not None else None,
            )

        next_num = _next_label_number(existing_labels)
        result: list[EvidenceItem] = []

        for ch in chunks:
            known = by_chunk.get(ch.chunk_id)
            if known is not None:
                if ch.score > (known.score or 0.0):
                    # Keep the best score: the writer only reads the top passages.
                    await conn.execute(
                        "UPDATE run_evidence SET score = %s WHERE run_id = %s AND chunk_id = %s",
                        (ch.score, run_id, ch.chunk_id),
                    )
                    known = replace(known, score=ch.score)
                result.append(known)
                continue
            if next_num > self._max_evidence:
                continue
            label = f"E{next_num}"
            next_num += 1
            deep_url = build_anchor_url(
                ch.canonical_url,
                ch.anchor,
                anchor_verified=ch.anchor_verified,
            )
            await conn.execute(
                """
                INSERT INTO run_evidence (
                    run_id, label, chunk_id, page_id, rev_id, title, url,
                    section_path, text, first_query, score
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id, chunk_id) DO NOTHING
                """,
                (
                    run_id,
                    label,
                    ch.chunk_id,
                    ch.page_id,
                    ch.rev_id,
                    ch.title,
                    deep_url,
                    list(ch.section_path),
                    ch.text,
                    query,
                    ch.score,
                ),
            )
            item = EvidenceItem(
                run_id=run_id,
                label=label,
                chunk_id=ch.chunk_id,
                page_id=ch.page_id,
                rev_id=ch.rev_id,
                title=ch.title,
                url=deep_url,
                section_path=ch.section_path,
                text=ch.text,
                first_query=query,
                score=ch.score,
            )
            by_chunk[ch.chunk_id] = item
            result.append(item)

        return result


async def load_run_evidence(
    conn: AsyncConnection[Any],
    *,
    run_id: UUID,
    limit: int = 16,
) -> list[EvidenceItem]:
    """Load top ``limit`` passages strictly from ``run_evidence`` for ``write``.

    Selects highest-scoring snapshots up to ``limit``, then orders them by
    ``(page_id, rev_id, chunk_id)`` for coherent reading inside the writer prompt.
    """
    cur = await conn.execute(
        """
        WITH top_ev AS (
            SELECT run_id, label, chunk_id, page_id, rev_id, title, url,
                   section_path, text, first_query, score
            FROM run_evidence
            WHERE run_id = %s
            ORDER BY score DESC NULLS LAST, label ASC
            LIMIT %s
        )
        SELECT *
        FROM top_ev
        ORDER BY page_id ASC, rev_id ASC, chunk_id ASC
        """,
        (run_id, limit),
    )
    rows = await cur.fetchall()
    return [
        EvidenceItem(
            run_id=row["run_id"],
            label=str(row["label"]),
            chunk_id=int(row["chunk_id"]),
            page_id=int(row["page_id"]),
            rev_id=int(row["rev_id"]),
            title=str(row["title"]),
            url=str(row["url"]),
            section_path=tuple(str(p) for p in (row.get("section_path") or ())),
            text=str(row["text"]),
            first_query=row.get("first_query"),
            score=float(row["score"]) if row.get("score") is not None else None,
        )
        for row in rows
    ]
