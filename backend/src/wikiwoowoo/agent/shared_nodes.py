"""Graph steps used by both fast and detailed mode."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from contextlib import suppress
from functools import partial
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import RetryPolicy

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.evidence import load_evidence, load_evidence_by_label
from wikiwoowoo.agent.fetch_tool import fetch_article
from wikiwoowoo.agent.model_calls import call_model as call_model
from wikiwoowoo.agent.progress import emit_run_event, read_budget, set_run_phase
from wikiwoowoo.agent.prompts import build_write_messages
from wikiwoowoo.agent.schemas import AnswerDraft
from wikiwoowoo.agent.state import FLOW_VERSION, ResearchState
from wikiwoowoo.agent.understanding import analyze, clarify
from wikiwoowoo.agent.validator import (
    TerminalEndReason,
    ValidationResult,
    append_systemic_gaps,
    decide_terminal_status,
    validate_citations,
)
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.db.repos import run_endings, run_metadata
from wikiwoowoo.db.repos.collection import link_run_article
from wikiwoowoo.db.repos.run_submission import RunMode
from wikiwoowoo.db.repos.tool_budget import MAX_FETCHES_PER_RUN, MAX_SEARCHES_PER_RUN
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    ProviderUnavailableError,
)
from wikiwoowoo.llm.tracing import observe

logger = get_logger(__name__)

# Keeps the answer JSON well below the write stage's max_output_tokens.
FAST_MAX_CLAIMS = 12
DETAILED_MAX_CLAIMS = 25


def is_llm_node_retryable(exc: BaseException) -> bool:
    """Only a lost connection is worth another try: the gateway has already handled the rest."""
    return isinstance(exc, OSError)


LLM_RETRY_POLICY = RetryPolicy(max_attempts=2, retry_on=is_llm_node_retryable)


def needs_clarification(state: ResearchState) -> bool:
    return bool(
        state["interactive"]
        and state.get("ambiguity_options")
        and not state.get("clarification_answer")
    )


def retrieval_query(state: ResearchState) -> str:
    """The question itself, plus the chosen meaning: a bare title only finds generic passages."""
    return f"{state['question']} {state.get('interpretation') or ''}".strip()


def _attempt_key(state: ResearchState) -> str:
    """Suffix for write/validate keys, unique across writer retries and the revision round."""
    retries = int(state.get("writer_retries") or 0)
    revision = int(state.get("revision_round") or 0)
    return f"r{revision}:{retries}" if revision else str(retries)


def _claim_rows(
    draft: AnswerDraft, label_to_no: Mapping[str, int], support: Mapping[str, str]
) -> list[dict[str, Any]]:
    claims = [claim for section in draft.sections for claim in section.claims]
    return [
        {
            "claim_no": claim_no,
            "sub_question_id": claim.sub_question_id or None,
            "text": claim.text,
            "is_key": claim.is_key,
            "support": support.get(claim.text),
            "citation_nos": [label_to_no[x] for x in claim.evidence_labels if x in label_to_no],
        }
        for claim_no, claim in enumerate(claims, 1)
    ]


def _cited_articles(citations: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One entry per article, linking to the page instead of a section."""
    articles: dict[int, dict[str, Any]] = {}
    for cit in citations:
        page_id = int(cit["page_id"])
        articles.setdefault(
            page_id,
            {
                "page_id": page_id,
                "title": cit["title"],
                "url": str(cit["url"]).split("#", 1)[0],
                "rev_id": cit["rev_id"],
            },
        )
    return list(articles.values())


async def intake(state: ResearchState, *, deps: AgentDeps) -> dict[str, Any]:
    run_id = uuid.UUID(state["run_id"])
    await set_run_phase(deps, run_id, "analyzing")
    return {
        "flow_version": state.get("flow_version", FLOW_VERSION),
        "research_turns": state.get("research_turns", 0),
        "retrieve_calls": state.get("retrieve_calls", 0),
        "writer_retries": state.get("writer_retries", 0),
        "revision_round": state.get("revision_round", 0),
        "dropped_claims_count": state.get("dropped_claims_count", 0),
        "cost_cap_hit": state.get("cost_cap_hit", False),
        "budget_exhausted_flag": state.get("budget_exhausted_flag", False),
        "assumptions": state.get("assumptions", []),
        "other_interpretations": state.get("other_interpretations", []),
        "non_interactive_dual": state.get("non_interactive_dual", False),
        "judge_notes": state.get("judge_notes", []),
    }


async def fetch_article_node(branch_input: dict[str, Any], *, deps: AgentDeps) -> dict[str, Any]:
    run_id = uuid.UUID(branch_input["run_id"])
    outcome = await fetch_article(
        deps,
        run_id=run_id,
        page_id=branch_input["page_id"],
        candidates=branch_input["candidates"],
    )
    return {"article_outcomes": [outcome]}


async def collect(state: ResearchState, *, deps: AgentDeps) -> dict[str, Any]:
    return (await read_budget(deps, uuid.UUID(state["run_id"]))).counters()


async def write(state: ResearchState, *, deps: AgentDeps, mode: RunMode) -> dict[str, Any]:
    run_id = uuid.UUID(state["run_id"])
    await set_run_phase(deps, run_id, "writing")
    evidence = await load_evidence(deps, run_id, state["evidence_labels"])
    retries = int(state.get("writer_retries") or 0)
    attempt = _attempt_key(state)
    prev_report = state.get("validation_report") or {}
    retry_violations = (
        list(prev_report.get("violations") or [])
        if retries > 0 and prev_report.get("action") == "retry_writer"
        else []
    )
    try:
        res = await call_model(
            deps,
            state,
            stage="write",
            schema=AnswerDraft,
            messages=build_write_messages(
                question=state["question"],
                interpretation=state.get("interpretation"),
                assumptions=list(state.get("assumptions") or []),
                other_interpretations=list(state.get("other_interpretations") or []),
                sub_questions=list(state.get("sub_questions") or []),
                evidence=evidence,
                article_outcomes=list(state.get("article_outcomes") or []),
                non_interactive_dual=bool(state.get("non_interactive_dual", False)),
                out_of_scope_reason=state.get("out_of_scope_reason"),
                cost_cap_hit=bool(state.get("cost_cap_hit", False)),
                budget_exhausted=bool(state.get("budget_exhausted_flag", False)),
                retry_violations=retry_violations,
                max_claims=FAST_MAX_CLAIMS if mode == "fast" else DETAILED_MAX_CLAIMS,
            ),
            call_key=f"write:{attempt}",
            answering=True,
        )
    except CostReserveReachedError:
        # Without an earlier draft, finalize reports the cost cap as the reason for no answer.
        return {"cost_cap_hit": True}
    except (ProviderUnavailableError, InvalidModelOutputError):
        if not state.get("draft"):
            raise
        logger.warning("write_failed_keeping_previous_draft", run_id=state["run_id"])
        return {}
    await emit_run_event(
        deps,
        run_id,
        event_key=f"answer:drafted:{attempt}",
        event_type="answer.drafted",
        visibility="detail",
        phase="writing",
        headline=None,
        payload={"attempt": retries, "sections": len(res.parsed.sections)},
    )
    return {"draft": res.parsed.model_dump(), "dropped_claims_count": 0}


async def validate_citations_node(
    state: ResearchState, *, deps: AgentDeps, mode: RunMode
) -> dict[str, Any]:
    run_id = uuid.UUID(state["run_id"])
    await set_run_phase(deps, run_id, "validating")
    raw_draft = state.get("draft")
    if not raw_draft:
        return {
            "citations": [],
            "validation_report": {"action": "proceed", "violations": [], "drift_warnings": []},
        }
    draft = AnswerDraft.model_validate(raw_draft)
    evidence = await load_evidence_by_label(deps, run_id)
    retries = int(state.get("writer_retries") or 0)
    attempt = _attempt_key(state)
    has_budget = (not state.get("cost_cap_hit", False)) and state.get("remaining_steps", 20) > 6
    with observe("check_citations", "evaluator", input=raw_draft) as step:
        result = validate_citations(
            draft,
            evidence,
            retry_count=retries,
            has_retry_budget=has_budget,
            question=" ".join(
                [retrieval_query(state), *(state.get("other_interpretations") or [])]
            ),
            judged=mode == "detailed",
            out_of_scope=bool(state.get("out_of_scope", False)),
        )
        step.update(output=result.to_report())
    next_retries = retries + 1 if result.action == "retry_writer" else retries
    total_dropped = int(state.get("dropped_claims_count") or 0) + (
        result.dropped_claims if result.action == "proceed" else 0
    )
    await emit_run_event(
        deps,
        run_id,
        event_key=f"validate:{attempt}",
        event_type="citations.validated",
        visibility="detail",
        phase="validating",
        headline=None,
        payload=result.to_report(),
    )
    return {
        "draft": result.validated_draft.model_dump(),
        "validation_report": result.to_report(),
        "citations": [c.to_dict() for c in result.citations],
        "writer_retries": next_retries,
        "dropped_claims_count": total_dropped,
    }


def _empty_draft(state: ResearchState) -> AnswerDraft:
    return AnswerDraft(
        interpretation=state.get("interpretation") or "",
        assumptions=list(state.get("assumptions") or []),
        other_interpretations=list(state.get("other_interpretations") or []),
        sections=[],
        gaps=[],
        summary="Research could not produce a verified answer from available sources.",
        topics=[],
    )


def _answer_payload(state: ResearchState, draft: AnswerDraft) -> dict[str, Any]:
    """The meaning, assumption and alternatives decided in code win over the writer's."""
    return {
        "interpretation": state.get("interpretation") or draft.interpretation or None,
        "assumptions": list(state.get("assumptions") or []) or draft.assumptions,
        "other_interpretations": list(state.get("other_interpretations") or [])
        or draft.other_interpretations,
        "sections": [sec.model_dump() for sec in draft.sections],
        "gaps": [g.model_dump() for g in draft.gaps],
        "summary": draft.summary,
        "topics": draft.topics[:5],
    }


async def _save_answer(
    state: ResearchState,
    *,
    deps: AgentDeps,
    draft: AnswerDraft,
    checked: ValidationResult,
    citations: list[dict[str, Any]],
    end_reason: TerminalEndReason,
    worker_id: str | None,
) -> None:
    """End the run and store its answer, parts, cited articles and topics in one transaction."""
    run_id = uuid.UUID(state["run_id"])
    verdict = state.get("judge_verdict")
    coverage = {
        item["sq_id"]: item["status"] for item in (verdict or {}).get("sub_question_coverage") or []
    }
    async with deps.pool.connection() as conn:
        completed = await run_endings.complete_run(
            conn,
            run_id=run_id,
            end_reason=end_reason,
            answer_payload=_answer_payload(state, draft),
            validation_report=state.get("validation_report") or checked.to_report(),
            judge_verdict=verdict,
            claims=_claim_rows(draft, checked.label_to_no, state.get("claim_support") or {}),
            citations=citations,
            worker_id=worker_id,
            browser_ack_seconds=deps.settings.BROWSER_ACK_SECONDS,
        )
        if completed:
            await run_metadata.save_sub_questions(
                conn,
                run_id=run_id,
                sub_questions=state.get("sub_questions") or [],
                coverage=coverage,
            )
            for article in _cited_articles(citations):
                await link_run_article(conn, run_id=run_id, relation="cited", **article)
            await run_metadata.save_topics(
                conn, run_id=run_id, user_id=uuid.UUID(state["user_id"]), topics=draft.topics
            )


async def finalize(
    state: ResearchState, config: RunnableConfig, *, deps: AgentDeps
) -> dict[str, Any]:
    run_id = uuid.UUID(state["run_id"])
    worker_id = (config.get("configurable") or {}).get("worker_id")
    await set_run_phase(deps, run_id, "finalizing")

    evidence = await load_evidence_by_label(deps, run_id)
    raw_draft = state.get("draft")
    checked = validate_citations(
        AnswerDraft.model_validate(raw_draft) if raw_draft else _empty_draft(state),
        evidence,
        retry_count=1,
        has_retry_budget=False,
        enforce_rejection=False,
    )
    draft = checked.validated_draft
    citations = [c.to_dict() for c in checked.citations]
    draft.gaps = append_systemic_gaps(
        draft.gaps,
        article_outcomes=list(state.get("article_outcomes") or []),
        cited_page_ids={c["page_id"] for c in citations},
        cost_cap_hit=bool(state.get("cost_cap_hit", False)),
        budget_exhausted=bool(state.get("budget_exhausted_flag", False))
        or int(state.get("searches_used") or 0) >= MAX_SEARCHES_PER_RUN
        or int(state.get("fetches_used") or 0) >= MAX_FETCHES_PER_RUN,
        has_evidence=bool(evidence),
        out_of_scope=bool(state.get("out_of_scope", False)),
    )
    terminal_status, end_reason = decide_terminal_status(
        draft.gaps,
        dropped_claims=int(state.get("dropped_claims_count") or 0),
        cost_cap_hit=bool(state.get("cost_cap_hit", False)),
        out_of_scope=bool(state.get("out_of_scope", False)),
        has_citations=bool(citations),
        budget_exhausted=bool(state.get("budget_exhausted_flag", False)),
    )
    await _save_answer(
        state,
        deps=deps,
        draft=draft,
        checked=checked,
        citations=citations,
        end_reason=end_reason,
        worker_id=str(worker_id) if worker_id else None,
    )

    # The run is over: only the last checkpoint is still of use.
    if deps.checkpointer is not None and hasattr(deps.checkpointer, "aprune"):
        with suppress(Exception):
            await deps.checkpointer.aprune([state["run_id"]], strategy="keep_latest")

    return {
        "terminal_status": terminal_status,
        "terminal_end_reason": end_reason,
        "citations": citations,
        "draft": draft.model_dump(),
    }


def make_shared_nodes(deps: AgentDeps, *, mode: RunMode) -> dict[str, Any]:
    return {
        "intake": partial(intake, deps=deps),
        "analyze": partial(analyze, deps=deps, mode=mode),
        "clarify": clarify,
        "fetch_article": partial(fetch_article_node, deps=deps),
        "collect": partial(collect, deps=deps),
        "write": partial(write, deps=deps, mode=mode),
        "validate_citations": partial(validate_citations_node, deps=deps, mode=mode),
        "finalize": partial(finalize, deps=deps),
    }
