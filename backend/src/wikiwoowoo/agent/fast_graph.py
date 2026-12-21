"""Fast mode: one search and one draft, plus one extra round if the draft misses a part."""

from __future__ import annotations

import uuid
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from wikiwoowoo.agent.candidates import fetch_action, fetch_sends, new_candidates, unread
from wikiwoowoo.agent.prompts import build_judge_messages, build_pick_articles_messages
from wikiwoowoo.agent.schemas import JudgeVerdict, PickArticlesOutput
from wikiwoowoo.agent.shared_nodes import (
    FAST_EVIDENCE_LIMIT,
    FAST_EXTRA_EVIDENCE,
    LLM_RETRY_POLICY,
    cost_cap_decimal,
    make_shared_nodes,
    retrieval_query,
    support_by_claim_text,
)
from wikiwoowoo.agent.state import ResearchState
from wikiwoowoo.agent.tools import (
    AgentDeps,
    exec_retrieve_passages,
    exec_search_wikipedia,
    load_all_run_evidence_map,
    set_run_phase,
)
from wikiwoowoo.agent.validator import extract_numbers_years_and_proper_nouns
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    ProviderUnavailableError,
)

logger = get_logger(__name__)


def _missing_parts(state: ResearchState) -> list[str]:
    """What the draft says the question asked for but no passage answers."""
    draft = state.get("draft") or {}
    missing = [
        str(g["detail"])
        for g in draft.get("gaps") or []
        if g["kind"] in ("no_evidence", "fetch_failed")
    ]
    if not missing and not state.get("evidence_labels"):
        return [state["question"]]
    return missing


def _needs_another_article(state: ResearchState) -> bool:
    return (
        bool(_missing_parts(state))
        and not state.get("revision_round")
        and not state.get("out_of_scope")
        and not state.get("cost_cap_hit")
        and int(state.get("searches_used") or 0) < 3
        and int(state.get("fetches_used") or 0) < 3
        and int(state.get("fetch_failures") or 0) < 3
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
    """Compile the fast-mode LangGraph pipeline (D-27, D-30, D-65)."""
    shared = make_shared_nodes(deps, mode="fast")

    async def search(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        extra_round = 1 if state.get("draft") else 0
        if extra_round:
            query = _query_for(_missing_parts(state)[0])
        else:
            query = str(state.get("first_query") or state["question"])[:300]
        status, cands, snap = await exec_search_wikipedia(
            deps, run_id=run_id, unit_key=f"fast_s{extra_round + 1}", query=query
        )
        new_cands = new_candidates(state.get("candidates") or [], cands)
        updates: dict[str, Any] = {
            "candidates": new_cands,
            "search_log": [f"{query!r}: {status}, {len(cands)} results"],
            "searches_used": snap["searches_used"],
            "revision_round": extra_round,
        }
        if status == "budget_exhausted":
            updates["budget_exhausted_flag"] = True
        return updates

    async def pick_articles(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        eligible = unread(state.get("candidates") or [], state.get("article_outcomes") or [])
        by_id = {int(c["page_id"]): c for c in eligible}
        extra_round = int(state.get("revision_round") or 0)
        max_picks = 3 - max(
            int(state.get("fetches_used") or 0), int(state.get("fetch_failures") or 0)
        )
        # Compared subjects and chosen meanings are always read; the model fills the rest.
        picked = [pid for pid in state.get("pinned_page_ids") or [] if pid in by_id][:max_picks]
        if len(eligible) <= max_picks:
            return {"next_action": fetch_action(list(by_id), eligible)}
        if len(picked) < max_picks:
            try:
                res = await deps.gateway.invoke_structured(
                    stage="pick_articles",
                    schema=PickArticlesOutput,
                    messages=build_pick_articles_messages(
                        question=state["question"],
                        interpretation=state.get("interpretation"),
                        candidates=eligible,
                        max_picks=max_picks,
                        missing=" ".join(_missing_parts(state)) if extra_round else "",
                    ),
                    mode="fast",
                    run_id=run_id,
                    call_key="pick_articles:r1" if extra_round else "pick_articles",
                    preset_id=state["preset_id"],
                    is_pre_write=True,
                    cost_cap_usd=cost_cap_decimal(deps),
                    trace_id=state["run_id"],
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
        run_id = uuid.UUID(state["run_id"])
        # Each compared subject or meaning also gets its own passages, so none is crowded out.
        pinned = set(state.get("pinned_page_ids") or [])
        titles = {
            str(c["title"]) for c in state.get("candidates") or [] if c.get("page_id") in pinned
        }
        extra = sorted(titles)[:3] if len(titles) >= 2 else []
        per_title = 4 if len(extra) == 2 else 3
        queries = [
            (retrieval_query(state), min(12, FAST_EVIDENCE_LIMIT - per_title * len(extra))),
            *((title, per_title) for title in extra),
        ]
        if state.get("revision_round"):
            queries = [(" ".join(_missing_parts(state)), FAST_EXTRA_EVIDENCE)]
        call_idx = int(state.get("retrieve_calls") or 0)
        labels: list[str] = []
        for query, k in queries:
            call_idx += 1
            items = await exec_retrieve_passages(
                deps, run_id=run_id, query=query, mode="fast", k=k, call_idx=call_idx
            )
            labels.extend(i.label for i in items)
        return {"evidence_labels": labels, "retrieve_calls": call_idx}

    async def light_judge(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        raw_draft = state.get("draft")
        if not raw_draft:
            return {}
        await set_run_phase(deps, run_id, "judging")
        ev_map = await load_all_run_evidence_map(deps, run_id=run_id)
        val_report = state.get("validation_report") or {}
        try:
            res = await deps.gateway.invoke_structured(
                stage="judge",
                schema=JudgeVerdict,
                messages=build_judge_messages(
                    question=state["question"],
                    sub_questions=list(state.get("sub_questions") or []),
                    draft=raw_draft,
                    evidence_by_label=ev_map,
                    drift_warnings=list(val_report.get("drift_warnings") or []),
                    searches_left=max(0, 3 - int(state.get("searches_used") or 0)),
                    fetches_left=max(0, 3 - int(state.get("fetches_used") or 0)),
                    revision_round=0,
                    light=True,
                ),
                mode="fast",
                run_id=run_id,
                call_key="light_judge",
                preset_id=state["preset_id"],
                is_pre_write=False,
                cost_cap_usd=cost_cap_decimal(deps),
                trace_id=state["run_id"],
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
        if (
            deps.settings.FAST_CLARIFY_POSITION == "before_search"
            and state.get("interactive")
            and state.get("ambiguity_options")
            and not state.get("clarification_answer")
        ):
            return "clarify"
        return "search"

    def route_after_search(state: ResearchState) -> str:
        if (
            deps.settings.FAST_CLARIFY_POSITION == "after_search"
            and state.get("interactive")
            and state.get("ambiguity_options")
            and not state.get("clarification_answer")
        ):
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
        read_now = state["article_outcomes"][-len(fetch_sends(state)) :]
        found_more = any(o["status"] in ("added", "reused") for o in read_now)
        return "retrieve" if found_more else finish()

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
    builder.add_node("clarify", shared["clarify"])  # NO RetryPolicy (pitfalls 6.7)
    builder.add_node("search", search)  # NO RetryPolicy
    builder.add_node("pick_articles", pick_articles, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("fetch_article", shared["fetch_article"])  # NO RetryPolicy
    builder.add_node("collect", shared["collect"], defer=True)
    builder.add_node("retrieve", retrieve)
    builder.add_node("write", shared["write"], retry_policy=LLM_RETRY_POLICY)
    builder.add_node("validate_citations", shared["validate_citations"])
    builder.add_node("light_judge", light_judge, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("finalize", shared["finalize"])  # NO RetryPolicy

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
