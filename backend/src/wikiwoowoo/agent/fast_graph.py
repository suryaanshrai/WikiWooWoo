"""Fast mode: one search and one draft, plus one extra round if the draft misses a part."""

from __future__ import annotations

import uuid
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from wikiwoowoo.agent.candidates import (
    fetch_action,
    fetch_sends,
    new_candidates,
    read_something,
    unread,
)
from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.evidence import load_evidence_by_label, look_up
from wikiwoowoo.agent.plan import MAX_LOOKUP_CHARS
from wikiwoowoo.agent.progress import set_run_phase
from wikiwoowoo.agent.prompts import build_judge_messages, build_pick_articles_messages
from wikiwoowoo.agent.schemas import JudgeVerdict, PickArticlesOutput
from wikiwoowoo.agent.search_tools import search_wikipedia
from wikiwoowoo.agent.shared_nodes import (
    LLM_RETRY_POLICY,
    call_model,
    make_shared_nodes,
    needs_clarification,
    retrieval_query,
    support_by_claim_text,
)
from wikiwoowoo.agent.state import ResearchState
from wikiwoowoo.agent.validator import extract_numbers_years_and_proper_nouns
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.db.repos.tool_budget import (
    MAX_FAILED_FETCHES_PER_RUN,
    MAX_FETCHES_PER_RUN,
    MAX_SEARCHES_PER_RUN,
)
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    ProviderUnavailableError,
)

logger = get_logger(__name__)

# One of the three fetches stays free for the extra round, unless three subjects are compared.
FIRST_ROUND_READS = 2
FAST_EVIDENCE_LIMIT = 16
FAST_EXTRA_EVIDENCE = 8  # for the part that the first draft could not answer


def _missing_parts(state: ResearchState) -> list[str]:
    """What the draft says the question asked for but no passage answers."""
    draft = state.get("draft") or {}
    missing = [
        str(g["detail"])
        for g in draft.get("gaps") or []
        if g["kind"] in ("no_evidence", "fetch_failed")
    ]
    if not missing and not state.get("evidence_labels"):
        return [part["text"] for part in state.get("sub_questions") or []] or [state["question"]]
    return missing


def _needs_another_article(state: ResearchState) -> bool:
    return (
        bool(_missing_parts(state))
        and not state.get("revision_round")
        and not state.get("out_of_scope")
        and not state.get("cost_cap_hit")
        and int(state.get("searches_used") or 0) < MAX_SEARCHES_PER_RUN
        and int(state.get("fetches_used") or 0) < MAX_FETCHES_PER_RUN
        and int(state.get("fetch_failures") or 0) < MAX_FAILED_FETCHES_PER_RUN
    )


def _query_for(missing: str) -> str:
    """The writer starts a gap with an article title; otherwise the names in it must do."""
    title, colon, _ = missing.partition(":")
    if colon and len(title) <= 80:
        return title
    names = extract_numbers_years_and_proper_nouns(missing)
    words = [w.strip(".,;:!?()'\"") for w in missing.split()]
    return " ".join(w for w in words if w.lower() in names) or missing


def build_fast_graph(deps: AgentDeps, *, checkpointer: Any) -> Any:
    shared = make_shared_nodes(deps, mode="fast")

    async def search(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        extra_round = 1 if state.get("draft") else 0
        if extra_round:
            query = _query_for(_missing_parts(state)[0])
        else:
            query = str(state.get("first_query") or state["question"])[:300]
        status, found, budget = await search_wikipedia(
            deps, run_id=run_id, unit_key=f"fast_s{extra_round + 1}", query=query
        )
        updates: dict[str, Any] = {
            "candidates": new_candidates(state.get("candidates") or [], found),
            "search_log": [f"{query!r}: {status}, {len(found)} results"],
            "searches_used": budget.searches_used,
            "revision_round": extra_round,
        }
        if status == "budget_exhausted":
            updates["budget_exhausted_flag"] = True
        return updates

    async def pick_articles(state: ResearchState) -> dict[str, Any]:
        eligible = unread(state.get("candidates") or [], state.get("article_outcomes") or [])
        by_id = {int(c["page_id"]): c for c in eligible}
        extra_round = int(state.get("revision_round") or 0)
        fetches_left = MAX_FETCHES_PER_RUN - max(
            int(state.get("fetches_used") or 0), int(state.get("fetch_failures") or 0)
        )
        # Compared subjects and chosen meanings are always read; the model fills the rest.
        picked = [pid for pid in state.get("pinned_page_ids") or [] if pid in by_id][:fetches_left]
        max_picks = fetches_left if extra_round else max(FIRST_ROUND_READS, len(picked))
        if len(eligible) <= max_picks:
            return {"next_action": fetch_action(list(by_id), eligible)}
        if len(picked) < max_picks:
            try:
                res = await call_model(
                    deps,
                    state,
                    stage="pick_articles",
                    schema=PickArticlesOutput,
                    messages=build_pick_articles_messages(
                        question=state["question"],
                        interpretation=state.get("interpretation"),
                        candidates=eligible,
                        max_picks=max_picks,
                        missing=" ".join(_missing_parts(state)) if extra_round else "",
                    ),
                    call_key="pick_articles:r1" if extra_round else "pick_articles",
                )
                picked += [pid for pid in res.parsed.page_ids if pid in by_id]
            except CostReserveReachedError:
                return {"cost_cap_hit": True, "next_action": fetch_action([], eligible)}
            except InvalidModelOutputError:
                logger.warning("pick_articles_failed_using_top_results", run_id=state["run_id"])
        if not picked and not extra_round:
            picked = list(by_id)
        picked = list(dict.fromkeys(picked))[:max_picks]
        return {"next_action": fetch_action(picked, eligible)}

    async def retrieve(state: ResearchState) -> dict[str, Any]:
        labels = list(state["evidence_labels"])
        calls_before = int(state.get("retrieve_calls") or 0)
        limit = FAST_EVIDENCE_LIMIT
        if state.get("revision_round"):
            queries, limit = _missing_parts(state)[:4], FAST_EXTRA_EVIDENCE
        elif state.get("sub_questions"):
            queries = [part["text"] for part in state["sub_questions"]]
        elif len(state["question"]) > MAX_LOOKUP_CHARS:
            queries = [str(state["first_query"])]
        else:
            # Each compared subject or meaning also gets its own passages, so none is crowded out.
            pinned = set(state.get("pinned_page_ids") or [])
            titles = {
                str(c["title"]) for c in state.get("candidates") or [] if c.get("page_id") in pinned
            }
            queries = [retrieval_query(state), *(sorted(titles)[:3] if len(titles) >= 2 else [])]
        found = await look_up(
            deps,
            run_id=uuid.UUID(state["run_id"]),
            queries=queries,
            limit=limit,
            mode="fast",
            calls_before=calls_before,
        )
        return {
            "evidence_labels": list(dict.fromkeys(labels + found)),
            "retrieve_calls": calls_before + len(queries),
        }

    async def light_judge(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        raw_draft = state.get("draft")
        if not raw_draft:
            return {}
        await set_run_phase(deps, run_id, "judging")
        val_report = state.get("validation_report") or {}
        try:
            res = await call_model(
                deps,
                state,
                stage="judge",
                schema=JudgeVerdict,
                messages=build_judge_messages(
                    question=state["question"],
                    sub_questions=list(state.get("sub_questions") or []),
                    draft=raw_draft,
                    evidence_by_label=await load_evidence_by_label(deps, run_id),
                    drift_warnings=list(val_report.get("drift_warnings") or []),
                    searches_left=MAX_SEARCHES_PER_RUN - int(state.get("searches_used") or 0),
                    fetches_left=MAX_FETCHES_PER_RUN - int(state.get("fetches_used") or 0),
                    revision_round=0,
                    light=True,
                ),
                call_key="light_judge",
                answering=True,
            )
            return {
                "judge_verdict": res.parsed.model_dump(),
                "claim_support": support_by_claim_text(raw_draft, res.parsed),
            }
        except (CostReserveReachedError, ProviderUnavailableError, InvalidModelOutputError):
            logger.warning("light_judge_skipped", run_id=state["run_id"])
            return {}

    def route_after_analyze(state: ResearchState) -> str:
        if state.get("out_of_scope"):
            return "write"
        if state.get("cost_cap_hit"):
            return "retrieve"
        if deps.settings.FAST_CLARIFY_POSITION == "before_search" and needs_clarification(state):
            return "clarify"
        return "search"

    def route_after_search(state: ResearchState) -> str:
        if deps.settings.FAST_CLARIFY_POSITION == "after_search" and needs_clarification(state):
            return "clarify"
        return "pick_articles"

    def route_after_clarify(_state: ResearchState) -> str:
        if deps.settings.FAST_CLARIFY_POSITION == "after_search":
            return "pick_articles"
        return "search"

    def finish() -> str:
        return "light_judge" if deps.settings.FAST_LIGHT_JUDGE_ENABLED else "finalize"

    def route_after_pick(state: ResearchState) -> list[Send] | str:
        return fetch_sends(state) or (finish() if state.get("revision_round") else "retrieve")

    def route_after_collect(state: ResearchState) -> str:
        if not state.get("revision_round"):
            return "retrieve"
        return "retrieve" if read_something(state) else finish()

    def route_after_draft(state: ResearchState) -> str:
        return "search" if _needs_another_article(state) else finish()

    def route_after_write(state: ResearchState) -> str:
        if deps.settings.FAST_VALIDATOR_ENABLED:
            return "validate_citations"
        return route_after_draft(state)

    def route_after_validate(state: ResearchState) -> str:
        report = state.get("validation_report") or {}
        if report.get("action") == "retry_writer":
            return "write"
        return route_after_draft(state)

    builder = StateGraph(ResearchState)
    builder.add_node("intake", shared["intake"])
    builder.add_node("analyze", shared["analyze"], retry_policy=LLM_RETRY_POLICY)
    builder.add_node("clarify", shared["clarify"])
    builder.add_node("search", search)
    builder.add_node("pick_articles", pick_articles, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("fetch_article", shared["fetch_article"])
    builder.add_node("collect", shared["collect"], defer=True)
    builder.add_node("retrieve", retrieve)
    builder.add_node("write", shared["write"], retry_policy=LLM_RETRY_POLICY)
    builder.add_node("validate_citations", shared["validate_citations"])
    builder.add_node("light_judge", light_judge, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("finalize", shared["finalize"])

    builder.add_edge(START, "intake")
    builder.add_edge("intake", "analyze")
    builder.add_conditional_edges(
        "analyze",
        route_after_analyze,
        ["clarify", "search", "retrieve", "write"],
    )
    builder.add_conditional_edges(
        "clarify",
        route_after_clarify,
        ["search", "pick_articles"],
    )
    builder.add_conditional_edges(
        "search",
        route_after_search,
        ["clarify", "pick_articles"],
    )
    builder.add_conditional_edges(
        "pick_articles",
        route_after_pick,
        ["fetch_article", "retrieve", "light_judge", "finalize"],
    )
    builder.add_edge("fetch_article", "collect")
    builder.add_conditional_edges(
        "collect",
        route_after_collect,
        ["retrieve", "light_judge", "finalize"],
    )
    builder.add_edge("retrieve", "write")
    builder.add_conditional_edges(
        "write",
        route_after_write,
        ["validate_citations", "search", "light_judge", "finalize"],
    )
    builder.add_conditional_edges(
        "validate_citations",
        route_after_validate,
        ["write", "search", "light_judge", "finalize"],
    )
    builder.add_edge("light_judge", "finalize")
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer)
