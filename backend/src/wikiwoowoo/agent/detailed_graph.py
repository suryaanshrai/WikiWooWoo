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
from wikiwoowoo.agent.shared_nodes import (
    DETAILED_EVIDENCE_LIMIT,
    LLM_RETRY_POLICY,
    cost_cap_decimal,
    make_shared_nodes,
    retrieval_query,
    support_by_claim_text,
)
from wikiwoowoo.agent.state import ResearchState
from wikiwoowoo.agent.tools import (
    MAX_RETRIEVE_CALLS_PER_RUN,
    AgentDeps,
    emit_run_event,
    exec_retrieve_passages,
    exec_search_wikipedia,
    get_run_budget_snapshot,
    load_all_run_evidence_map,
    load_evidence_for_write,
    set_run_phase,
)
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    ProviderUnavailableError,
)

logger = get_logger(__name__)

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


def build_detailed_graph(deps: AgentDeps, *, checkpointer: Any) -> Any:
    """Compile the detailed-mode LangGraph pipeline (D-27, D-31, D-35, D-48)."""
    shared = make_shared_nodes(deps, mode="detailed")

    async def decompose(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        await set_run_phase(deps, run_id, "decomposing")
        dual = bool(state.get("non_interactive_dual", False))
        opts = list(state.get("ambiguity_options") or [])
        try:
            res = await deps.gateway.invoke_structured(
                stage="decompose",
                schema=DecomposeOutput,
                messages=build_decompose_messages(
                    question=state["question"],
                    interpretation=state.get("interpretation"),
                    non_interactive_dual=dual,
                    dual_options=opts[:2] if dual else (),
                ),
                mode="detailed",
                run_id=run_id,
                call_key="decompose",
                preset_id=state["preset_id"],
                is_pre_write=True,
                cost_cap_usd=cost_cap_decimal(deps),
                trace_id=state["run_id"],
            )
            # Ids are minted here: a repeated id would overwrite another sub-question.
            sqs = [
                {**sq.model_dump(), "sq_id": f"sq{i}"}
                for i, sq in enumerate(res.parsed.sub_questions[:3], 1)
            ]
            if dual and len(sqs) < 2:
                sqs = [
                    {
                        "sq_id": f"sq{i}",
                        "text": f"{state['question']} (meaning: {o['label']})",
                        "queries": [o["label"]],
                    }
                    for i, o in enumerate(opts[:2], 1)
                ]
            if not sqs:
                sqs = [
                    {
                        "sq_id": "sq1",
                        "text": state["question"],
                        "queries": [state.get("first_query") or state["question"][:100]],
                    }
                ]
            return {"sub_questions": sqs}
        except CostReserveReachedError:
            return {
                "cost_cap_hit": True,
                "sub_questions": [{"sq_id": "sq1", "text": state["question"], "queries": []}],
            }

    async def decide(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        snap = await get_run_budget_snapshot(deps, run_id)
        searches_left = max(0, 3 - snap["searches_used"])
        fetches_left = max(0, 3 - snap["fetches_used"])
        fetch_failures_left = max(0, 3 - snap["fetch_failures"])
        turns = int(state.get("research_turns") or 0)
        retrieves = int(state.get("retrieve_calls") or 0)
        turns_left = max(0, MAX_RESEARCH_TURNS - turns)
        retrieves_left = max(0, MAX_RETRIEVE_CALLS_PER_RUN - retrieves)
        rem_steps = int(state.get("remaining_steps") or 60)

        # Hard runtime guards (agent-and-tools.md §2).
        if (
            state.get("cost_cap_hit")
            or rem_steps <= MIN_REMAINING_STEPS_TO_CONTINUE
            or turns >= MAX_RESEARCH_TURNS
            or (
                searches_left == 0
                and (fetches_left == 0 or fetch_failures_left == 0)
                and retrieves >= 1
            )
        ):
            budget_hit = searches_left == 0 and (fetches_left == 0 or fetch_failures_left == 0)
            return {
                "next_action": {"action": "finish", "reason": "guard_stop"},
                "searches_used": snap["searches_used"],
                "fetches_used": snap["fetches_used"],
                "fetch_failures": snap["fetch_failures"],
                "lookups_used": snap["lookups_used"],
                "budget_exhausted_flag": bool(state.get("budget_exhausted_flag") or budget_hit),
            }

        candidates = addressable(state.get("candidates") or [])
        outcomes = list(state.get("article_outcomes") or [])
        evidence = await load_evidence_for_write(deps, run_id=run_id, limit=DETAILED_EVIDENCE_LIMIT)
        try:
            res = await deps.gateway.invoke_structured(
                stage="decide",
                schema=DecideActionOutput,
                messages=build_decide_messages(
                    question=state["question"],
                    interpretation=state.get("interpretation"),
                    sub_questions=list(state.get("sub_questions") or []),
                    searches_left=searches_left,
                    fetches_left=fetches_left,
                    fetch_failures_left=fetch_failures_left,
                    turns_left=turns_left,
                    retrieves_left=retrieves_left,
                    candidates=candidates,
                    article_outcomes=outcomes,
                    evidence=evidence,
                    search_log=list(state.get("search_log") or []),
                    judge_notes=list(state.get("judge_notes") or []),
                ),
                mode="detailed",
                run_id=run_id,
                call_key=f"decide:{turns}",
                preset_id=state["preset_id"],
                is_pre_write=True,
                cost_cap_usd=cost_cap_decimal(deps),
                trace_id=state["run_id"],
            )
        except CostReserveReachedError:
            return {
                "cost_cap_hit": True,
                "next_action": {"action": "finish", "reason": "cost_cap"},
                "searches_used": snap["searches_used"],
                "fetches_used": snap["fetches_used"],
                "fetch_failures": snap["fetch_failures"],
            }

        act = res.parsed
        chosen = act.action
        # Enforce zero-budget downgrades in Python.
        if chosen == "search" and searches_left == 0:
            chosen = "retrieve" if retrieves_left > 0 else "finish"
        elif chosen == "fetch" and (fetches_left == 0 or fetch_failures_left == 0):
            chosen = "retrieve" if retrieves_left > 0 else "finish"
        elif chosen == "retrieve" and retrieves_left == 0:
            chosen = "finish"

        wanted = [
            c["page_id"]
            for c in unread(state.get("candidates") or [], outcomes)
            if c["page_id"] in act.page_ids
        ]
        next_action = {
            "action": chosen,
            # Minted here: a unit id repeated by the model would replay the earlier search.
            "unit_id": f"s{snap['searches_used'] + 1}",
            "query": act.query.strip(),
            **fetch_action(wanted[:fetches_left], candidates),
            "k": act.k or 8,
            "reason": act.reason,
        }
        return {
            "next_action": next_action,
            "research_turns": turns + 1,
            "searches_used": snap["searches_used"],
            "fetches_used": snap["fetches_used"],
            "fetch_failures": snap["fetch_failures"],
            "lookups_used": snap["lookups_used"],
        }

    async def search_node(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        nxt = state.get("next_action") or {}
        unit_key = str(nxt.get("unit_id") or f"s{int(state.get('searches_used') or 0) + 1}")
        query = str(nxt.get("query") or state.get("first_query") or state["question"])[:300]
        status, cands, snap = await exec_search_wikipedia(
            deps, run_id=run_id, unit_key=unit_key, query=query
        )
        new_cands = new_candidates(state.get("candidates") or [], cands)
        updates: dict[str, Any] = {
            "candidates": new_cands,
            "search_log": [f"{query!r}: {status}, {len(cands)} results"],
            "searches_used": snap["searches_used"],
        }
        if status == "budget_exhausted":
            updates["budget_exhausted_flag"] = True
        return updates

    async def retrieve_node(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        nxt = state.get("next_action") or {}
        call_idx = int(state.get("retrieve_calls") or 0) + 1
        query = str(nxt.get("query") or retrieval_query(state))
        k = int(nxt.get("k") or 8)
        items = await exec_retrieve_passages(
            deps,
            run_id=run_id,
            query=query,
            mode="detailed",
            k=k,
            call_idx=call_idx,
        )
        return {
            "evidence_labels": [i.label for i in items],
            "retrieve_calls": call_idx,
        }

    async def collect_evidence(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        sqs = list(state.get("sub_questions") or [])
        call_idx = int(state.get("retrieve_calls") or 0)
        labels: list[str] = []
        if call_idx < MAX_RETRIEVE_CALLS_PER_RUN:
            for sq in sqs[:3]:
                if call_idx >= MAX_RETRIEVE_CALLS_PER_RUN:
                    break
                queries = list(sq.get("queries") or [])
                q = str(sq.get("text") or (queries[0] if queries else state["question"]))
                call_idx += 1
                items = await exec_retrieve_passages(
                    deps,
                    run_id=run_id,
                    query=q,
                    mode="detailed",
                    k=8,
                    call_idx=call_idx,
                )
                labels.extend(i.label for i in items)
        return {"evidence_labels": labels, "retrieve_calls": call_idx}

    async def judge(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        await set_run_phase(deps, run_id, "judging")
        raw_draft = state.get("draft")
        if not raw_draft:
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
        ev_map = await load_all_run_evidence_map(deps, run_id=run_id)
        snap = await get_run_budget_snapshot(deps, run_id)
        rev_round = int(state.get("revision_round") or 0)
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
                    searches_left=max(0, 3 - snap["searches_used"]),
                    fetches_left=max(0, 3 - snap["fetches_used"]),
                    revision_round=rev_round,
                    light=False,
                ),
                mode="detailed",
                run_id=run_id,
                call_key=f"judge:{rev_round}",
                preset_id=state["preset_id"],
                is_pre_write=False,
                cost_cap_usd=cost_cap_decimal(deps),
                trace_id=state["run_id"],
            )
            verdict = res.parsed
            updates: dict[str, Any] = {
                "judge_verdict": verdict.model_dump(),
                "claim_support": support_by_claim_text(raw_draft, verdict),
                "searches_used": snap["searches_used"],
                "fetches_used": snap["fetches_used"],
                "fetch_failures": snap["fetch_failures"],
                "revision_triggered": False,
            }
            if (
                verdict.verdict == "revise"
                and rev_round == 0
                and any(c.status in ("missing", "partial") for c in verdict.sub_question_coverage)
                and (
                    snap["searches_used"] < 3
                    or (snap["fetches_used"] < 3 and snap["fetch_failures"] < 3)
                )
                and not state.get("cost_cap_hit")
                and int(state.get("remaining_steps") or 60) > MIN_REMAINING_STEPS_FOR_REVISION
            ):
                notes = list(verdict.missing_aspects) + [
                    f"Suggested query: {q}" for q in verdict.suggested_queries
                ]
                updates["revision_round"] = 1
                updates["revision_triggered"] = True
                updates["judge_notes"] = notes
            await emit_run_event(
                deps,
                run_id,
                event_key=f"judge:{rev_round}",
                event_type="judge.verdict",
                visibility="detail",
                phase="judging",
                headline=None,
                payload={"verdict": verdict.verdict, "revision_round": rev_round},
            )
            return updates
        except CostReserveReachedError:
            return {"cost_cap_hit": True, "revision_triggered": False}
        except (ProviderUnavailableError, InvalidModelOutputError):
            # The citations are already checked in code; losing the answer would be worse.
            logger.warning("judge_failed_answer_kept", run_id=state["run_id"])
            return {"revision_triggered": False}

    async def rewrite(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        await set_run_phase(deps, run_id, "revising")
        ev_map = await load_all_run_evidence_map(deps, run_id=run_id)
        unsupported = _unsupported_texts(state)
        updates: dict[str, Any] = {
            "writer_retries": int(state.get("writer_retries") or 0) + 1,
            "dropped_claims_count": int(state.get("dropped_claims_count") or 0) + len(unsupported),
        }
        previous = AnswerDraft.model_validate(state.get("draft"))
        draft = previous.model_copy(deep=True)
        try:
            res = await deps.gateway.invoke_structured(
                stage="rewrite",
                schema=AnswerDraft,
                messages=build_rewrite_messages(
                    question=state["question"],
                    draft=dict(state.get("draft") or {}),
                    judge_verdict=dict(state.get("judge_verdict") or {}),
                    evidence_by_label=ev_map,
                ),
                mode="detailed",
                run_id=run_id,
                call_key="rewrite:0",
                preset_id=state["preset_id"],
                is_pre_write=False,
                cost_cap_usd=cost_cap_decimal(deps),
                trace_id=state["run_id"],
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
        if (
            state.get("interactive")
            and state.get("ambiguity_options")
            and not state.get("clarification_answer")
        ):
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
    builder.add_node("clarify", shared["clarify"])  # NO RetryPolicy
    builder.add_node("decompose", decompose, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("decide", decide, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("search_node", search_node)  # NO RetryPolicy
    builder.add_node("fetch_article", shared["fetch_article"])  # NO RetryPolicy
    builder.add_node("collect", shared["collect"], defer=True)
    builder.add_node("retrieve_node", retrieve_node)
    builder.add_node("collect_evidence", collect_evidence)
    builder.add_node("write", shared["write"], retry_policy=LLM_RETRY_POLICY)
    builder.add_node("validate_citations", shared["validate_citations"])
    builder.add_node("judge", judge, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("rewrite", rewrite, retry_policy=LLM_RETRY_POLICY)
    builder.add_node("validate_post_rewrite", shared["validate_citations"])
    builder.add_node("finalize", shared["finalize"])  # NO RetryPolicy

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
