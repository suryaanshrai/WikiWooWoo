"""Finds passages for the run and reads back the ones it has kept."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from itertools import zip_longest

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.plan import MAX_LOOKUP_CHARS
from wikiwoowoo.agent.progress import emit_run_event, set_run_phase
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.text import one_line
from wikiwoowoo.llm.embeddings import EmbeddingError
from wikiwoowoo.llm.tracing import observe
from wikiwoowoo.retrieval.snapshots import EvidenceItem, load_run_evidence, snapshot_evidence
from wikiwoowoo.retrieval.strategies import FtsRetriever

logger = get_logger(__name__)

MAX_PASSAGES_PER_LOOKUP = 12


async def _embed(deps: AgentDeps, query: str, run_id: uuid.UUID) -> list[float] | None:
    try:
        return await deps.embeddings.embed_query(query, run_id=run_id)
    except EmbeddingError:
        logger.warning("retrieval_uses_full_text_only", run_id=str(run_id))
        return None


async def look_up(
    deps: AgentDeps,
    *,
    run_id: uuid.UUID,
    queries: Sequence[str],
    limit: int,
    mode: str,
    calls_before: int,
) -> list[str]:
    """Search the stored articles once per query; return the labels of up to ``limit`` passages.

    The queries share the limit, so that no part of a question crowds out another one.
    """
    queries = [q for q in (one_line(query)[:MAX_LOOKUP_CHARS] for query in queries) if q]
    await set_run_phase(deps, run_id, "retrieving")
    k = max(1, min(MAX_PASSAGES_PER_LOOKUP, limit // max(1, len(queries))))
    vectors = await asyncio.gather(*(_embed(deps, query, run_id) for query in queries))
    found: list[list[str]] = []
    for call_no, (query, vector) in enumerate(zip(queries, vectors, strict=True), calls_before + 1):
        retriever = deps.retriever_detailed if mode == "detailed" else deps.retriever_fast
        if vector is None:
            retriever = FtsRetriever()
        with observe("retrieve_passages", "retriever", input={"query": query, "k": k}) as step:
            async with deps.pool.connection() as conn, conn.transaction():
                await conn.execute("SET TRANSACTION READ ONLY")
                chunks = await retriever.retrieve(conn, query, k, vector)
            step.update(
                output=[
                    {"title": c.title, "section": c.section_path, "score": c.score, "text": c.text}
                    for c in chunks
                ]
            )
        async with deps.pool.connection() as conn, conn.transaction():
            items = await snapshot_evidence(conn, run_id=run_id, chunks=chunks, query=query)
        labels = [item.label for item in items]
        found.append(labels)
        await emit_run_event(
            deps,
            run_id,
            event_key=f"retrieve:{call_no}",
            event_type="retrieval.completed",
            visibility="detail",
            phase="retrieving",
            headline=None,
            payload={"query": query, "k": k, "returned": len(labels), "labels": labels},
        )
    # The best passage of every query first, then the second best, and so on.
    by_rank = [label for rank in zip_longest(*found) for label in rank if label]
    return list(dict.fromkeys(by_rank))[:limit]


async def load_evidence(
    deps: AgentDeps, run_id: uuid.UUID, labels: Sequence[str] | None = None
) -> list[EvidenceItem]:
    """The passages with these labels in reading order, or all passages of the run."""
    async with deps.pool.connection() as conn:
        items = await load_run_evidence(conn, run_id=run_id, labels=labels)
    return items


async def load_evidence_by_label(deps: AgentDeps, run_id: uuid.UUID) -> dict[str, EvidenceItem]:
    return {item.label: item for item in await load_evidence(deps, run_id)}
