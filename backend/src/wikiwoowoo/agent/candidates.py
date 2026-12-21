"""The articles a run may read: merging search hits and choosing what to fetch."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from langgraph.types import Send

from wikiwoowoo.agent.state import ResearchState


def addressable(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Readable candidates, each with an id a model can pick.

    Backup search hits have no page id until they are fetched (D-79 C-7), so they get a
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
    nxt = state.get("next_action") or {}
    targets = [(pid, None) for pid in nxt.get("page_ids") or []]
    targets += [(None, title) for title in nxt.get("titles") or []]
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
        for page_id, title in targets[:3]
    ]


def new_candidates(
    existing: Sequence[Mapping[str, Any]],
    new_items: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    seen_ids: set[int] = set()
    seen_titles: set[str] = set()
    for c in existing:
        if c.get("page_id") is not None:
            seen_ids.add(int(c["page_id"]))
        t = str(c.get("title") or "").strip().lower()
        if t:
            seen_titles.add(t)
    added: list[dict[str, Any]] = []
    for c in new_items:
        pid = c.get("page_id")
        title = str(c.get("title") or "").strip().lower()
        if pid is not None and int(pid) in seen_ids:
            continue
        if pid is None and title and title in seen_titles:
            continue
        if pid is not None:
            seen_ids.add(int(pid))
        if title:
            seen_titles.add(title)
        added.append(dict(c))
    return added
