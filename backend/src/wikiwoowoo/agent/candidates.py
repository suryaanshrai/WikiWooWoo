"""The articles a run may read: merging search hits and choosing what to fetch."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from langgraph.types import Send

from wikiwoowoo.agent.state import ResearchState
from wikiwoowoo.db.repos.tool_budget import MAX_FETCHES_PER_RUN


def readable(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [dict(c) for c in candidates if not c.get("is_disambiguation")]


def unread(
    candidates: Sequence[Mapping[str, Any]], outcomes: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Candidates the run has not tried to read yet, whether that worked or not."""
    tried = {o["page_id"] for o in outcomes}
    return [c for c in readable(candidates) if c["page_id"] not in tried]


def fetch_sends(state: ResearchState) -> list[Send]:
    """One parallel ``fetch_article`` branch per article in ``next_action``."""
    page_ids = (state.get("next_action") or {}).get("page_ids") or []
    return [
        Send(
            "fetch_article",
            {
                "run_id": state["run_id"],
                "page_id": page_id,
                "candidates": list(state.get("candidates") or []),
            },
        )
        for page_id in page_ids[:MAX_FETCHES_PER_RUN]
    ]


def read_something(state: ResearchState) -> bool:
    """Whether the fetches that ``next_action`` asked for brought at least one article."""
    latest = state["article_outcomes"][-len(fetch_sends(state)) :]
    return any(outcome["status"] in ("added", "reused") for outcome in latest)


def new_candidates(
    existing: Sequence[Mapping[str, Any]],
    new_items: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """The found articles that the run does not know yet."""
    known_ids = {c["page_id"] for c in existing}
    added: list[dict[str, Any]] = []
    for candidate in new_items:
        if candidate["page_id"] not in known_ids:
            known_ids.add(candidate["page_id"])
            added.append(dict(candidate))
    return added
