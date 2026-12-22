"""Detailed mode: sub-questions, a research loop, a judge and at most one revision."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from wikiwoowoo.agent.candidates import (
    fetch_sends,
    new_candidates,
    read_something,
    readable,
    unread,
)
from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.evidence import load_evidence, load_evidence_by_label, look_up
from wikiwoowoo.agent.plan import MAX_LOOKUP_CHARS, announce_parts, make_parts
from wikiwoowoo.agent.progress import RunBudget, emit_run_event, read_budget, set_run_phase
from wikiwoowoo.agent.prompts import (
    build_decide_messages,
    build_decompose_messages,
    build_judge_messages,
    build_rewrite_messages,
)
from wikiwoowoo.agent.schemas import (
    AnswerDraft,
    DecideActionOutput,
    DecomposeOutput,
    GapItem,
    JudgeVerdict,
)
from wikiwoowoo.agent.search_tools import search_wikipedia
from wikiwoowoo.agent.shared_nodes import (
    LLM_RETRY_POLICY,
    call_model,
    make_shared_nodes,
    needs_clarification,
)
from wikiwoowoo.agent.state import ResearchState
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    ProviderUnavailableError,
)

logger = get_logger(__name__)

DETAILED_EVIDENCE_LIMIT = 24
MAX_RESEARCH_TURNS = 10
MIN_REMAINING_STEPS_TO_CONTINUE = 12
MIN_REMAINING_STEPS_FOR_REVISION = 16


def _support_by_claim_text(draft: Mapping[str, Any], verdict: JudgeVerdict) -> dict[str, str]:
    """Judge verdicts keyed by claim text, because claim numbers change after a rewrite."""
    texts = [str(cl["text"]) for sec in draft["sections"] for cl in sec["claims"]]
    return {
        texts[cj.claim_no - 1]: cj.verdict
        for cj in verdict.claim_judgments
        if 1 <= cj.claim_no <= len(texts)
    }


def _unsupported_texts(state: ResearchState) -> set[str]:
    support = state.get("claim_support") or {}
    draft = state.get("draft") or {}
    return {
        cl["text"]
        for sec in draft.get("sections") or []
        for cl in sec["claims"]
        if support.get(cl["text"]) == "unsupported"
    }


def _next_query(state: ResearchState, wanted: str) -> str:
    """The model's query, or the first planned one if that is empty or was already searched."""
    planned = [q for part in state["sub_questions"] for q in part["queries"]]
    done = {query.lower() for query in state.get("searched_queries") or []}
    queries = [q.strip() for q in [wanted, *planned] if len(q) <= MAX_LOOKUP_CHARS]
    return next((q for q in queries if q and q.lower() not in done), "")


def _should_revise(state: ResearchState, verdict: JudgeVerdict, budget: RunBudget) -> bool:
    """One more research round, if the judge misses something and the budget allows it."""
    return (
        verdict.verdict == "revise"
        and not state.get("revision_round")
        and any(c.status in ("missing", "partial") for c in verdict.sub_question_coverage)
        and budget.can_fetch
        and not state.get("cost_cap_hit")
        and int(state.get("remaining_steps") or 60) > MIN_REMAINING_STEPS_FOR_REVISION
    )


def build_detailed_graph(deps: AgentDeps, *, checkpointer: Any) -> Any:
    shared = make_shared_nodes(deps, mode="detailed")

    async def decompose(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        question = state["question"]
        await set_run_phase(deps, run_id, "decomposing")
        both_meanings = (
            (state.get("ambiguity_options") or [])[:2] if state.get("non_interactive_dual") else []
        )
        updates: dict[str, Any] = {}
        drafts: list[tuple[str, list[str]]] = []
        try:
            res = await call_model(
                deps,
                state,
                stage="decompose",
                schema=DecomposeOutput,
                messages=build_decompose_messages(
                    question=question,
                    interpretation=state.get("interpretation"),
                    non_interactive_dual=bool(both_meanings),
                    dual_options=both_meanings,
                ),
                call_key="decompose",
            )
            drafts = [(part.text, part.queries) for part in res.parsed.sub_questions]
        except CostReserveReachedError:
            updates["cost_cap_hit"] = True
        if both_meanings and len(drafts) < 2:
            drafts = [
                (f"{question} (meaning: {meaning['label']})", [meaning["label"]])
                for meaning in both_meanings
            ]
        first_query = state.get("first_query") or question[:100]
        parts = make_parts(drafts or [(question, [first_query])], fallback=first_query)
        await announce_parts(deps, run_id, parts, phase="decomposing")
        return updates | {"sub_questions": parts}

    async def decide(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        budget = await read_budget(deps, run_id)
        turns = int(state.get("research_turns") or 0)
        outcomes = state.get("article_outcomes") or []
        unread_ids = [c["page_id"] for c in unread(state.get("candidates") or [], outcomes)]
        nothing_left = not budget.can_fetch or not (budget.can_search or unread_ids)

        if (
            state.get("cost_cap_hit")
            or int(state.get("remaining_steps") or 60) <= MIN_REMAINING_STEPS_TO_CONTINUE
            or turns >= MAX_RESEARCH_TURNS
            or nothing_left
        ):
            return {
                "next_action": {"action": "finish", "reason": "guard_stop"},
                "budget_exhausted_flag": bool(state.get("budget_exhausted_flag") or nothing_left),
                **budget.counters(),
            }

        try:
            res = await call_model(
                deps,
                state,
                stage="decide",
                schema=DecideActionOutput,
                messages=build_decide_messages(
                    question=state["question"],
                    interpretation=state.get("interpretation"),
                    sub_questions=state.get("sub_questions") or [],
                    searches_left=budget.searches_left,
                    fetches_left=budget.fetches_left,
                    fetch_failures_left=budget.fetch_failures_left,
                    turns_left=MAX_RESEARCH_TURNS - turns,
                    candidates=readable(state.get("candidates") or []),
                    article_outcomes=outcomes,
                    evidence=await load_evidence(deps, run_id, state["evidence_labels"]),
                    search_log=state.get("search_log") or [],
                    judge_notes=state.get("judge_notes") or [],
                ),
                call_key=f"decide:{turns}",
            )
        except CostReserveReachedError:
            return {
                "cost_cap_hit": True,
                "next_action": {"action": "finish", "reason": "cost_cap"},
                **budget.counters(),
            }

        decision = res.parsed
        wanted = [page_id for page_id in unread_ids if page_id in decision.page_ids]
        query = _next_query(state, decision.query)
        action = decision.action
        if action == "fetch" and not wanted:
            action = "search"
        if action == "search" and not (query and budget.can_search):
            action = "finish"
        return {
            "next_action": {
                "action": action,
                # Numbered here: a repeated id would replay the result of an earlier search.
                "unit_id": f"s{budget.searches_used + 1}",
                "query": query,
                "page_ids": wanted[: budget.fetches_left],
                "reason": decision.reason,
            },
            "research_turns": turns + 1,
            **budget.counters(),
        }

    async def search_node(state: ResearchState) -> dict[str, Any]:
        action = state.get("next_action") or {}
        query = str(action["query"])
        status, found, budget = await search_wikipedia(
            deps, run_id=uuid.UUID(state["run_id"]), unit_key=action["unit_id"], query=query
        )
        updates: dict[str, Any] = {
            "candidates": new_candidates(state.get("candidates") or [], found),
            "search_log": [f"{query!r}: {status}, {len(found)} results"],
            "searched_queries": [*(state.get("searched_queries") or []), query],
            "searches_used": budget.searches_used,
        }
        if status == "budget_exhausted":
            updates["budget_exhausted_flag"] = True
        return updates

    async def look_up_parts(state: ResearchState) -> dict[str, Any]:
        """One lookup per sub-question in the stored articles, repeated after each new article."""
        queries = [part["text"] for part in state["sub_questions"]]
        calls_before = int(state.get("retrieve_calls") or 0)
        labels = await look_up(
            deps,
            run_id=uuid.UUID(state["run_id"]),
            queries=queries,
            limit=DETAILED_EVIDENCE_LIMIT,
            mode="detailed",
            calls_before=calls_before,
        )
        # Not added to the earlier labels: this lookup saw every article read so far.
        return {"evidence_labels": labels, "retrieve_calls": calls_before + len(queries)}

    async def judge(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        await set_run_phase(deps, run_id, "judging")
        draft = state.get("draft")
        if not draft:
            return {
                "judge_verdict": {
                    "verdict": "pass",
                    "claim_judgments": [],
                    "sub_question_coverage": [],
                    "missing_aspects": [],
                    "suggested_queries": [],
                    "summary": "",
                }
            }
        budget = await read_budget(deps, run_id)
        revision_round = int(state.get("revision_round") or 0)
        try:
            res = await call_model(
                deps,
                state,
                stage="judge",
                schema=JudgeVerdict,
                messages=build_judge_messages(
                    question=state["question"],
                    sub_questions=state.get("sub_questions") or [],
                    draft=draft,
                    evidence_by_label=await load_evidence_by_label(deps, run_id),
                    drift_warnings=(state.get("validation_report") or {}).get("drift_warnings")
                    or [],
                    searches_left=budget.searches_left,
                    fetches_left=budget.fetches_left,
                    revision_round=revision_round,
                ),
                call_key=f"judge:{revision_round}",
                answering=True,
            )
        except CostReserveReachedError:
            return {"cost_cap_hit": True, "revision_triggered": False}
        except (ProviderUnavailableError, InvalidModelOutputError):
            # The citations are already checked in code; losing the answer would be worse.
            logger.warning("judge_failed_answer_kept", run_id=state["run_id"])
            return {"revision_triggered": False}

        verdict = res.parsed
        await emit_run_event(
            deps,
            run_id,
            event_key=f"judge:{revision_round}",
            event_type="judge.verdict",
            visibility="detail",
            phase="judging",
            headline=None,
            payload={"verdict": verdict.verdict, "revision_round": revision_round},
        )
        updates: dict[str, Any] = {
            "judge_verdict": verdict.model_dump(),
            "claim_support": _support_by_claim_text(draft, verdict),
            "revision_triggered": False,
            **budget.counters(),
        }
        if _should_revise(state, verdict, budget):
            updates["revision_triggered"] = True
            updates["revision_round"] = 1
            updates["judge_notes"] = verdict.missing_aspects + [
                f"Suggested query: {query}" for query in verdict.suggested_queries
            ]
        return updates

    async def rewrite(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        await set_run_phase(deps, run_id, "revising")
        unsupported = _unsupported_texts(state)
        updates: dict[str, Any] = {
            "writer_retries": int(state.get("writer_retries") or 0) + 1,
            "dropped_claims_count": int(state.get("dropped_claims_count") or 0) + len(unsupported),
        }
        previous = AnswerDraft.model_validate(state.get("draft"))
        draft = previous.model_copy(deep=True)
        try:
            res = await call_model(
                deps,
                state,
                stage="rewrite",
                schema=AnswerDraft,
                messages=build_rewrite_messages(
                    question=state["question"],
                    draft=dict(state.get("draft") or {}),
                    judge_verdict=dict(state.get("judge_verdict") or {}),
                    evidence_by_label=await load_evidence_by_label(deps, run_id),
                ),
                call_key="rewrite:0",
                answering=True,
            )
            draft = res.parsed
        except CostReserveReachedError:
            updates["cost_cap_hit"] = True
        except (ProviderUnavailableError, InvalidModelOutputError):
            logger.warning("rewrite_failed_dropping_unsupported_claims", run_id=state["run_id"])
        # The rewrite may fail, keep a rejected claim or drop it silently: code has the last word.
        draft.gaps = [
            *previous.gaps,
            *(
                GapItem(
                    sub_question_id=claim.sub_question_id,
                    kind="unverified_claim",
                    detail=f"The cited sources do not support: {claim.text[:160]}",
                )
                for section in previous.sections
                for claim in section.claims
                if claim.text in unsupported
            ),
        ]
        for section in draft.sections:
            section.claims = [c for c in section.claims if c.text not in unsupported]
        return updates | {"draft": draft.model_dump()}

    def route_after_analyze(state: ResearchState) -> str:
        if state.get("out_of_scope"):
            return "write"
        if needs_clarification(state):
            return "clarify"
        return "decompose"

    def route_after_decide(state: ResearchState) -> list[Send] | str:
        nxt = state.get("next_action") or {}
        if nxt.get("action") == "search":
            return "search_node"
        if nxt.get("action") == "fetch":
            return fetch_sends(state)
        return "write"

    def route_after_collect(state: ResearchState) -> str:
        return "look_up_parts" if read_something(state) else "decide"

    def route_after_validate(state: ResearchState) -> str:
        report = state.get("validation_report") or {}
        if report.get("action") == "retry_writer":
            return "write"
        return "finalize" if state.get("out_of_scope") else "judge"

    def route_after_judge(state: ResearchState) -> str:
        if state.get("revision_triggered"):
            return "decide"
        return "rewrite" if _unsupported_texts(state) else "finalize"

    builder = StateGraph(ResearchState)
    builder.add_node("intake", shared["intake"])
    builder.add_node("analyze", shared["analyze"], retry_policy=LLM_RETRY_POLICY)
    builder.add_node("clarify", shared["clarify"])
    builder.add_node("decompose", decompose, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("decide", decide, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("search_node", search_node)
    builder.add_node("fetch_article", shared["fetch_article"])
    builder.add_node("collect", shared["collect"], defer=True)
    builder.add_node("look_up_parts", look_up_parts)
    builder.add_node("write", shared["write"], retry_policy=LLM_RETRY_POLICY)
    builder.add_node("validate_citations", shared["validate_citations"])
    builder.add_node("judge", judge, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("rewrite", rewrite, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("validate_post_rewrite", shared["validate_citations"])
    builder.add_node("finalize", shared["finalize"])

    builder.add_edge(START, "intake")
    builder.add_edge("intake", "analyze")
    builder.add_conditional_edges(
        "analyze",
        route_after_analyze,
        ["clarify", "decompose", "write"],
    )
    builder.add_edge("clarify", "decompose")
    builder.add_edge("decompose", "look_up_parts")
    builder.add_edge("look_up_parts", "decide")
    builder.add_conditional_edges(
        "decide",
        route_after_decide,
        ["search_node", "fetch_article", "write"],
    )
    builder.add_edge("search_node", "decide")
    builder.add_edge("fetch_article", "collect")
    builder.add_conditional_edges("collect", route_after_collect, ["look_up_parts", "decide"])
    builder.add_edge("write", "validate_citations")
    builder.add_conditional_edges(
        "validate_citations",
        route_after_validate,
        ["write", "judge", "finalize"],
    )
    builder.add_conditional_edges(
        "judge",
        route_after_judge,
        ["decide", "rewrite", "finalize"],
    )
    builder.add_edge("rewrite", "validate_post_rewrite")
    builder.add_edge("validate_post_rewrite", "finalize")
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer)
