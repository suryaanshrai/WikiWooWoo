"""Fast mode: one model call to plan, one to write; code does everything in between."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from wikiwoowoo.agent.candidates import (
    fetch_sends,
    new_candidates,
    readable,
    unread,
)
from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.evidence import look_up
from wikiwoowoo.agent.plan import MAX_LOOKUP_CHARS
from wikiwoowoo.agent.search_tools import (
    lookup_candidates,
    lookup_titles,
    search_wikipedia,
)
from wikiwoowoo.agent.shared_nodes import (
    LLM_RETRY_POLICY,
    make_shared_nodes,
    needs_clarification,
    retrieval_query,
)
from wikiwoowoo.agent.state import ResearchState
from wikiwoowoo.db.repos.tool_budget import MAX_FETCHES_PER_RUN

FAST_EVIDENCE_LIMIT = 16


def _reading_order(state: ResearchState) -> list[int]:
    """The articles to read, best first; decided in code because a model call costs seconds."""
    eligible = {
        int(c["page_id"]): c
        for c in unread(state.get("candidates") or [], state.get("article_outcomes") or [])
    }
    pinned = [pid for pid in state.get("pinned_page_ids") or [] if pid in eligible]
    if len(pinned) >= 2 and not state.get("named_titles"):
        return pinned  # compared subjects: anything else would only crowd them out
    if state.get("interpretation"):
        # The other looked-up pages are meanings that the question does not have.
        eligible = {
            pid: c for pid, c in eligible.items() if c.get("source") != "lookup" or pid in pinned
        }
    ranked = [*pinned, *(state.get("found_page_ids") or []), *eligible]
    return [pid for pid in dict.fromkeys(ranked) if pid in eligible]


def build_fast_graph(deps: AgentDeps, *, checkpointer: Any) -> Any:
    shared = make_shared_nodes(deps, mode="fast")

    async def search(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        query = str(state.get("first_query") or state["question"])[:300]
        (status, found, budget), (_, entries) = await asyncio.gather(
            search_wikipedia(deps, run_id=run_id, unit_key="fast_s1", query=query),
            lookup_titles(deps, run_id=run_id, titles=state.get("named_titles") or []),
        )
        log = [f"{query!r}: {status}, {len(found)} results"]
        named = await lookup_candidates(deps, [e for e in entries if not e.get("missing")])
        known = [*(state.get("candidates") or []), *named]
        simpler = str(state.get("subject_term") or "")
        if (
            not readable([*known, *found])
            and simpler not in ("", query)
            and not state["question"].startswith(simpler)  # the plan named no subject
        ):
            status, found, budget = await search_wikipedia(
                deps, run_id=run_id, unit_key="fast_s2", query=simpler
            )
            log.append(f"{simpler!r}: {status}, {len(found)} results")
        updates: dict[str, Any] = {
            "candidates": [*named, *new_candidates(known, found)],
            "found_page_ids": [int(c["page_id"]) for c in found],
            "search_log": log,
            "searches_used": budget.searches_used,
        }
        if named:
            updates["pinned_page_ids"] = [int(c["page_id"]) for c in readable(named)]
        if status == "budget_exhausted":
            updates["budget_exhausted_flag"] = True
        return updates

    async def pick_articles(state: ResearchState) -> dict[str, Any]:
        return {"next_action": {"page_ids": _reading_order(state)[:MAX_FETCHES_PER_RUN]}}

    async def retrieve(state: ResearchState) -> dict[str, Any]:
        calls_before = int(state.get("retrieve_calls") or 0)
        if state.get("sub_questions"):
            queries = [part["text"] for part in state["sub_questions"]]
        elif len(state["question"]) > MAX_LOOKUP_CHARS:
            queries = [str(state["first_query"])]
        else:
            pinned = set() if state.get("named_titles") else set(state.get("pinned_page_ids") or [])
            titles = {
                str(c["title"]) for c in state.get("candidates") or [] if c.get("page_id") in pinned
            }
            # Each compared subject or meaning also gets its own passages, so none is crowded out.
            # Otherwise the search query helps: it names what the question only hints at.
            more = sorted(titles)[:3] if len(titles) >= 2 else [str(state.get("first_query") or "")]
            asked = retrieval_query(state)
            queries = [asked, *(q for q in more if q not in asked or len(titles) >= 2)]
        found = await look_up(
            deps,
            run_id=uuid.UUID(state["run_id"]),
            queries=queries,
            limit=FAST_EVIDENCE_LIMIT,
            mode="fast",
            calls_before=calls_before,
        )
        return {
            "evidence_labels": list(dict.fromkeys([*state["evidence_labels"], *found])),
            "retrieve_calls": calls_before + len(queries),
        }

    def route_after_analyze(state: ResearchState) -> str:
        if state.get("out_of_scope"):
            return "write"
        if state.get("cost_cap_hit"):
            return "retrieve"
        if needs_clarification(state):
            return "clarify"
        return "search"

    def route_after_pick(state: ResearchState) -> list[Send] | str:
        return fetch_sends(state) or "retrieve"

    def route_after_validate(state: ResearchState) -> str:
        report = state.get("validation_report") or {}
        return "write" if report.get("action") == "retry_writer" else "finalize"

    builder = StateGraph(ResearchState)
    builder.add_node("intake", shared["intake"])
    builder.add_node("analyze", shared["analyze"], retry_policy=LLM_RETRY_POLICY)
    builder.add_node("clarify", shared["clarify"])
    builder.add_node("search", search)
    builder.add_node("pick_articles", pick_articles)
    builder.add_node("fetch_article", shared["fetch_article"])
    builder.add_node("collect", shared["collect"], defer=True)
    builder.add_node("retrieve", retrieve)
    builder.add_node("write", shared["write"], retry_policy=LLM_RETRY_POLICY)
    builder.add_node("validate_citations", shared["validate_citations"])
    builder.add_node("finalize", shared["finalize"])

    builder.add_edge(START, "intake")
    builder.add_edge("intake", "analyze")
    builder.add_conditional_edges(
        "analyze",
        route_after_analyze,
        ["clarify", "search", "retrieve", "write"],
    )
    builder.add_edge("clarify", "search")
    builder.add_edge("search", "pick_articles")
    builder.add_conditional_edges(
        "pick_articles",
        route_after_pick,
        ["fetch_article", "retrieve"],
    )
    builder.add_edge("fetch_article", "collect")
    builder.add_edge("collect", "retrieve")
    builder.add_edge("retrieve", "write")
    builder.add_edge("write", "validate_citations")
    builder.add_conditional_edges(
        "validate_citations",
        route_after_validate,
        ["write", "finalize"],
    )
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer)
