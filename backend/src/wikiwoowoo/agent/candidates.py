"""The articles a run may read: merging search hits and choosing what to fetch."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from langgraph.types import Send

from wikiwoowoo.agent.state import ResearchState
from wikiwoowoo.db.repos.tool_budget import MAX_FETCHES_PER_RUN


def addressable(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Readable candidates, each with an id a model can pick.

    Backup search hits have no page id until they are fetched, so they get a
    negative stand-in that ``fetch_action`` maps back to the title.
    """
    return [
        {**c, "page_id": c["page_id"] if c.get("page_id") is not None else -(i + 1)}
        for i, c in enumerate(candidates)
        if not c.get("is_disambiguation")
    ]


def unread(
    candidates: Sequence[Mapping[str, Any]], outcomes: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Candidates the run has not tried to read yet, whether that worked or not."""
    tried = {o.get("page_id") for o in outcomes} | {o.get("title") for o in outcomes}
    return [c for c in addressable(candidates) if not tried & {c["page_id"], c["title"]}]


def fetch_action(ids: Sequence[int], readable: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    titles = {c["page_id"]: str(c["title"]) for c in readable}
    return {
        "page_ids": [i for i in ids if i >= 0],
        "titles": [titles[i] for i in ids if i < 0 and i in titles],
    }


def fetch_sends(state: ResearchState) -> list[Send]:
    """One parallel ``fetch_article`` branch per article in ``next_action``."""
    action = state.get("next_action") or {}
    targets = [(page_id, None) for page_id in action.get("page_ids") or []]
    targets += [(None, title) for title in action.get("titles") or []]
    return [
        Send(
            "fetch_article",
            {
                "run_id": state["run_id"],
                "page_id": page_id,
                "title": title,
                "candidates": list(state.get("candidates") or []),
            },
        )
        for page_id, title in targets[:MAX_FETCHES_PER_RUN]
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
    known_ids = {c["page_id"] for c in existing if c.get("page_id") is not None}
    known_titles = {_title_key(c) for c in existing}
    added: list[dict[str, Any]] = []
    for candidate in new_items:
        page_id, title = candidate.get("page_id"), _title_key(candidate)
        # Backup search hits have no page id, so only their title can tell.
        if page_id in known_ids or (page_id is None and title in known_titles):
            continue
        if page_id is not None:
            known_ids.add(page_id)
        known_titles.add(title)
        added.append(dict(candidate))
    return added


def _title_key(candidate: Mapping[str, Any]) -> str:
    return str(candidate["title"]).strip().lower()
