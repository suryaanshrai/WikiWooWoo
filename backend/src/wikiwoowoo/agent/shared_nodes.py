"""Graph steps used by both fast and detailed mode."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from contextlib import suppress
from decimal import Decimal
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.types import RetryPolicy, interrupt
from pydantic import BaseModel

from wikiwoowoo.agent.ambiguity import (
    assume_meaning,
    evaluate_ambiguity,
    option_page_ids,
    other_subjects,
    resolve_interpretation,
)
from wikiwoowoo.agent.prompts import (
    build_analyze_messages,
    build_score_ambiguity_messages,
    build_write_messages,
)
from wikiwoowoo.agent.schemas import (
    AmbiguityScoreOutput,
    AnalyzeInitialOutput,
    AnswerDraft,
    ClarificationReply,
    JudgeVerdict,
)
from wikiwoowoo.agent.state import FLOW_VERSION, ResearchState
from wikiwoowoo.agent.tools import (
    AgentDeps,
    emit_run_event,
    exec_fetch_article,
    exec_lookup_titles,
    get_run_budget_snapshot,
    load_all_run_evidence_map,
    load_evidence_for_write,
    lookup_candidates,
    persist_phase0_metadata,
    set_run_phase,
)
from wikiwoowoo.agent.validator import (
    append_systemic_gaps,
    decide_terminal_status,
    validate_citations,
)
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    ProviderUnavailableError,
)

logger = get_logger(__name__)

FAST_EVIDENCE_LIMIT = 16
FAST_EXTRA_EVIDENCE = 8  # for the part that the first draft could not answer
DETAILED_EVIDENCE_LIMIT = 20
# Keeps the answer JSON well below the write stage's max_output_tokens.
FAST_MAX_CLAIMS = 12
DETAILED_MAX_CLAIMS = 25


def is_llm_node_retryable(exc: BaseException) -> bool:
    """Retry only unexpected transient errors; never retry terminal/cost/interrupt signals."""
    if isinstance(
        exc,
        (
            CostReserveReachedError,
            ProviderUnavailableError,
            InvalidModelOutputError,
            ValueError,
            KeyError,
            TypeError,
        ),
    ):
        return False
    return isinstance(exc, (TimeoutError, ConnectionError, OSError))


LLM_RETRY_POLICY = RetryPolicy(max_attempts=2, retry_on=is_llm_node_retryable)


def cost_cap_decimal(deps: AgentDeps) -> Decimal:
    return Decimal(str(deps.settings.RUN_COST_CAP_USD))


def retrieval_query(state: ResearchState) -> str:
    """The question itself, plus the chosen meaning: a bare title only finds generic passages."""
    return f"{state['question']} {state.get('interpretation') or ''}".strip()


def _attempt_key(state: ResearchState) -> str:
    """Suffix for write/validate keys, unique across writer retries and the revision round."""
    retries = int(state.get("writer_retries") or 0)
    revision = int(state.get("revision_round") or 0)
    return f"r{revision}:{retries}" if revision else str(retries)


def support_by_claim_text(draft: Mapping[str, Any], verdict: JudgeVerdict) -> dict[str, str]:
    """Judge verdicts keyed by claim text, because claim numbers change after a rewrite."""
    texts = [str(cl["text"]) for sec in draft["sections"] for cl in sec["claims"]]
    return {
        texts[cj.claim_no - 1]: cj.verdict
        for cj in verdict.claim_judgments
        if 1 <= cj.claim_no <= len(texts)
    }


def make_shared_nodes(deps: AgentDeps, *, mode: Literal["fast", "detailed"]) -> dict[str, Any]:
    evidence_limit = FAST_EVIDENCE_LIMIT if mode == "fast" else DETAILED_EVIDENCE_LIMIT

    async def intake(state: ResearchState) -> dict[str, Any]:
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

    async def analyze(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        await set_run_phase(deps, run_id, "analyzing")
        try:
            init_res = await deps.gateway.invoke_structured(
                stage="analyze",
                schema=AnalyzeInitialOutput,
                messages=build_analyze_messages(
                    question=state["question"],
                    interactive=state["interactive"],
                    mode=mode,
                ),
                mode=mode,
                run_id=run_id,
                call_key="analyze:init",
                preset_id=state["preset_id"],
                is_pre_write=True,
                cost_cap_usd=cost_cap_decimal(deps),
                trace_id=state["run_id"],
            )
        except CostReserveReachedError:
            await emit_run_event(
                deps,
                run_id,
                event_key="cost:cap:analyze",
                event_type="cost.cap_reached",
                visibility="headline",
                phase="analyzing",
                headline="Cost limit reached; preparing best answer",
                payload={"stage": "analyze"},
            )
            return {"cost_cap_hit": True, "first_query": state["question"][:100]}

        parsed = init_res.parsed
        updates: dict[str, Any] = {
            "out_of_scope": parsed.out_of_scope,
            "out_of_scope_reason": parsed.out_of_scope_reason or None,
            "subject_term": parsed.subject_term or state["question"][:60],
            "first_query": parsed.first_query.strip() or state["question"][:100],
        }

        if parsed.out_of_scope:
            await emit_run_event(
                deps,
                run_id,
                event_key="analyze:done",
                event_type="analysis.completed",
                visibility="detail",
                phase="analyzing",
                headline=None,
                payload={"question_type": parsed.question_type, "out_of_scope": True},
            )
            return updates

        suspected = parsed.ambiguity_suspected or parsed.question_type == "ambiguous_candidate"
        if state.get("clarification_answer"):
            # Restarted after a deploy: the user already chose the meaning.
            suspected = False
            updates["first_query"] = state.get("interpretation") or updates["first_query"]
        several_subjects = parsed.question_type in ("comparison", "composite")
        titles = parsed.candidate_titles[:5]
        if suspected:
            # The bare term is itself a meaning ("Apple" is the fruit), so always look it up.
            titles = [str(updates["subject_term"]), *titles]

        # Free title lookup before any search (D-35, D-50).
        entries: list[dict[str, Any]] = []
        if titles and (suspected or several_subjects):
            lookup_status, found = await exec_lookup_titles(deps, run_id=run_id, titles=titles)
            entries = [e for e in found if not e.get("missing")]
            updates["candidates"] = await lookup_candidates(deps, entries)
            if several_subjects:
                updates["pinned_page_ids"] = option_page_ids(
                    [e for e in entries if not e.get("is_disambiguation")]
                )
            if lookup_status != "succeeded":
                entries = [{"title": t} for t in titles]

        if suspected and entries:
            try:
                score_res = await deps.gateway.invoke_structured(
                    stage="analyze",
                    schema=AmbiguityScoreOutput,
                    messages=build_score_ambiguity_messages(
                        question=state["question"],
                        subject_term=str(updates["subject_term"]),
                        lookup_entries=entries,
                    ),
                    mode=mode,
                    run_id=run_id,
                    call_key="analyze:score",
                    preset_id=state["preset_id"],
                    is_pre_write=True,
                    cost_cap_usd=cost_cap_decimal(deps),
                    trace_id=state["run_id"],
                )
                resolved = score_res.parsed.context_resolves_it
                is_ambiguous, options = evaluate_ambiguity(
                    resolved,
                    [i.model_dump() for i in score_res.parsed.interpretations],
                    entries,
                    several_subjects=several_subjects,
                )
                may_ask = state["interactive"] and (
                    mode == "detailed" or deps.settings.FAST_CLARIFY_POSITION != "off"
                )
                if is_ambiguous:
                    updates["ambiguity_options"] = options
                if len(options) >= 2 and not resolved and not (is_ambiguous and may_ask):
                    subjects = updates.get("pinned_page_ids") or []
                    updates |= assume_meaning(options)
                    updates["pinned_page_ids"] += other_subjects(subjects, options)
            except CostReserveReachedError:
                updates["cost_cap_hit"] = True

        snap = await get_run_budget_snapshot(deps, run_id)
        updates["lookups_used"] = snap["lookups_used"]
        await emit_run_event(
            deps,
            run_id,
            event_key="analyze:done",
            event_type="analysis.completed",
            visibility="detail",
            phase="analyzing",
            headline=None,
            payload={
                "question_type": parsed.question_type,
                "ambiguity_options": len(updates.get("ambiguity_options") or []),
                "non_interactive_dual": bool(updates.get("non_interactive_dual", False)),
            },
        )
        return updates

    async def clarify(state: ResearchState) -> dict[str, Any]:
        # MUST be the first statement (pitfalls.md 6.3); never wrap in try/except (6.4).
        reply = interrupt(
            {
                "prompt": f"Which {state.get('subject_term') or 'meaning'} did you mean?",
                "options": list(state.get("ambiguity_options") or []),
                "allow_free_text": True,
            },
            response_schema=ClarificationReply,
        )
        reply_dict = reply.model_dump() if isinstance(reply, BaseModel) else dict(reply)
        options = list(state.get("ambiguity_options") or [])
        interp = resolve_interpretation(reply_dict, options)
        updates = {
            "clarification_answer": reply_dict,
            "interpretation": interp,
            "pinned_page_ids": option_page_ids([o for o in options if o["label"] == interp])
            + other_subjects(state.get("pinned_page_ids") or [], options),
        }
        if not options or interp != options[0]["label"]:
            # The first query was a guess at the likeliest meaning, which the user rejected.
            updates["first_query"] = interp
        return updates

    async def fetch_article_node(branch_input: dict[str, Any]) -> dict[str, Any]:
        run_id = uuid.UUID(str(branch_input["run_id"]))
        outcome = await exec_fetch_article(
            deps,
            run_id=run_id,
            page_id=branch_input.get("page_id"),
            title=branch_input.get("title"),
            candidates=list(branch_input.get("candidates") or []),
        )
        return {"article_outcomes": [outcome]}

    async def collect(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        snap = await get_run_budget_snapshot(deps, run_id)
        return {
            "fetches_used": snap["fetches_used"],
            "fetch_failures": snap["fetch_failures"],
        }

    async def write(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        await set_run_phase(deps, run_id, "writing")
        limit = evidence_limit
        if mode == "fast" and state.get("revision_round"):
            limit += FAST_EXTRA_EVIDENCE
        evidence = await load_evidence_for_write(deps, run_id=run_id, limit=limit)
        retries = int(state.get("writer_retries") or 0)
        attempt = _attempt_key(state)
        prev_report = state.get("validation_report") or {}
        retry_violations = (
            list(prev_report.get("violations") or [])
            if retries > 0 and prev_report.get("action") == "retry_writer"
            else []
        )
        try:
            res = await deps.gateway.invoke_structured(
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
                mode=mode,
                run_id=run_id,
                call_key=f"write:{attempt}",
                preset_id=state["preset_id"],
                is_pre_write=False,
                cost_cap_usd=cost_cap_decimal(deps),
                trace_id=state["run_id"],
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

    async def validate_citations_node(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        await set_run_phase(deps, run_id, "validating")
        raw_draft = state.get("draft")
        if not raw_draft:
            return {
                "citations": [],
                "validation_report": {"action": "proceed", "violations": [], "drift_warnings": []},
            }
        draft = AnswerDraft.model_validate(raw_draft)
        ev_map = await load_all_run_evidence_map(deps, run_id=run_id)
        retries = int(state.get("writer_retries") or 0)
        attempt = _attempt_key(state)
        enforce = True if mode == "detailed" else bool(deps.settings.FAST_VALIDATOR_ENABLED)
        has_budget = (not state.get("cost_cap_hit", False)) and state.get("remaining_steps", 20) > 6
        result = validate_citations(
            draft,
            ev_map,
            retry_count=retries,
            has_retry_budget=has_budget,
            enforce_rejection=enforce,
            question=" ".join(
                [retrieval_query(state), *(state.get("other_interpretations") or [])]
            ),
        )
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

    async def finalize(state: ResearchState, config: RunnableConfig) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        user_id = uuid.UUID(state["user_id"])
        worker_id = (config.get("configurable") or {}).get("worker_id")
        await set_run_phase(deps, run_id, "finalizing")

        ev_map = await load_all_run_evidence_map(deps, run_id=run_id)
        raw_draft = state.get("draft")
        if raw_draft:
            draft = AnswerDraft.model_validate(raw_draft)
        else:
            draft = AnswerDraft(
                interpretation=state.get("interpretation") or "",
                assumptions=list(state.get("assumptions") or []),
                other_interpretations=list(state.get("other_interpretations") or []),
                sections=[],
                gaps=[],
                summary="Research could not produce a verified answer from available sources.",
                topics=[],
            )

        # Always resolve evidence labels to immutable citations snapshots (D-52).
        existing_cits = list(state.get("citations") or [])
        final_val = validate_citations(
            draft,
            ev_map,
            retry_count=1,
            has_retry_budget=False,
            enforce_rejection=False,
        )
        draft = final_val.validated_draft
        citations_dicts = [c.to_dict() for c in final_val.citations] if ev_map else existing_cits
        label_to_no = final_val.label_to_no

        cited_page_ids = {int(c["page_id"]) for c in citations_dicts}
        all_gaps = append_systemic_gaps(
            draft.gaps,
            article_outcomes=list(state.get("article_outcomes") or []),
            cited_page_ids=cited_page_ids,
            cost_cap_hit=bool(state.get("cost_cap_hit", False)),
            budget_exhausted=bool(state.get("budget_exhausted_flag", False))
            or int(state.get("searches_used") or 0) >= 3
            or int(state.get("fetches_used") or 0) >= 3,
            has_evidence=bool(ev_map),
            out_of_scope=bool(state.get("out_of_scope", False)),
        )
        draft.gaps = all_gaps

        term_status, end_reason = decide_terminal_status(
            all_gaps,
            dropped_claims=int(state.get("dropped_claims_count") or 0),
            cost_cap_hit=bool(state.get("cost_cap_hit", False)),
            out_of_scope=bool(state.get("out_of_scope", False)),
            has_citations=bool(citations_dicts),
            budget_exhausted=bool(state.get("budget_exhausted_flag", False)),
        )

        verdict_dict = state.get("judge_verdict")
        claim_support = state.get("claim_support") or {}
        sq_coverage: dict[str, str] = {}
        if isinstance(verdict_dict, dict):
            for sqc in verdict_dict.get("sub_question_coverage") or []:
                sq_coverage[str(sqc["sq_id"])] = str(sqc["status"])

        claims_rows: list[dict[str, Any]] = []
        claim_no = 0
        for sec in draft.sections:
            for cl in sec.claims:
                claim_no += 1
                nos = [label_to_no[lbl] for lbl in cl.evidence_labels if lbl in label_to_no]
                claims_rows.append(
                    {
                        "claim_no": claim_no,
                        "sub_question_id": cl.sub_question_id or None,
                        "text": cl.text,
                        "is_key": cl.is_key,
                        "support": claim_support.get(cl.text),
                        "citation_nos": nos,
                    }
                )

        cited_articles: list[dict[str, Any]] = []
        seen_cited: set[int] = set()
        for cit in citations_dicts:
            pid = int(cit["page_id"])
            if pid in seen_cited:
                continue
            seen_cited.add(pid)
            cited_articles.append(
                {
                    "page_id": pid,
                    "title": cit["title"],
                    "url": str(cit["url"]).split("#", 1)[0],
                    "rev_id": cit["rev_id"],
                }
            )

        # The meaning, assumption and alternatives decided in code win over the writer's (FR-8).
        answer_payload = {
            "interpretation": state.get("interpretation") or draft.interpretation or None,
            "assumptions": list(state.get("assumptions") or []) or draft.assumptions,
            "other_interpretations": list(state.get("other_interpretations") or [])
            or draft.other_interpretations,
            "sections": [sec.model_dump() for sec in draft.sections],
            "gaps": [g.model_dump() for g in draft.gaps],
            "summary": draft.summary,
            "topics": draft.topics[:5],
        }

        val_report = state.get("validation_report") or final_val.to_report()

        async with deps.pool.connection() as conn:
            async with conn.transaction():
                completed = await runs_repo.complete_run(
                    conn,
                    run_id=run_id,
                    end_reason=end_reason,
                    answer_payload=answer_payload,
                    validation_report=val_report,
                    judge_verdict=verdict_dict if isinstance(verdict_dict, dict) else None,
                    claims=claims_rows,
                    citations=citations_dicts,
                    worker_id=str(worker_id) if worker_id else None,
                    browser_ack_seconds=deps.settings.BROWSER_ACK_SECONDS,
                )
                if completed:
                    await persist_phase0_metadata(
                        conn,
                        run_id=run_id,
                        user_id=user_id,
                        sub_questions=list(state.get("sub_questions") or []),
                        sq_coverage=sq_coverage,
                        cited_articles=cited_articles,
                        topics=draft.topics,
                    )

        # Prune intermediate checkpoints after terminal commit (pitfalls.md 3.9/3.10).
        if deps.checkpointer is not None and hasattr(deps.checkpointer, "aprune"):
            with suppress(Exception):
                await deps.checkpointer.aprune([state["run_id"]], strategy="keep_latest")

        return {
            "terminal_status": term_status,
            "terminal_end_reason": end_reason,
            "citations": citations_dicts,
            "draft": draft.model_dump(),
        }

    return {
        "intake": intake,
        "analyze": analyze,
        "clarify": clarify,
        "fetch_article": fetch_article_node,
        "collect": collect,
        "write": write,
        "validate_citations": validate_citations_node,
        "finalize": finalize,
    }
