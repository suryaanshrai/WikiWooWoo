"""Four ways to find passages: by meaning, by words, both, and both with neighbours."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from pgvector import HalfVector
from psycopg import AsyncConnection
from psycopg.rows import class_row

from wikiwoowoo.core.metrics import wk_retrieval_duration_seconds
from wikiwoowoo.llm.embeddings import EmbeddingClient

RRF_K = 60.0
CANDIDATE_LIMIT = 40
HNSW_EF_SEARCH = 64
R4_EXPAND_TOP_HITS = 4

# Any query word may match; ts_rank puts passages with more of them first. The agent sends whole
# questions; requiring every word (websearch_to_tsquery) found nothing for most of them.
_ANY_WORD_TSQUERY = """
    (SELECT regexp_replace(
                plainto_tsquery('english', %s)::text, ' (&|<[-0-9]+>) ', ' | ', 'g'
            )::tsquery AS q)
"""


_PASSAGE_COLUMNS = """
    c.id AS chunk_id, c.page_id, c.rev_id, c.section_id, c.ordinal, c.text,
    a.title, a.canonical_url, s.path AS section_path, s.anchor, s.anchor_verified
"""
_PASSAGE_TABLES = """
    chunks c
    JOIN articles a ON a.page_id = c.page_id
    JOIN sections s ON s.id = c.section_id
"""


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    chunk_id: int
    page_id: int
    rev_id: int
    section_id: int
    ordinal: int
    text: str
    title: str
    canonical_url: str
    section_path: list[str]
    anchor: str | None
    anchor_verified: bool
    score: float


class Retriever(Protocol):
    """Pass ``query_vector`` to embed before a connection is taken from the pool."""

    async def retrieve(
        self,
        conn: AsyncConnection[Any],
        query: str,
        k: int,
        query_vector: list[float] | None = None,
    ) -> list[RetrievedChunk]: ...


async def _fetch_chunks(
    conn: AsyncConnection[Any], sql: str, params: Sequence[Any]
) -> list[RetrievedChunk]:
    async with conn.transaction(), conn.cursor(row_factory=class_row(RetrievedChunk)) as cur:
        await cur.execute(f"SET LOCAL hnsw.ef_search = {HNSW_EF_SEARCH}")
        await cur.execute("SET LOCAL hnsw.iterative_scan = 'relaxed_order'")
        await cur.execute(sql, params)
        return await cur.fetchall()


class VectorRetriever:
    """R1: nearest vectors."""

    def __init__(self, embeddings: EmbeddingClient) -> None:
        self._embeddings = embeddings

    async def retrieve(
        self,
        conn: AsyncConnection[Any],
        query: str,
        k: int,
        query_vector: list[float] | None = None,
    ) -> list[RetrievedChunk]:
        if k <= 0 or not query.strip():
            return []
        with wk_retrieval_duration_seconds.labels(strategy="R1").time():
            qvec = HalfVector(query_vector or await self._embeddings.embed_query(query))
            return await _fetch_chunks(
                conn,
                f"""
                SELECT {_PASSAGE_COLUMNS}, 1.0 - (c.embedding <=> %s) AS score
                FROM {_PASSAGE_TABLES}
                WHERE c.expires_at > now()
                ORDER BY c.embedding <=> %s
                LIMIT %s
                """,  # noqa: S608
                (qvec, qvec, k),
            )


class FtsRetriever:
    """R2: Postgres full-text search."""

    async def retrieve(
        self,
        conn: AsyncConnection[Any],
        query: str,
        k: int,
        query_vector: list[float] | None = None,
    ) -> list[RetrievedChunk]:
        if k <= 0 or not query.strip():
            return []
        with wk_retrieval_duration_seconds.labels(strategy="R2").time():
            return await _fetch_chunks(
                conn,
                f"""
                SELECT {_PASSAGE_COLUMNS}, ts_rank(c.tsv, q) AS score
                FROM {_PASSAGE_TABLES}, {_ANY_WORD_TSQUERY} query
                WHERE c.tsv @@ q
                  AND c.expires_at > now()
                ORDER BY score DESC, c.id
                LIMIT %s
                """,  # noqa: S608
                (query, k),
            )


class HybridRrfRetriever:
    """R3: joins both rankings (reciprocal rank fusion). The default."""

    def __init__(self, embeddings: EmbeddingClient) -> None:
        self._embeddings = embeddings

    async def retrieve(
        self,
        conn: AsyncConnection[Any],
        query: str,
        k: int,
        query_vector: list[float] | None = None,
    ) -> list[RetrievedChunk]:
        if k <= 0 or not query.strip():
            return []
        with wk_retrieval_duration_seconds.labels(strategy="R3").time():
            qvec = HalfVector(query_vector or await self._embeddings.embed_query(query))
            return await _fetch_chunks(
                conn,
                f"""
                WITH vec AS (
                    SELECT id, row_number() OVER (ORDER BY dist, id) AS r
                    FROM (
                        SELECT id, embedding <=> %s AS dist
                        FROM chunks
                        WHERE expires_at > now()
                        ORDER BY dist
                        LIMIT %s
                    ) v
                ),
                fts AS (
                    SELECT id, row_number() OVER (ORDER BY score DESC, id) AS r
                    FROM (
                        SELECT c.id, ts_rank(c.tsv, q) AS score
                        FROM chunks c, {_ANY_WORD_TSQUERY} query
                        WHERE c.tsv @@ q
                          AND c.expires_at > now()
                        ORDER BY score DESC, c.id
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
                SELECT {_PASSAGE_COLUMNS}, f.rrf_score AS score
                FROM {_PASSAGE_TABLES}
                JOIN fused f ON f.id = c.id
                ORDER BY f.rrf_score DESC, c.id ASC
                """,  # noqa: S608
                (qvec, CANDIDATE_LIMIT, query, CANDIDATE_LIMIT, RRF_K, k),
            )


class HybridNeighborRetriever:
    """R4: R3 plus the chunks next to the best hits in the same section."""

    def __init__(self, base: HybridRrfRetriever) -> None:
        self._base = base

    async def retrieve(
        self,
        conn: AsyncConnection[Any],
        query: str,
        k: int,
        query_vector: list[float] | None = None,
    ) -> list[RetrievedChunk]:
        with wk_retrieval_duration_seconds.labels(strategy="R4").time():
            hits = await self._base.retrieve(conn, query, k, query_vector)
            found = {hit.chunk_id: hit for hit in hits}
            for hit in hits[:R4_EXPAND_TOP_HITS]:
                neighbors = await _fetch_chunks(
                    conn,
                    f"""
                    SELECT {_PASSAGE_COLUMNS}, %s::float8 AS score
                    FROM {_PASSAGE_TABLES}
                    WHERE c.page_id = %s
                      AND c.rev_id = %s
                      AND c.section_id = %s
                      AND c.ordinal IN (%s, %s)
                      AND c.expires_at > now()
                    ORDER BY c.ordinal
                    """,  # noqa: S608
                    (
                        hit.score * 0.99,
                        hit.page_id,
                        hit.rev_id,
                        hit.section_id,
                        hit.ordinal - 1,
                        hit.ordinal + 1,
                    ),
                )
                for neighbor in neighbors:
                    found.setdefault(neighbor.chunk_id, neighbor)
            return list(found.values())


def build_retriever(strategy: str, embeddings: EmbeddingClient) -> Retriever:
    code = strategy.strip().upper()
    if code == "R1":
        return VectorRetriever(embeddings)
    if code == "R2":
        return FtsRetriever()
    if code == "R3":
        return HybridRrfRetriever(embeddings)
    if code == "R4":
        return HybridNeighborRetriever(HybridRrfRetriever(embeddings))
    raise ValueError(f"Unknown retrieval strategy: {strategy!r} (expected R1..R4)")
