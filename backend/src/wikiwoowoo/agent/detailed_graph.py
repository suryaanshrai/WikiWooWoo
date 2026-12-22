"""Detailed mode: sub-questions, a research loop, a judge and at most one revision."""

from __future__ import annotations

import uuid
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from wikiwoowoo.agent.candidates import (
    addressable,
    fetch_action,
    fetch_sends,
    new_candidates,
    unread,
)
from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.evidence import (
    MAX_RETRIEVE_CALLS_PER_RUN,
    load_evidence,
    load_evidence_by_label,
    retrieve_passages,
)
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
    DETAILED_EVIDENCE_LIMIT,
    LLM_RETRY_POLICY,
    call_model,
    make_shared_nodes,
    needs_clarification,
    retrieval_query,
    support_by_claim_text,
)
from wikiwoowoo.agent.state import ResearchState
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    ProviderUnavailableError,
)

logger = get_logger(__name__)

MAX_SUB_QUESTIONS = 3
MAX_RESEARCH_TURNS = 10
MIN_REMAINING_STEPS_TO_CONTINUE = 12
MIN_REMAINING_STEPS_FOR_REVISION = 16


def _unsupported_texts(state: ResearchState) -> set[str]:
    support = state.get("claim_support") or {}
    draft = state.get("draft") or {}
    return {
        cl["text"]
        for sec in draft.get("sections") or []
        for cl in sec["claims"]
        if support.get(cl["text"]) == "unsupported"
    }


def _affordable_action(action: str, budget: RunBudget, retrieves_left: int) -> str:
    """The model's choice, or the next best thing when there is no budget left for it."""
    if action == "search" and budget.can_search:
        return action
    if action == "fetch" and budget.can_fetch:
        return action
    if action != "finish" and retrieves_left > 0:
        return "retrieve"
    return "finish"


def _should_revise(state: ResearchState, verdict: JudgeVerdict, budget: RunBudget) -> bool:
    """One more research round, if the judge misses something and the budget allows it."""
    return (
        verdict.verdict == "revise"
        and not state.get("revision_round")
        and any(c.status in ("missing", "partial") for c in verdict.sub_question_coverage)
        and (budget.can_search or budget.can_fetch)
        and not state.get("cost_cap_hit")
        and int(state.get("remaining_steps") or 60) > MIN_REMAINING_STEPS_FOR_REVISION
    )


def build_detailed_graph(deps: AgentDeps, *, checkpointer: Any) -> Any:
    shared = make_shared_nodes(deps, mode="detailed")

    async def decompose(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        await set_run_phase(deps, run_id, "decomposing")
        both_meanings = (
            (state.get("ambiguity_options") or [])[:2]
            if state.get("non_interactive_dual")
            else []
        )
        try:
            res = await call_model(
                deps,
                state,
                stage="decompose",
                schema=DecomposeOutput,
                messages=build_decompose_messages(
                    question=state["question"],
                    interpretation=state.get("interpretation"),
                    non_interactive_dual=bool(both_meanings),
                    dual_options=both_meanings,
                ),
                call_key="decompose",
            )
        except CostReserveReachedError:
            return {
                "cost_cap_hit": True,
                "sub_questions": [{"sq_id": "sq1", "text": state["question"], "queries": []}],
            }
        parts = [
            {"text": part.text, "queries": part.queries}
            for part in res.parsed.sub_questions[:MAX_SUB_QUESTIONS]
        ]
        if both_meanings and len(parts) < 2:
            parts = [
                {
                    "text": f"{state['question']} (meaning: {meaning['label']})",
                    "queries": [meaning["label"]],
                }
                for meaning in both_meanings
            ]
        if not parts:
            first_query = state.get("first_query") or state["question"][:100]
            parts = [{"text": state["question"], "queries": [first_query]}]
        # Numbered here: an id repeated by the model would overwrite another sub-question.
        return {"sub_questions": [{"sq_id": f"sq{i}", **part} for i, part in enumerate(parts, 1)]}

    async def decide(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        budget = await read_budget(deps, run_id)
        turns = int(state.get("research_turns") or 0)
        retrieves = int(state.get("retrieve_calls") or 0)
        retrieves_left = max(0, MAX_RETRIEVE_CALLS_PER_RUN - retrieves)
        budget_used_up = not budget.can_search and not budget.can_fetch

        if (
            state.get("cost_cap_hit")
            or int(state.get("remaining_steps") or 60) <= MIN_REMAINING_STEPS_TO_CONTINUE
            or turns >= MAX_RESEARCH_TURNS
            or (budget_used_up and retrieves >= 1)
        ):
            return {
                "next_action": {"action": "finish", "reason": "guard_stop"},
                "budget_exhausted_flag": bool(
                    state.get("budget_exhausted_flag") or budget_used_up
                ),
                **budget.counters(),
            }

        candidates = addressable(state.get("candidates") or [])
        outcomes = state.get("article_outcomes") or []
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
                    retrieves_left=retrieves_left,
                    candidates=candidates,
                    article_outcomes=outcomes,
                    evidence=await load_evidence(
                        deps, run_id=run_id, limit=DETAILED_EVIDENCE_LIMIT
                    ),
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
        wanted = [
            c["page_id"]
            for c in unread(state.get("candidates") or [], outcomes)
            if c["page_id"] in decision.page_ids
        ]
        return {
            "next_action": {
                "action": _affordable_action(decision.action, budget, retrieves_left),
                # Numbered here: a repeated id would replay the result of an earlier search.
                "unit_id": f"s{budget.searches_used + 1}",
                "query": decision.query.strip(),
                **fetch_action(wanted[: budget.fetches_left], candidates),
                "k": decision.k or 8,
                "reason": decision.reason,
            },
            "research_turns": turns + 1,
            **budget.counters(),
        }

    async def search_node(state: ResearchState) -> dict[str, Any]:
        action = state.get("next_action") or {}
        query = str(action.get("query") or state.get("first_query") or state["question"])[:300]
        status, found, budget = await search_wikipedia(
            deps, run_id=uuid.UUID(state["run_id"]), unit_key=action["unit_id"], query=query
        )
        updates: dict[str, Any] = {
            "candidates": new_candidates(state.get("candidates") or [], found),
            "search_log": [f"{query!r}: {status}, {len(found)} results"],
            "searches_used": budget.searches_used,
        }
        if status == "budget_exhausted":
            updates["budget_exhausted_flag"] = True
        return updates

    async def retrieve_node(state: ResearchState) -> dict[str, Any]:
        action = state.get("next_action") or {}
        call_no = int(state.get("retrieve_calls") or 0) + 1
        items = await retrieve_passages(
            deps,
            run_id=uuid.UUID(state["run_id"]),
            query=str(action.get("query") or retrieval_query(state)),
            mode="detailed",
            k=int(action.get("k") or 8),
            call_no=call_no,
        )
        return {"evidence_labels": [i.label for i in items], "retrieve_calls": call_no}

    async def collect_evidence(state: ResearchState) -> dict[str, Any]:
        """Search the read articles once more for each sub-question before writing."""
        call_no = int(state.get("retrieve_calls") or 0)
        labels: list[str] = []
        for part in state.get("sub_questions") or []:
            if call_no >= MAX_RETRIEVE_CALLS_PER_RUN:
                break
            call_no += 1
            items = await retrieve_passages(
                deps,
                run_id=uuid.UUID(state["run_id"]),
                query=part["text"] or next(iter(part["queries"]), state["question"]),
                mode="detailed",
                call_no=call_no,
            )
            labels.extend(item.label for item in items)
        return {"evidence_labels": labels, "retrieve_calls": call_no}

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
                    light=False,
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
            "claim_support": support_by_claim_text(draft, verdict),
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
        if state.get("cost_cap_hit"):
            return "collect_evidence"
        if needs_clarification(state):
            return "clarify"
        return "decompose"

    def route_after_decide(state: ResearchState) -> list[Send] | str:
        nxt = state.get("next_action") or {}
        action = str(nxt.get("action") or "finish")
        if action == "search":
            return "search_node"
        if action == "fetch":
            return fetch_sends(state) or "retrieve_node"
        if action == "retrieve":
            return "retrieve_node"
        return "collect_evidence"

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
    builder.add_node("retrieve_node", retrieve_node)
    builder.add_node("collect_evidence", collect_evidence)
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
        ["clarify", "decompose", "collect_evidence", "write"],
    )
    builder.add_edge("clarify", "decompose")
    builder.add_edge("decompose", "decide")
    builder.add_conditional_edges(
        "decide",
        route_after_decide,
        ["search_node", "fetch_article", "retrieve_node", "collect_evidence"],
    )
    builder.add_edge("search_node", "decide")
    builder.add_edge("fetch_article", "collect")
    builder.add_edge("collect", "retrieve_node")
    builder.add_edge("retrieve_node", "decide")
    builder.add_edge("collect_evidence", "write")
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
