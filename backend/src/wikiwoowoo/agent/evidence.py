"""Finds passages for the run and reads back the ones it has kept."""

from __future__ import annotations

import uuid

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.progress import emit_run_event, set_run_phase
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.text import one_line
from wikiwoowoo.llm.embeddings import EmbeddingError
from wikiwoowoo.retrieval.snapshots import (
    MAX_RUN_EVIDENCE,
    EvidenceItem,
    EvidenceSnapshotter,
    load_run_evidence,
)
from wikiwoowoo.retrieval.strategies import FtsRetriever

logger = get_logger(__name__)

MAX_QUERY_CHARS = 300
MAX_PASSAGES_PER_CALL = 12
MAX_RETRIEVE_CALLS_PER_RUN = 8


async def retrieve_passages(
    deps: AgentDeps,
    *,
    run_id: uuid.UUID,
    query: str,
    mode: str,
    k: int = 8,
    call_no: int = 1,
) -> list[EvidenceItem]:
    """Search all read articles for passages and keep a copy of them for this run."""
    query = one_line(query)[:MAX_QUERY_CHARS]
    if not query:
        return []
    k = max(1, min(MAX_PASSAGES_PER_CALL, k))
    retriever = deps.retriever_detailed if mode == "detailed" else deps.retriever_fast

    await set_run_phase(deps, run_id, "retrieving")
    vector: list[float] | None = None
    try:
        vector = await deps.embeddings.embed_query(query, run_id=run_id)
    except EmbeddingError:
        logger.warning("retrieval_uses_full_text_only", run_id=str(run_id))
        retriever = FtsRetriever()
    async with deps.pool.connection() as conn, conn.transaction():
        await conn.execute("SET TRANSACTION READ ONLY")
        chunks = await retriever.retrieve(conn, query, k, vector)

    items: list[EvidenceItem] = []
    if chunks:
        async with deps.pool.connection() as conn, conn.transaction():
            items = await EvidenceSnapshotter().snapshot(
                conn, run_id=run_id, chunks=chunks, query=query
            )

    await emit_run_event(
        deps,
        run_id,
        event_key=f"retrieve:{call_no}",
        event_type="retrieval.completed",
        visibility="detail",
        phase="retrieving",
        headline=None,
        payload={
            "query": query,
            "k": k,
            "returned": len(items),
            "labels": [item.label for item in items],
        },
    )
    return items


async def load_evidence(deps: AgentDeps, *, run_id: uuid.UUID, limit: int) -> list[EvidenceItem]:
    async with deps.pool.connection() as conn:
        items = await load_run_evidence(conn, run_id=run_id, limit=limit)
        await conn.commit()
    return items


async def load_evidence_by_label(deps: AgentDeps, run_id: uuid.UUID) -> dict[str, EvidenceItem]:
    items = await load_evidence(deps, run_id=run_id, limit=MAX_RUN_EVIDENCE)
    return {item.label: item for item in items}
