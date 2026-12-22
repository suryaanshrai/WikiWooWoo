"""Reads one article that the run found before, within the budget of the run."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.progress import announce_budget, emit_run_event, set_run_phase
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.db.repos import tool_budget
from wikiwoowoo.indexing.pipeline import IngestOutcome
from wikiwoowoo.llm.tracing import traced

logger = get_logger(__name__)

MAX_OUTLINE_SECTIONS = 20


@dataclass(frozen=True, slots=True)
class _Article:
    page_id: int
    title: str
    url: str
    rev_id: int
    length_bytes: int | None
    is_disambiguation: bool
    picture: dict[str, Any] | None


def find_candidate(
    candidates: Sequence[Mapping[str, Any]], page_id: int
) -> Mapping[str, Any] | None:
    """Return the candidate the model asked for; it may only read what a search has found."""
    return next((c for c in candidates if c["page_id"] == page_id), None)


@traced("read_article", "tool", "page_id")
async def fetch_article(
    deps: AgentDeps,
    *,
    run_id: uuid.UUID,
    page_id: int,
    candidates: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Fetch or reuse one article and return what became of it.

    Never raises: articles are read in parallel, and one failure would lose the others.
    """
    candidate = find_candidate(candidates, page_id)
    if candidate is None:
        return await _not_read(deps, run_id, "skipped", page_id, "", reason="not_in_candidates")
    title = str(candidate["title"])
    try:
        article = _Article(
            page_id=page_id,
            title=title,
            url=str(candidate.get("url") or ""),
            rev_id=int(candidate.get("latest_rev_id") or 0),
            length_bytes=candidate.get("length_bytes"),
            is_disambiguation=bool(candidate.get("is_disambiguation")),
            picture=candidate.get("picture"),
        )
        return await _read(deps, run_id, article)
    except Exception as exc:
        logger.warning(
            "fetch_article_branch_caught_error",
            run_id=str(run_id),
            page_id=page_id,
            title=title,
            error=f"{type(exc).__name__}: {exc}",
        )
        return await _not_read(deps, run_id, "failed", page_id, title, reason="upstream_error")


async def _read(deps: AgentDeps, run_id: uuid.UUID, article: _Article) -> dict[str, Any]:
    skip_reason = None
    if article.is_disambiguation:
        skip_reason = "disambiguation"
    elif (article.length_bytes or 0) > deps.settings.MAX_ARTICLE_WIKITEXT_BYTES:
        skip_reason = "too_large"
    if skip_reason is not None:
        async with deps.pool.connection() as conn:
            await collection_repo.link_run_article(
                conn,
                run_id=run_id,
                page_id=article.page_id,
                relation="skipped",
                title=article.title,
                url=article.url,
                rev_id=article.rev_id or None,
                reason=skip_reason,
            )
        return await _not_read(
            deps, run_id, "skipped", article.page_id, article.title, reason=skip_reason
        )

    await set_run_phase(deps, run_id, "reading")
    ingested = await _ingest_within_budget(deps, run_id, article)
    if ingested.status in ("added", "reused"):
        async with deps.pool.connection() as conn:
            # Also for a reused article: it may be older than its picture on Wikipedia.
            await collection_repo.save_picture(
                conn, page_id=article.page_id, picture=article.picture
            )
        outline = await _load_section_outline(deps, article.page_id)
        await emit_run_event(
            deps,
            run_id,
            event_key=f"article:{ingested.status}:{article.page_id}",
            event_type=f"article.{ingested.status}",
            visibility="headline",
            phase="reading",
            headline=(
                f"{'Read' if ingested.status == 'added' else 'Reused'} '{ingested.title[:60]}'"
            ),
            payload={
                "page_id": article.page_id,
                "rev_id": ingested.rev_id,
                "title": ingested.title,
                "chunk_count": ingested.chunk_count,
                "truncated": ingested.truncated,
            },
        )
        outcome = {
            "page_id": article.page_id,
            "rev_id": ingested.rev_id,
            "title": ingested.title,
            "status": ingested.status,
            "reason": ingested.reason,
            "section_outline": outline,
            "chunk_count": ingested.chunk_count,
            "truncated": ingested.truncated,
        }
    else:
        outcome = await _not_read(
            deps,
            run_id,
            ingested.status,
            article.page_id,
            ingested.title,
            reason=ingested.reason,
        )
    await announce_budget(deps, run_id, suffix=f"fetch:{article.page_id}")
    return outcome


async def _ingest_within_budget(
    deps: AgentDeps, run_id: uuid.UUID, article: _Article
) -> IngestOutcome:
    """Reserve a fetch only if the article must really be downloaded."""

    async def reserve_fetch() -> bool:
        async with deps.pool.connection() as conn, conn.transaction():
            unit = await tool_budget.reserve_fetch(conn, run_id=run_id, page_id=article.page_id)
        return unit.allowed

    async def settle_fetch(succeeded: bool, reason: str | None) -> None:
        async with deps.pool.connection() as conn, conn.transaction():
            await tool_budget.settle_fetch(
                conn,
                run_id=run_id,
                page_id=article.page_id,
                succeeded=succeeded,
                reason=reason,
                result={"page_id": article.page_id, "title": article.title},
            )

    async def on_waiting(_page_id: int) -> None:
        await emit_run_event(
            deps,
            run_id,
            event_key=f"article:{article.page_id}:wait",
            event_type="article.waiting",
            visibility="detail",
            phase="reading",
            headline=f"Another research run is reading '{article.title[:60]}'",
            payload={"page_id": article.page_id, "title": article.title},
        )

    return await deps.ingestion.ensure_article(
        run_id=run_id,
        page_id=article.page_id,
        rev_id=article.rev_id,
        title=article.title,
        canonical_url=article.url,
        length_bytes=article.length_bytes,
        reserve_fetch=reserve_fetch,
        settle_fetch=settle_fetch,
        on_waiting=on_waiting,
    )


async def _load_section_outline(deps: AgentDeps, page_id: int) -> list[str]:
    async with deps.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT path FROM sections WHERE page_id = %s ORDER BY ordinal LIMIT %s",
            (page_id, MAX_OUTLINE_SECTIONS),
        )
        rows = await cur.fetchall()
    return [" > ".join(row["path"]) for row in rows if row["path"]]


async def _not_read(
    deps: AgentDeps,
    run_id: uuid.UUID,
    status: str,
    page_id: int,
    title: str,
    *,
    reason: str | None,
) -> dict[str, Any]:
    """Show why an article was not read and return its outcome."""
    failed = status == "failed"
    await emit_run_event(
        deps,
        run_id,
        event_key=f"fetch:{status}:{page_id}",
        event_type="fetch.failed" if failed else "fetch.skipped",
        visibility="headline" if failed else "detail",
        phase="reading",
        headline=f"Could not read '{title[:60]}'" if failed else None,
        payload={"page_id": page_id, "title": title, "reason": reason},
    )
    return {
        "page_id": page_id,
        "rev_id": None,
        "title": title,
        "status": status,
        "reason": reason,
        "section_outline": [],
        "chunk_count": 0,
        "truncated": False,
    }
