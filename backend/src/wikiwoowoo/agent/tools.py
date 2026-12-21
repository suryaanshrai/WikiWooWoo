"""Agent tool execution, SEC-3 allowlist, budget ledger wiring, and DB helpers (M5)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from wikiwoowoo.core.config import Settings
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import ledger as ledger_repo
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.llm.embeddings import EmbeddingClient, EmbeddingError
from wikiwoowoo.llm.gateway import ModelGateway
from wikiwoowoo.llm.tracing import LangfuseTracer
from wikiwoowoo.retrieval.snapshots import EvidenceItem, EvidenceSnapshotter, load_run_evidence
from wikiwoowoo.retrieval.strategies import FtsRetriever, Retriever
from wikiwoowoo.sources.wikimedia import WikimediaClient, WikimediaError

logger = get_logger(__name__)

MAX_SEARCH_QUERY_CHARS = 300
MAX_LOOKUP_TITLES = 20
MAX_LOOKUP_TITLE_CHARS = 200
MAX_CANDIDATE_OVERVIEW_CHARS = 300
MAX_RETRIEVE_K = 12
MAX_RETRIEVE_CALLS_PER_RUN = 8


@dataclass(slots=True)
class AgentDeps:
    """Shared worker-lifetime dependencies injected into compiled agent graphs."""

    pool: Any
    wikimedia: WikimediaClient
    ingestion: IngestionPipeline
    embeddings: EmbeddingClient
    retriever_fast: Retriever
    retriever_detailed: Retriever
    gateway: ModelGateway
    settings: Settings
    tracer: LangfuseTracer | None = None
    snapshotter: EvidenceSnapshotter | None = None
    checkpointer: Any | None = None


def _strip_ctrl(text: str) -> str:
    """One clean line: line breaks and tabs become spaces so that words do not join."""
    spaced = " ".join(text.split())
    return "".join(ch for ch in spaced if ch >= " " and ch != "\x7f").strip()


def validate_search_query(query: str) -> str:
    """Validate and normalize a Wikipedia search query (1..300 chars, SEC-3)."""
    cleaned = _strip_ctrl(query)
    if not cleaned:
        raise ValueError("search query must be non-empty")
    return cleaned[:MAX_SEARCH_QUERY_CHARS]


def validate_lookup_titles(titles: Sequence[str]) -> list[str]:
    """Validate lookup titles list (1..20 entries, each <=200 chars, SEC-3)."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in titles:
        cleaned = _strip_ctrl(str(raw))[:MAX_LOOKUP_TITLE_CHARS]
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            out.append(cleaned)
        if len(out) >= MAX_LOOKUP_TITLES:
            break
    return out


def is_candidate_allowed(
    candidates: Sequence[Mapping[str, Any]],
    *,
    page_id: int | None = None,
    title: str | None = None,
) -> Mapping[str, Any] | None:
    """Enforce SEC-3 allowlist: fetched article must exist in run's seen candidates.

    Rejects arbitrary URLs, unseen ``page_id`` values, and unannounced titles.
    """
    if title is not None:
        stripped = title.strip()
        if stripped.startswith(("http://", "https://", "//")):
            return None
        norm_title = stripped.lower().replace("_", " ")
    else:
        norm_title = ""

    if page_id is not None and page_id > 0:
        for cand in candidates:
            if cand.get("page_id") is not None and int(cand["page_id"]) == int(page_id):
                return cand
    if norm_title:
        for cand in candidates:
            cand_title = str(cand.get("title") or "").strip().lower().replace("_", " ")
            if cand_title and cand_title == norm_title:
                return cand
    return None


def _candidate_to_state_dict(
    *,
    rank: int,
    page_id: int | None,
    title: str,
    description: str,
    overview: str,
    is_disambiguation: bool,
    latest_rev_id: int | None,
    length_bytes: int | None,
    url: str,
    in_collection: dict[str, Any] | None,
    source: str,
) -> dict[str, Any]:
    return {
        "rank": rank,
        "page_id": page_id,
        "title": title,
        "description": description[:200],
        "overview": overview[:MAX_CANDIDATE_OVERVIEW_CHARS],
        "is_disambiguation": bool(is_disambiguation),
        "latest_rev_id": latest_rev_id,
        "length_bytes": length_bytes,
        "url": url,
        "in_collection": in_collection,
        "source": source,
    }


async def emit_run_event(
    deps: AgentDeps,
    run_id: uuid.UUID,
    *,
    event_key: str,
    event_type: str,
    visibility: str,
    phase: str | None,
    headline: str | None,
    payload: dict[str, Any],
) -> None:
    """Persist an idempotent run event in its own short transaction."""
    vis = "headline" if visibility == "headline" else "detail"
    try:
        async with deps.pool.connection() as conn:
            await events_repo.append_event(
                conn,
                run_id,
                event_key=event_key,
                event_type=event_type,
                visibility=vis,  # type: ignore[arg-type]
                phase=phase,
                headline=headline,
                payload=payload,
            )
            await conn.commit()
    except Exception as exc:
        logger.warning(
            "agent_emit_event_failed",
            run_id=str(run_id),
            event_key=event_key,
            error_type=type(exc).__name__,
        )


async def set_run_phase(deps: AgentDeps, run_id: uuid.UUID, phase: str) -> None:
    """Update advisory ``runs.phase`` while the run is ``running``."""
    try:
        async with deps.pool.connection() as conn:
            await conn.execute(
                "UPDATE runs SET phase = %s WHERE id = %s AND status = 'running'",
                (phase, run_id),
            )
            await conn.commit()
    except Exception as exc:
        logger.warning(
            "agent_set_phase_failed",
            run_id=str(run_id),
            phase=phase,
            error_type=type(exc).__name__,
        )


async def get_run_budget_snapshot(deps: AgentDeps, run_id: uuid.UUID) -> dict[str, Any]:
    """Read authoritative budget counters from Postgres ``runs`` row."""
    async with deps.pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT searches_used, fetches_used, fetch_failures, lookups_used,
                   cost_usd, cost_cap_usd
            FROM runs
            WHERE id = %s
            """,
            (run_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return {
            "searches_used": 0,
            "fetches_used": 0,
            "fetch_failures": 0,
            "lookups_used": 0,
            "cost_usd": 0.0,
            "cost_cap_usd": float(deps.settings.RUN_COST_CAP_USD),
        }
    return {
        "searches_used": int(row["searches_used"]),
        "fetches_used": int(row["fetches_used"]),
        "fetch_failures": int(row["fetch_failures"]),
        "lookups_used": int(row["lookups_used"]),
        "cost_usd": float(row["cost_usd"]),
        "cost_cap_usd": float(row["cost_cap_usd"]),
    }


async def emit_budget_updated(deps: AgentDeps, run_id: uuid.UUID, *, suffix: str) -> dict[str, Any]:
    snap = await get_run_budget_snapshot(deps, run_id)
    await emit_run_event(
        deps,
        run_id,
        event_key=f"budget:{suffix}",
        event_type="budget.updated",
        visibility="detail",
        phase=None,
        headline=None,
        payload=snap,
    )
    return snap


async def exec_search_wikipedia(
    deps: AgentDeps,
    *,
    run_id: uuid.UUID,
    unit_key: str,
    query: str,
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Execute one budgeted ``search_wikipedia`` unit with crash-safe replay."""
    try:
        clean_query = validate_search_query(query)
    except ValueError:
        snap = await get_run_budget_snapshot(deps, run_id)
        return "invalid_query", [], snap

    async with deps.pool.connection() as conn:
        async with conn.transaction():
            res = await ledger_repo.reserve_search(conn, run_id=run_id, unit_key=unit_key)

    if not res.allowed:
        snap = await get_run_budget_snapshot(deps, run_id)
        return "budget_exhausted", [], snap

    # Replay cached result on resume after crash (never hits Wikipedia twice).
    if res.is_replay and res.state in ("succeeded", "failed") and res.result is not None:
        cached_cands = list(res.result.get("candidates") or [])
        snap = await get_run_budget_snapshot(deps, run_id)
        return res.state, cached_cands, snap

    await set_run_phase(deps, run_id, "searching")

    async def _on_waiting(waited_s: float) -> None:
        await set_run_phase(deps, run_id, "waiting_wikipedia")
        await emit_run_event(
            deps,
            run_id,
            event_key=f"wiki:waiting:{unit_key}",
            event_type="wikipedia.waiting",
            visibility="headline",
            phase="waiting_wikipedia",
            headline="Waiting for Wikipedia",
            payload={"unit_key": unit_key, "waited_seconds": round(waited_s, 2)},
        )

    async def _on_tavily(waited_s: float) -> None:
        await emit_run_event(
            deps,
            run_id,
            event_key=f"wiki:fallback:{unit_key}",
            event_type="wikipedia.fallback_used",
            visibility="headline",
            phase="searching",
            headline="Using backup search for Wikipedia",
            payload={
                "unit_key": unit_key,
                "provider": "tavily",
                "waited_seconds": round(waited_s, 2),
            },
        )

    try:
        sr = await deps.wikimedia.search(
            clean_query,
            limit=deps.settings.SEARCH_CANDIDATES,
            run_id=run_id,
            on_waiting=_on_waiting,
            on_tavily_fallback=_on_tavily,
        )
        page_ids = [int(c.page_id) for c in sr.candidates if c.page_id is not None]
        in_col_map: dict[int, dict[str, Any]] = {}
        if page_ids:
            async with deps.pool.connection() as conn:
                in_col_map = await collection_repo.lookup_collection_status(conn, page_ids)
                await conn.commit()

        cand_dicts = [
            _candidate_to_state_dict(
                rank=c.rank,
                page_id=c.page_id,
                title=c.title,
                description=c.description,
                overview=c.overview,
                is_disambiguation=c.is_disambiguation,
                latest_rev_id=c.latest_rev_id,
                length_bytes=c.length_bytes,
                url=c.url,
                in_collection=in_col_map.get(c.page_id)
                if c.page_id is not None
                else c.in_collection,
                source=c.source,
            )
            for c in sr.candidates
        ]
        async with deps.pool.connection() as conn:
            async with conn.transaction():
                await ledger_repo.settle_search(
                    conn,
                    run_id=run_id,
                    unit_key=unit_key,
                    succeeded=True,
                    result={"query": clean_query, "route": sr.route, "candidates": cand_dicts},
                )
        await emit_run_event(
            deps,
            run_id,
            event_key=f"search:{unit_key}:done",
            event_type="search.completed",
            visibility="headline",
            phase="searching",
            headline=f"Searched Wikipedia for '{clean_query[:60]}'",
            payload={
                "unit_key": unit_key,
                "query": clean_query,
                "route": sr.route,
                "candidate_count": len(cand_dicts),
            },
        )
        snap = await emit_budget_updated(deps, run_id, suffix=f"search:{unit_key}")
        return "succeeded", cand_dicts, snap
    except Exception as exc:
        reason = exc.reason if isinstance(exc, WikimediaError) else "internal_error"
        logger.warning("search_failed", run_id=str(run_id), error_type=type(exc).__name__)
        async with deps.pool.connection() as conn:
            async with conn.transaction():
                await ledger_repo.settle_search(
                    conn,
                    run_id=run_id,
                    unit_key=unit_key,
                    succeeded=False,
                    result={"query": clean_query, "candidates": []},
                    reason=reason,
                )
        await emit_run_event(
            deps,
            run_id,
            event_key=f"search:{unit_key}:failed",
            event_type="search.failed",
            visibility="headline",
            phase="searching",
            headline=f"Wikipedia search failed for '{clean_query[:60]}'",
            payload={"unit_key": unit_key, "query": clean_query, "reason": reason},
        )
        snap = await emit_budget_updated(deps, run_id, suffix=f"search:{unit_key}:fail")
        return "failed", [], snap


async def exec_lookup_titles(
    deps: AgentDeps,
    *,
    run_id: uuid.UUID,
    titles: Sequence[str],
) -> tuple[str, list[dict[str, Any]]]:
    """Execute one free budgeted ``lookup_titles`` unit (max 3/run, D-50)."""
    clean_titles = validate_lookup_titles(titles)
    if not clean_titles:
        return "empty", []

    async with deps.pool.connection() as conn:
        async with conn.transaction():
            res = await ledger_repo.reserve_lookup(conn, run_id=run_id, titles=clean_titles)

    if not res.allowed:
        return "budget_exhausted", []
    if res.is_replay and res.state in ("succeeded", "failed") and res.result is not None:
        return res.state, list(res.result.get("entries") or [])

    try:
        entries = await deps.wikimedia.lookup_titles(clean_titles, run_id=run_id)
        entry_dicts = [
            {
                "requested_title": e.requested_title,
                "page_id": e.page_id,
                "title": e.title,
                "canonical_url": e.canonical_url,
                "latest_rev_id": e.latest_rev_id,
                "length_bytes": e.length_bytes,
                "description": e.description,
                "overview": e.overview[:MAX_CANDIDATE_OVERVIEW_CHARS],
                "is_disambiguation": e.is_disambiguation,
                "missing": e.missing,
            }
            for e in entries
        ]
        async with deps.pool.connection() as conn:
            async with conn.transaction():
                await ledger_repo.settle_lookup(
                    conn,
                    run_id=run_id,
                    unit_key=res.unit_key,
                    succeeded=True,
                    result={"entries": entry_dicts},
                )
        return "succeeded", entry_dicts
    except WikimediaError as exc:
        async with deps.pool.connection() as conn:
            async with conn.transaction():
                await ledger_repo.settle_lookup(
                    conn,
                    run_id=run_id,
                    unit_key=res.unit_key,
                    succeeded=False,
                    result={"entries": []},
                    reason=exc.reason,
                )
        return "failed", []


async def lookup_candidates(
    deps: AgentDeps, entries: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Turn title lookup entries into candidates, so the run may read them (SEC-3 allowlist)."""
    page_ids = [int(e["page_id"]) for e in entries if e.get("page_id")]
    in_collection: dict[int, dict[str, Any]] = {}
    if page_ids:
        async with deps.pool.connection() as conn:
            in_collection = await collection_repo.lookup_collection_status(conn, page_ids)
            await conn.commit()
    return [
        _candidate_to_state_dict(
            rank=rank,
            page_id=int(e["page_id"]),
            title=str(e["title"]),
            description=str(e.get("description") or ""),
            overview=str(e.get("overview") or ""),
            is_disambiguation=bool(e.get("is_disambiguation")),
            latest_rev_id=e.get("latest_rev_id"),
            length_bytes=e.get("length_bytes"),
            url=str(e.get("canonical_url") or ""),
            in_collection=in_collection.get(int(e["page_id"])),
            source="lookup",
        )
        for rank, e in enumerate(entries, 1)
        if e.get("page_id")
    ]


async def _article_not_read(
    deps: AgentDeps,
    run_id: uuid.UUID,
    *,
    status: str,
    page_id: int | None,
    title: str,
    reason: str | None,
) -> dict[str, Any]:
    """Show why an article was not read (NFR-4) and build its outcome."""
    failed = status == "failed"
    await emit_run_event(
        deps,
        run_id,
        event_key=f"fetch:{status}:{page_id or title[:64]}",
        event_type="fetch.failed" if failed else "fetch.skipped",
        visibility="headline" if failed else "detail",
        phase="reading",
        headline=f"Could not read '{title[:60]}'" if failed else None,
        payload={"page_id": page_id, "title": title, "reason": reason},
    )
    return {
        "page_id": page_id or 0,
        "rev_id": None,
        "title": title,
        "status": status,
        "reason": reason,
        "section_outline": [],
        "chunk_count": 0,
        "truncated": False,
        "budget_consumed": False,
    }


async def _load_section_outline(deps: AgentDeps, page_id: int) -> list[str]:
    async with deps.pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT path
            FROM sections
            WHERE page_id = %s
            ORDER BY ordinal ASC
            LIMIT 20
            """,
            (page_id,),
        )
        rows = await cur.fetchall()
    return [" > ".join(str(p) for p in r["path"]) for r in rows if r.get("path")]


async def exec_fetch_article(
    deps: AgentDeps,
    *,
    run_id: uuid.UUID,
    page_id: int | None,
    title: str | None,
    candidates: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Fetch or reuse one allowlisted article. NEVER raises (Send branch safety, 6.11)."""
    try:
        matched = is_candidate_allowed(candidates, page_id=page_id, title=title)
        if matched is None:
            return await _article_not_read(
                deps,
                run_id,
                status="skipped",
                page_id=page_id,
                title=str(title or ""),
                reason="not_in_candidates",
            )

        resolved_pid = matched.get("page_id")
        resolved_title = str(matched.get("title") or title or "")
        resolved_url = str(matched.get("url") or "")
        resolved_rev = matched.get("latest_rev_id")
        length_bytes = matched.get("length_bytes")
        is_disambig = bool(matched.get("is_disambiguation", False))

        # Resolve Tavily fallback candidate page_id/rev_id at fetch time (D-79 C-7).
        if resolved_pid is None or resolved_rev is None:
            try:
                entries = await deps.wikimedia.lookup_titles([resolved_title], run_id=run_id)
            except WikimediaError as exc:
                return await _article_not_read(
                    deps,
                    run_id,
                    status="failed",
                    page_id=None,
                    title=resolved_title,
                    reason=exc.reason,
                )
            if not entries or entries[0].missing or entries[0].page_id is None:
                return await _article_not_read(
                    deps,
                    run_id,
                    status="skipped",
                    page_id=None,
                    title=resolved_title,
                    reason="not_found",
                )
            entry = entries[0]
            resolved_pid = entry.page_id
            resolved_title = entry.title or resolved_title
            resolved_url = entry.canonical_url or resolved_url
            resolved_rev = entry.latest_rev_id or 0
            length_bytes = entry.length_bytes
            is_disambig = entry.is_disambiguation

        assert resolved_pid is not None
        pid = int(resolved_pid)
        rev_id = int(resolved_rev or 0)

        # Pre-download skips (zero budget)
        skip_reason: str | None = None
        if is_disambig:
            skip_reason = "disambiguation"
        elif (
            length_bytes is not None
            and int(length_bytes) > deps.settings.MAX_ARTICLE_WIKITEXT_BYTES
        ):
            skip_reason = "too_large"

        if skip_reason is not None:
            async with deps.pool.connection() as conn:
                await collection_repo.link_run_article(
                    conn,
                    run_id=run_id,
                    page_id=pid,
                    relation="skipped",
                    title=resolved_title,
                    url=resolved_url,
                    rev_id=rev_id or None,
                    reason=skip_reason,
                )
                await conn.commit()
            return await _article_not_read(
                deps,
                run_id,
                status="skipped",
                page_id=pid,
                title=resolved_title,
                reason=skip_reason,
            )

        await set_run_phase(deps, run_id, "reading")

        async def _reserve_fetch() -> bool:
            async with deps.pool.connection() as conn:
                async with conn.transaction():
                    r = await ledger_repo.reserve_fetch(conn, run_id=run_id, page_id=pid)
                    return r.allowed

        async def _settle_fetch(succeeded: bool, reason: str | None) -> None:
            async with deps.pool.connection() as conn:
                async with conn.transaction():
                    await ledger_repo.settle_fetch(
                        conn,
                        run_id=run_id,
                        page_id=pid,
                        succeeded=succeeded,
                        reason=reason,
                        result={"page_id": pid, "title": resolved_title},
                    )

        async def _on_waiting(_page_id: int) -> None:
            await emit_run_event(
                deps,
                run_id,
                event_key=f"article:{pid}:wait",
                event_type="article.waiting",
                visibility="detail",
                phase="reading",
                headline=f"Another research run is reading '{resolved_title[:60]}'",
                payload={"page_id": pid, "title": resolved_title},
            )

        outcome = await deps.ingestion.ensure_article(
            run_id=run_id,
            page_id=pid,
            rev_id=rev_id,
            title=resolved_title,
            canonical_url=resolved_url,
            length_bytes=int(length_bytes) if length_bytes is not None else None,
            reserve_fetch=_reserve_fetch,
            settle_fetch=_settle_fetch,
            on_waiting=_on_waiting,
        )

        outline: list[str] = []
        if outcome.status in ("added", "reused"):
            outline = await _load_section_outline(deps, pid)
            ev_type = "article.added" if outcome.status == "added" else "article.reused"
            verb = "Read" if outcome.status == "added" else "Reused"
            await emit_run_event(
                deps,
                run_id,
                event_key=f"article:{outcome.status}:{pid}",
                event_type=ev_type,
                visibility="headline",
                phase="reading",
                headline=f"{verb} '{outcome.title[:60]}'",
                payload={
                    "page_id": pid,
                    "rev_id": outcome.rev_id,
                    "title": outcome.title,
                    "chunk_count": outcome.chunk_count,
                    "truncated": outcome.truncated,
                },
            )
        else:
            await _article_not_read(
                deps,
                run_id,
                status=outcome.status,
                page_id=pid,
                title=outcome.title,
                reason=outcome.reason,
            )

        await emit_budget_updated(deps, run_id, suffix=f"fetch:{pid}")
        return {
            "page_id": pid,
            "rev_id": outcome.rev_id,
            "title": outcome.title,
            "status": outcome.status,
            "reason": outcome.reason,
            "section_outline": outline,
            "chunk_count": outcome.chunk_count,
            "truncated": outcome.truncated,
            "budget_consumed": outcome.budget_consumed,
        }
    except Exception as exc:
        logger.warning(
            "fetch_article_branch_caught_error",
            run_id=str(run_id),
            page_id=page_id,
            title=title,
            error_type=type(exc).__name__,
        )
        known = is_candidate_allowed(candidates, page_id=page_id, title=title) or {}
        return await _article_not_read(
            deps,
            run_id,
            status="failed",
            page_id=page_id,
            title=str(known.get("title") or title or f"page {page_id}"),
            reason="upstream_error",
        )


async def exec_retrieve_passages(
    deps: AgentDeps,
    *,
    run_id: uuid.UUID,
    query: str,
    mode: str,
    k: int = 8,
    call_idx: int = 1,
) -> list[EvidenceItem]:
    """Retrieve passages over unexpired collection and snapshot into ``run_evidence``."""
    clean_query = _strip_ctrl(query)[:MAX_SEARCH_QUERY_CHARS]
    if not clean_query:
        return []
    clamped_k = max(1, min(MAX_RETRIEVE_K, int(k)))
    retriever = deps.retriever_detailed if mode == "detailed" else deps.retriever_fast
    snapshotter = deps.snapshotter or EvidenceSnapshotter()

    await set_run_phase(deps, run_id, "retrieving")
    vector: list[float] | None = None
    try:
        vector = await deps.embeddings.embed_query(clean_query, run_id=run_id)
    except EmbeddingError:
        logger.warning("retrieval_uses_full_text_only", run_id=str(run_id))
        retriever = FtsRetriever()
    async with deps.pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("SET TRANSACTION READ ONLY")
            chunks = await retriever.retrieve(conn, clean_query, clamped_k, vector)

    items: list[EvidenceItem] = []
    if chunks:
        async with deps.pool.connection() as conn:
            async with conn.transaction():
                items = await snapshotter.snapshot(
                    conn, run_id=run_id, chunks=chunks, query=clean_query
                )

    await emit_run_event(
        deps,
        run_id,
        event_key=f"retrieve:{call_idx}",
        event_type="retrieval.completed",
        visibility="detail",
        phase="retrieving",
        headline=None,
        payload={
            "query": clean_query,
            "k": clamped_k,
            "returned": len(items),
            "labels": [i.label for i in items],
        },
    )
    return items


async def load_evidence_for_write(
    deps: AgentDeps,
    *,
    run_id: uuid.UUID,
    limit: int,
) -> list[EvidenceItem]:
    """Load snapshotted evidence strictly from ``run_evidence``."""
    async with deps.pool.connection() as conn:
        items = await load_run_evidence(conn, run_id=run_id, limit=limit)
        await conn.commit()
    return items


async def load_all_run_evidence_map(
    deps: AgentDeps,
    *,
    run_id: uuid.UUID,
) -> dict[str, EvidenceItem]:
    items = await load_evidence_for_write(deps, run_id=run_id, limit=40)
    return {ev.label: ev for ev in items}


def normalize_topic_label(raw: str) -> str:
    return " ".join(raw.lower().strip().split())[:100]


async def persist_phase0_metadata(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    user_id: uuid.UUID,
    sub_questions: Sequence[Mapping[str, Any]],
    sq_coverage: Mapping[str, str],
    cited_articles: Sequence[Mapping[str, Any]],
    topics: Sequence[str],
) -> None:
    """Persist ``sub_questions``, ``run_articles(cited)``, and Phase 0 ``topics``/``run_topics``."""
    for sq in sub_questions:
        sq_id = str(sq.get("sq_id") or "").strip()
        sq_text = str(sq.get("text") or "").strip()
        if not sq_id or not sq_text:
            continue
        cov = sq_coverage.get(sq_id)
        if cov not in ("covered", "partial", "missing"):
            cov = None
        await conn.execute(
            """
            INSERT INTO sub_questions (run_id, sq_id, text, coverage)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (run_id, sq_id) DO UPDATE
                SET text = EXCLUDED.text,
                    coverage = COALESCE(EXCLUDED.coverage, sub_questions.coverage)
            """,
            (run_id, sq_id, sq_text, cov),
        )

    for art in cited_articles:
        pid = int(art["page_id"])
        await collection_repo.link_run_article(
            conn,
            run_id=run_id,
            page_id=pid,
            relation="cited",
            title=str(art["title"]),
            url=str(art["url"]),
            rev_id=int(art["rev_id"]) if art.get("rev_id") is not None else None,
        )

    seen_norms: set[str] = set()
    for raw_topic in topics[:5]:
        label = _strip_ctrl(str(raw_topic))[:100]
        norm = normalize_topic_label(label)
        if not norm or norm in seen_norms:
            continue
        seen_norms.add(norm)
        tid = new_uuid7()
        t_cur = await conn.execute(
            """
            INSERT INTO topics (id, user_id, label, norm_label)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (user_id, norm_label) DO UPDATE
                SET label = topics.label
            RETURNING id
            """,
            (tid, user_id, label, norm),
        )
        t_row = await t_cur.fetchone()
        if t_row is not None:
            await conn.execute(
                """
                INSERT INTO run_topics (run_id, topic_id, weight)
                VALUES (%s, %s, 1.0)
                ON CONFLICT (run_id, topic_id) DO NOTHING
                """,
                (run_id, t_row["id"]),
            )
