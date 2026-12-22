"""Wikipedia search and title lookup, within the budget of the run."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.progress import (
    RunBudget,
    announce_budget,
    emit_run_event,
    read_budget,
    set_run_phase,
)
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.text import one_line
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.db.repos import tool_budget
from wikiwoowoo.sources.wiki_http import WikimediaError
from wikiwoowoo.sources.wikimedia import SearchResult

logger = get_logger(__name__)

MAX_SEARCH_QUERY_CHARS = 300
MAX_LOOKUP_TITLES = 20
MAX_LOOKUP_TITLE_CHARS = 200
MAX_DESCRIPTION_CHARS = 200
MAX_OVERVIEW_CHARS = 300


def validate_search_query(query: str) -> str:
    cleaned = one_line(query)
    if not cleaned:
        raise ValueError("search query must be non-empty")
    return cleaned[:MAX_SEARCH_QUERY_CHARS]


def validate_lookup_titles(titles: Sequence[str]) -> list[str]:
    """Drop empty and repeated titles and keep the first 20."""
    unique: dict[str, str] = {}
    for title in titles:
        cleaned = one_line(title)[:MAX_LOOKUP_TITLE_CHARS]
        if cleaned:
            unique.setdefault(cleaned.lower(), cleaned)
    return list(unique.values())[:MAX_LOOKUP_TITLES]


async def search_wikipedia(
    deps: AgentDeps, *, run_id: uuid.UUID, unit_key: str, query: str
) -> tuple[str, list[dict[str, Any]], RunBudget]:
    """Do one search and return ``(status, candidates, budget)``.

    After a crash the same ``unit_key`` returns the stored result and does not search again.
    """
    try:
        query = validate_search_query(query)
    except ValueError:
        return "invalid_query", [], await read_budget(deps, run_id)

    async with deps.pool.connection() as conn, conn.transaction():
        unit = await tool_budget.reserve_search(conn, run_id=run_id, unit_key=unit_key)
    if not unit.allowed:
        return "budget_exhausted", [], await read_budget(deps, run_id)
    if unit.is_replay and unit.result is not None:
        candidates = list(unit.result.get("candidates") or [])
        return unit.state, candidates, await read_budget(deps, run_id)

    await set_run_phase(deps, run_id, "searching")
    try:
        found = await _search_and_tell_waits(deps, run_id, unit_key, query)
        candidates = await _add_collection_status(deps, [asdict(c) for c in found.candidates])
        await _settle_search(
            deps,
            run_id,
            unit_key,
            result={"query": query, "route": found.route, "candidates": candidates},
        )
        await emit_run_event(
            deps,
            run_id,
            event_key=f"search:{unit_key}:done",
            event_type="search.completed",
            visibility="headline",
            phase="searching",
            headline=f"Searched Wikipedia for '{query[:60]}'",
            payload={
                "unit_key": unit_key,
                "query": query,
                "route": found.route,
                "candidate_count": len(candidates),
            },
        )
        budget = await announce_budget(deps, run_id, suffix=f"search:{unit_key}")
        return "succeeded", candidates, budget
    except Exception as exc:
        reason = exc.reason if isinstance(exc, WikimediaError) else "internal_error"
        logger.warning("search_failed", run_id=str(run_id), error_type=type(exc).__name__)
        await _settle_search(
            deps, run_id, unit_key, result={"query": query, "candidates": []}, failure=reason
        )
        await emit_run_event(
            deps,
            run_id,
            event_key=f"search:{unit_key}:failed",
            event_type="search.failed",
            visibility="headline",
            phase="searching",
            headline=f"Wikipedia search failed for '{query[:60]}'",
            payload={"unit_key": unit_key, "query": query, "reason": reason},
        )
        budget = await announce_budget(deps, run_id, suffix=f"search:{unit_key}:fail")
        return "failed", [], budget


async def _search_and_tell_waits(
    deps: AgentDeps, run_id: uuid.UUID, unit_key: str, query: str
) -> SearchResult:
    async def on_waiting(waited_seconds: float) -> None:
        await set_run_phase(deps, run_id, "waiting_wikipedia")
        await emit_run_event(
            deps,
            run_id,
            event_key=f"wiki:waiting:{unit_key}",
            event_type="wikipedia.waiting",
            visibility="headline",
            phase="waiting_wikipedia",
            headline="Waiting for Wikipedia",
            payload={"unit_key": unit_key, "waited_seconds": round(waited_seconds, 2)},
        )

    async def on_backup_search(waited_seconds: float) -> None:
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
                "waited_seconds": round(waited_seconds, 2),
            },
        )

    return await deps.wikimedia.search(
        query,
        limit=deps.settings.SEARCH_CANDIDATES,
        run_id=run_id,
        on_waiting=on_waiting,
        on_tavily_fallback=on_backup_search,
    )


async def _settle_search(
    deps: AgentDeps,
    run_id: uuid.UUID,
    unit_key: str,
    *,
    result: dict[str, Any],
    failure: str | None = None,
) -> None:
    async with deps.pool.connection() as conn, conn.transaction():
        await tool_budget.settle_unit(
            conn,
            kind="search",
            run_id=run_id,
            unit_key=unit_key,
            succeeded=failure is None,
            result=result,
            reason=failure,
        )


async def lookup_titles(
    deps: AgentDeps, *, run_id: uuid.UUID, titles: Sequence[str]
) -> tuple[str, list[dict[str, Any]]]:
    """Look up what the titles stand for and return ``(status, entries)``."""
    titles = validate_lookup_titles(titles)
    if not titles:
        return "empty", []

    async with deps.pool.connection() as conn, conn.transaction():
        unit = await tool_budget.reserve_lookup(conn, run_id=run_id, titles=titles)
    if not unit.allowed:
        return "budget_exhausted", []
    if unit.is_replay and unit.result is not None:
        return unit.state, list(unit.result.get("entries") or [])

    entries: list[dict[str, Any]] = []
    failure: str | None = None
    try:
        for entry in await deps.wikimedia.lookup_titles(titles, run_id=run_id):
            fields = asdict(entry)
            entries.append({**fields, "overview": entry.overview[:MAX_OVERVIEW_CHARS]})
    except WikimediaError as exc:
        failure = exc.reason
    async with deps.pool.connection() as conn, conn.transaction():
        await tool_budget.settle_unit(
            conn,
            kind="lookup",
            run_id=run_id,
            unit_key=unit.unit_key,
            succeeded=failure is None,
            result={"entries": entries},
            reason=failure,
        )
    return "failed" if failure else "succeeded", entries


async def lookup_candidates(
    deps: AgentDeps, entries: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Turn title lookup entries into candidates, so the run may read them."""
    return await _add_collection_status(
        deps,
        [
            {
                "rank": rank,
                "page_id": entry["page_id"],
                "title": entry["title"],
                "description": entry.get("description") or "",
                "overview": entry.get("overview") or "",
                "is_disambiguation": bool(entry.get("is_disambiguation")),
                "latest_rev_id": entry.get("latest_rev_id"),
                "length_bytes": entry.get("length_bytes"),
                "url": entry.get("canonical_url") or "",
                "picture": entry.get("picture"),
                "source": "lookup",
            }
            for rank, entry in enumerate(entries, 1)
            if entry.get("page_id")
        ],
    )


async def _add_collection_status(
    deps: AgentDeps, candidates: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Mark the articles we already have, and shorten the texts for the prompts."""
    page_ids = [c["page_id"] for c in candidates if c["page_id"] is not None]
    in_collection: dict[int, dict[str, Any]] = {}
    if page_ids:
        async with deps.pool.connection() as conn:
            in_collection = await collection_repo.lookup_collection_status(conn, page_ids)
            await conn.commit()
    return [
        {
            **candidate,
            "description": candidate["description"][:MAX_DESCRIPTION_CHARS],
            "overview": candidate["overview"][:MAX_OVERVIEW_CHARS],
            "in_collection": in_collection.get(candidate["page_id"]),
        }
        for candidate in candidates
    ]
