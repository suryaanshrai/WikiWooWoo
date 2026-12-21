"""Pluggable Retriever strategies R1..R5 (D-33, D-38, indexing-and-retrieval.md §6)."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from pgvector import HalfVector
from psycopg import AsyncConnection
from psycopg.pq import TransactionStatus

from wikiwoowoo.core.metrics import wk_retrieval_duration_seconds
from wikiwoowoo.llm.embeddings import EmbeddingClient

RRF_K = 60.0
DEFAULT_CANDIDATE_LIMIT = 40
DEFAULT_HNSW_EF_SEARCH = 64
R4_EXPAND_TOP_HITS = 4
R5_RERANK_CANDIDATES = 25


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    """Single passage returned by a ``Retriever`` strategy."""

    chunk_id: int
    page_id: int
    rev_id: int
    section_id: int
    ordinal: int
    context_prefix: str
    text: str
    token_count: int
    title: str
    canonical_url: str
    section_path: tuple[str, ...]
    anchor: str | None
    anchor_verified: bool
    score: float


class Retriever(Protocol):
    """Protocol implemented by retrieval strategies R1..R5."""

    async def retrieve(
        self,
        conn: AsyncConnection[Any],
        query: str,
        k: int,
        boost_page_ids: list[int] | None = None,
    ) -> list[RetrievedChunk]: ...


RerankFn = Callable[[str, list[RetrievedChunk], int], Awaitable[list[RetrievedChunk]]]


def compute_rrf(
    vec_ranked_ids: Sequence[int],
    fts_ranked_ids: Sequence[int],
    *,
    rrf_k: float = RRF_K,
) -> list[tuple[int, float]]:
    """Fuse vector and FTS ranked ID lists via Reciprocal Rank Fusion (R3)."""
    scores: dict[int, float] = {}
    for rank, cid in enumerate(vec_ranked_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
    for rank, cid in enumerate(fts_ranked_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def _row_to_chunk(row: dict[str, Any], *, score: float) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=int(row["chunk_id"]),
        page_id=int(row["page_id"]),
        rev_id=int(row["rev_id"]),
        section_id=int(row["section_id"]),
        ordinal=int(row["ordinal"]),
        context_prefix=str(row["context_prefix"]),
        text=str(row["text"]),
        token_count=int(row["token_count"]),
        title=str(row["title"]),
        canonical_url=str(row["canonical_url"]),
        section_path=tuple(str(p) for p in (row.get("section_path") or ())),
        anchor=row.get("anchor"),
        anchor_verified=bool(row.get("anchor_verified", False)),
        score=float(score),
    )


async def _prepare_vector_tx(
    conn: AsyncConnection[Any],
    *,
    ef_search: int = DEFAULT_HNSW_EF_SEARCH,
) -> None:
    if conn.info.transaction_status == TransactionStatus.IDLE:
        await conn.execute("SET TRANSACTION READ ONLY")
    await conn.execute(f"SET LOCAL hnsw.ef_search = {int(ef_search)}")
    await conn.execute("SET LOCAL hnsw.iterative_scan = 'relaxed_order'")


class VectorRetriever:
    """R1: Pure pgvector cosine HNSW retrieval over unexpired chunks."""

    def __init__(
        self, embeddings: EmbeddingClient, *, ef_search: int = DEFAULT_HNSW_EF_SEARCH
    ) -> None:
        self._embeddings = embeddings
        self._ef_search = ef_search

    async def retrieve(
        self,
        conn: AsyncConnection[Any],
        query: str,
        k: int,
        boost_page_ids: list[int] | None = None,
    ) -> list[RetrievedChunk]:
        del boost_page_ids
        if k <= 0 or not query.strip():
            return []
        start = time.monotonic()
        qvec = HalfVector(await self._embeddings.embed_query(query))
        async with conn.transaction():
            await _prepare_vector_tx(conn, ef_search=self._ef_search)
            cur = await conn.execute(
                """
                SELECT c.id AS chunk_id, c.page_id, c.rev_id, c.section_id, c.ordinal,
                       c.context_prefix, c.text, c.token_count,
                       a.title, a.canonical_url, s.path AS section_path,
                       s.anchor, s.anchor_verified,
                       (1.0 - (c.embedding <=> %s)) AS score
                FROM chunks c
                JOIN articles a ON a.page_id = c.page_id
                JOIN sections s ON s.id = c.section_id
                WHERE c.expires_at > now()
                ORDER BY c.embedding <=> %s
                LIMIT %s
                """,
                (qvec, qvec, k),
            )
            rows = await cur.fetchall()
        wk_retrieval_duration_seconds.labels(strategy="R1").observe(time.monotonic() - start)
        return [_row_to_chunk(r, score=float(r["score"])) for r in rows]


class FtsRetriever:
    """R2: Pure Postgres GIN FTS retrieval over unexpired chunks."""

    async def retrieve(
        self,
        conn: AsyncConnection[Any],
        query: str,
        k: int,
        boost_page_ids: list[int] | None = None,
    ) -> list[RetrievedChunk]:
        del boost_page_ids
        if k <= 0 or not query.strip():
            return []
        start = time.monotonic()
        async with conn.transaction():
            if conn.info.transaction_status == TransactionStatus.IDLE:
                await conn.execute("SET TRANSACTION READ ONLY")
            cur = await conn.execute(
                """
                SELECT c.id AS chunk_id, c.page_id, c.rev_id, c.section_id, c.ordinal,
                       c.context_prefix, c.text, c.token_count,
                       a.title, a.canonical_url, s.path AS section_path,
                       s.anchor, s.anchor_verified,
                       ts_rank_cd(c.tsv, q) AS score
                FROM chunks c
                JOIN articles a ON a.page_id = c.page_id
                JOIN sections s ON s.id = c.section_id,
                     websearch_to_tsquery('english', %s) q
                WHERE c.tsv @@ q
                  AND c.expires_at > now()
                ORDER BY score DESC
                LIMIT %s
                """,
                (query, k),
            )
            rows = await cur.fetchall()
        wk_retrieval_duration_seconds.labels(strategy="R2").observe(time.monotonic() - start)
        return [_row_to_chunk(r, score=float(r["score"])) for r in rows]


class HybridRrfRetriever:
    """R3: Default hybrid vector + FTS Reciprocal Rank Fusion retriever (D-33, D-38)."""

    def __init__(
        self,
        embeddings: EmbeddingClient,
        *,
        candidate_limit: int = DEFAULT_CANDIDATE_LIMIT,
        ef_search: int = DEFAULT_HNSW_EF_SEARCH,
        rrf_k: float = RRF_K,
    ) -> None:
        self._embeddings = embeddings
        self._candidate_limit = candidate_limit
        self._ef_search = ef_search
        self._rrf_k = rrf_k

    async def retrieve(
        self,
        conn: AsyncConnection[Any],
        query: str,
        k: int,
        boost_page_ids: list[int] | None = None,
    ) -> list[RetrievedChunk]:
        del boost_page_ids
        if k <= 0 or not query.strip():
            return []
        start = time.monotonic()
        qvec = HalfVector(await self._embeddings.embed_query(query))
        async with conn.transaction():
            await _prepare_vector_tx(conn, ef_search=self._ef_search)
            cur = await conn.execute(
                """
                WITH vec AS (
                    SELECT id, row_number() OVER (ORDER BY dist) AS r
                    FROM (
                        SELECT id, embedding <=> %s AS dist
                        FROM chunks
                        WHERE expires_at > now()
                        ORDER BY dist
                        LIMIT %s
                    ) v
                ),
                fts AS (
                    SELECT id, row_number() OVER (ORDER BY score DESC) AS r
                    FROM (
                        SELECT c.id, ts_rank_cd(c.tsv, q) AS score
                        FROM chunks c, websearch_to_tsquery('english', %s) q
                        WHERE c.tsv @@ q
                          AND c.expires_at > now()
                        ORDER BY score DESC
                        LIMIT %s
                    ) f
                ),
                fused AS (
                    SELECT id, sum(1.0 / (%s + r)) AS rrf_score
                    FROM (
                        SELECT id, r FROM vec
                        UNION ALL
                        SELECT id, r FROM fts
                    ) u
                    GROUP BY id
                    ORDER BY rrf_score DESC, id ASC
                    LIMIT %s
                )
                SELECT c.id AS chunk_id, c.page_id, c.rev_id, c.section_id, c.ordinal,
                       c.context_prefix, c.text, c.token_count,
                       a.title, a.canonical_url, s.path AS section_path,
                       s.anchor, s.anchor_verified,
                       f.rrf_score AS score
                FROM fused f
                JOIN chunks c   ON c.id = f.id
                JOIN articles a ON a.page_id = c.page_id
                JOIN sections s ON s.id = c.section_id
                ORDER BY f.rrf_score DESC, c.id ASC
                """,
                (qvec, self._candidate_limit, query, self._candidate_limit, self._rrf_k, k),
            )
            rows = await cur.fetchall()
        wk_retrieval_duration_seconds.labels(strategy="R3").observe(time.monotonic() - start)
        return [_row_to_chunk(r, score=float(r["score"])) for r in rows]


class HybridNeighborRetriever:
    """R4: Hybrid RRF plus in-section neighbour expansion for top hits."""

    def __init__(
        self,
        base: HybridRrfRetriever,
        *,
        expand_top_hits: int = R4_EXPAND_TOP_HITS,
    ) -> None:
        self._base = base
        self._expand_top_hits = expand_top_hits

    async def retrieve(
        self,
        conn: AsyncConnection[Any],
        query: str,
        k: int,
        boost_page_ids: list[int] | None = None,
    ) -> list[RetrievedChunk]:
        start = time.monotonic()
        hits = await self._base.retrieve(conn, query, k, boost_page_ids=boost_page_ids)
        if not hits:
            return []

        seen_ids = {h.chunk_id for h in hits}
        expanded: list[RetrievedChunk] = list(hits)

        async with conn.transaction():
            for hit in hits[: self._expand_top_hits]:
                cur = await conn.execute(
                    """
                    SELECT c.id AS chunk_id, c.page_id, c.rev_id, c.section_id, c.ordinal,
                           c.context_prefix, c.text, c.token_count,
                           a.title, a.canonical_url, s.path AS section_path,
                           s.anchor, s.anchor_verified
                    FROM chunks c
                    JOIN articles a ON a.page_id = c.page_id
                    JOIN sections s ON s.id = c.section_id
                    WHERE c.page_id = %s
                      AND c.rev_id = %s
                      AND c.section_id = %s
                      AND c.ordinal IN (%s, %s)
                      AND c.expires_at > now()
                    ORDER BY c.ordinal
                    """,
                    (hit.page_id, hit.rev_id, hit.section_id, hit.ordinal - 1, hit.ordinal + 1),
                )
                for row in await cur.fetchall():
                    cid = int(row["chunk_id"])
                    if cid in seen_ids:
                        continue
                    seen_ids.add(cid)
                    expanded.append(_row_to_chunk(row, score=hit.score * 0.99))

        wk_retrieval_duration_seconds.labels(strategy="R4").observe(time.monotonic() - start)
        return expanded


class HybridRerankRetriever:
    """R5: Hybrid RRF top-25 candidates reranked via an injected reranker callback."""

    def __init__(
        self,
        base: HybridRrfRetriever,
        *,
        rerank_fn: RerankFn | None = None,
        candidate_k: int = R5_RERANK_CANDIDATES,
    ) -> None:
        self._base = base
        self._rerank_fn = rerank_fn
        self._candidate_k = candidate_k

    async def retrieve(
        self,
        conn: AsyncConnection[Any],
        query: str,
        k: int,
        boost_page_ids: list[int] | None = None,
    ) -> list[RetrievedChunk]:
        start = time.monotonic()
        candidates = await self._base.retrieve(
            conn, query, max(k, self._candidate_k), boost_page_ids=boost_page_ids
        )
        if not candidates:
            return []
        if self._rerank_fn is None:
            out = candidates[:k]
        else:
            out = (await self._rerank_fn(query, candidates, k))[:k]
        wk_retrieval_duration_seconds.labels(strategy="R5").observe(time.monotonic() - start)
        return out


def build_retriever(
    strategy: str,
    embeddings: EmbeddingClient,
    *,
    rerank_fn: RerankFn | None = None,
) -> Retriever:
    """Instantiate a ``Retriever`` for strategy code ``R1``..``R5``."""
    code = strategy.strip().upper()
    if code == "R1":
        return VectorRetriever(embeddings)
    if code == "R2":
        return FtsRetriever()
    if code == "R3":
        return HybridRrfRetriever(embeddings)
    if code == "R4":
        return HybridNeighborRetriever(HybridRrfRetriever(embeddings))
    if code == "R5":
        return HybridRerankRetriever(HybridRrfRetriever(embeddings), rerank_fn=rerank_fn)
    raise ValueError(f"Unknown retrieval strategy: {strategy!r} (expected R1..R5)")
