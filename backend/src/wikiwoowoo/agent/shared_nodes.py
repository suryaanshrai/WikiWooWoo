"""Graph steps used by both fast and detailed mode."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from contextlib import suppress
from decimal import Decimal
from typing import Any, Literal

from langchain_core.messages import BaseMessage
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
from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.evidence import load_evidence, load_evidence_by_label
from wikiwoowoo.agent.fetch_tool import fetch_article
from wikiwoowoo.agent.plan import MAX_LOOKUP_CHARS, announce_parts, make_parts
from wikiwoowoo.agent.progress import emit_run_event, read_budget, set_run_phase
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
from wikiwoowoo.agent.search_tools import lookup_candidates, lookup_titles
from wikiwoowoo.agent.state import FLOW_VERSION, ResearchState
from wikiwoowoo.agent.validator import (
    append_systemic_gaps,
    decide_terminal_status,
    validate_citations,
)
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.text import one_line
from wikiwoowoo.db.repos import run_endings, run_metadata
from wikiwoowoo.db.repos.collection import link_run_article
from wikiwoowoo.db.repos.tool_budget import MAX_FETCHES_PER_RUN, MAX_SEARCHES_PER_RUN
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    ProviderUnavailableError,
)
from wikiwoowoo.llm.gateway import GatewayResult
from wikiwoowoo.llm.tracing import observe

logger = get_logger(__name__)

# Keeps the answer JSON well below the write stage's max_output_tokens.
FAST_MAX_CLAIMS = 12
DETAILED_MAX_CLAIMS = 25
# The third article comes from the search, in case the model remembers a title wrongly.
FAST_MAX_NAMED_TITLES = 2


def is_llm_node_retryable(exc: BaseException) -> bool:
    """Only a lost connection is worth another try: the gateway has already handled the rest."""
    return isinstance(exc, OSError)


LLM_RETRY_POLICY = RetryPolicy(max_attempts=2, retry_on=is_llm_node_retryable)


async def call_model[T: BaseModel](
    deps: AgentDeps,
    state: ResearchState,
    *,
    stage: str,
    schema: type[T],
    messages: Sequence[BaseMessage],
    call_key: str,
    answering: bool = False,
) -> GatewayResult[T]:
    """Call one model stage; research calls leave enough of the cost cap for the answer."""
    return await deps.gateway.invoke_structured(
        stage=stage,
        schema=schema,
        messages=messages,
        mode=state["mode"],
        run_id=uuid.UUID(state["run_id"]),
        call_key=call_key,
        preset_id=state["preset_id"],
        is_pre_write=not answering,
        cost_cap_usd=Decimal(str(deps.settings.RUN_COST_CAP_USD)),
    )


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


def support_by_claim_text(draft: Mapping[str, Any], verdict: JudgeVerdict) -> dict[str, str]:
    """Judge verdicts keyed by claim text, because claim numbers change after a rewrite."""
    texts = [str(cl["text"]) for sec in draft["sections"] for cl in sec["claims"]]
    return {
        texts[cj.claim_no - 1]: cj.verdict
        for cj in verdict.claim_judgments
        if 1 <= cj.claim_no <= len(texts)
    }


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


def make_shared_nodes(deps: AgentDeps, *, mode: Literal["fast", "detailed"]) -> dict[str, Any]:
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

    async def choose_meaning(
        state: ResearchState,
        *,
        subject_term: str,
        entries: list[dict[str, Any]],
        subjects: list[int] | None,
    ) -> dict[str, Any]:
        """Ask the user, assume a meaning, or do nothing if the name is clear.

        ``subjects`` are the pages of a question about several things, otherwise None.
        """
        res = await call_model(
            deps,
            state,
            stage="analyze",
            schema=AmbiguityScoreOutput,
            messages=build_score_ambiguity_messages(
                question=state["question"], subject_term=subject_term, lookup_entries=entries
            ),
            call_key="analyze:score",
        )
        resolved = res.parsed.context_resolves_it
        is_ambiguous, options = evaluate_ambiguity(
            resolved,
            [i.model_dump() for i in res.parsed.interpretations],
            entries,
            several_subjects=subjects is not None,
        )
        may_ask = state["interactive"] and (
            mode == "detailed" or deps.settings.FAST_CLARIFY_POSITION != "off"
        )
        updates: dict[str, Any] = {"ambiguity_options": options} if is_ambiguous else {}
        if len(options) >= 2 and not resolved and not (is_ambiguous and may_ask):
            updates |= assume_meaning(options)
            updates["pinned_page_ids"] += other_subjects(subjects or [], options)
        return updates

    async def analyze(state: ResearchState) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        await set_run_phase(deps, run_id, "analyzing")
        is_long = len(state["question"]) > MAX_LOOKUP_CHARS
        # Detailed mode has its own step for this.
        split = mode == "fast" and is_long
        # A long pasted question explains itself, and a rewrite could lose parts of it.
        history = [] if is_long else state.get("history") or []
        try:
            init_res = await call_model(
                deps,
                state,
                stage="analyze",
                schema=AnalyzeInitialOutput,
                messages=build_analyze_messages(
                    question=state["question"],
                    interactive=state["interactive"],
                    mode=mode,
                    split=split,
                    history=history,
                ),
                call_key="analyze:init",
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
        rewritten = one_line(parsed.standalone_question) if history else ""
        if rewritten and rewritten != state["question"]:
            state = {**state, "question": rewritten}
            await emit_run_event(
                deps,
                run_id,
                event_key="analyze:rewritten",
                event_type="question.rewritten",
                visibility="headline",
                phase="analyzing",
                headline=f"Understood as: {rewritten}",
                payload={"question": rewritten},
            )
        updates: dict[str, Any] = {
            "question": state["question"],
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

        if split:
            first_query = str(updates["first_query"])
            updates["sub_questions"] = make_parts(
                [(part, []) for part in parsed.parts] or [(first_query, [])], fallback=first_query
            )
            await announce_parts(deps, run_id, updates["sub_questions"], phase="analyzing")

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

        if mode == "fast" and parsed.question_type == "simple" and not suspected:
            # Looked up together with the search, which saves a round trip.
            updates["named_titles"] = titles[:FAST_MAX_NAMED_TITLES]

        # Free title lookup before any search.
        entries: list[dict[str, Any]] = []
        if titles and (suspected or several_subjects):
            lookup_status, found = await lookup_titles(deps, run_id=run_id, titles=titles)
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
                updates |= await choose_meaning(
                    state,
                    subject_term=str(updates["subject_term"]),
                    entries=entries,
                    subjects=updates.get("pinned_page_ids"),
                )
            except CostReserveReachedError:
                updates["cost_cap_hit"] = True

        updates["lookups_used"] = (await read_budget(deps, run_id)).lookups_used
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
        # Must come first: the node runs again from the top on resume. Never wrap it in try/except.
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
        run_id = uuid.UUID(branch_input["run_id"])
        outcome = await fetch_article(
            deps,
            run_id=run_id,
            page_id=branch_input["page_id"],
            candidates=branch_input["candidates"],
        )
        return {"article_outcomes": [outcome]}

    async def collect(state: ResearchState) -> dict[str, Any]:
        return (await read_budget(deps, uuid.UUID(state["run_id"]))).counters()

    async def write(state: ResearchState) -> dict[str, Any]:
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
        evidence = await load_evidence_by_label(deps, run_id)
        retries = int(state.get("writer_retries") or 0)
        attempt = _attempt_key(state)
        enforce = True if mode == "detailed" else bool(deps.settings.FAST_VALIDATOR_ENABLED)
        has_budget = (not state.get("cost_cap_hit", False)) and state.get("remaining_steps", 20) > 6
        with observe("check_citations", "evaluator", input=raw_draft) as step:
            result = validate_citations(
                draft,
                evidence,
                retry_count=retries,
                has_retry_budget=has_budget,
                enforce_rejection=enforce,
                question=" ".join(
                    [retrieval_query(state), *(state.get("other_interpretations") or [])]
                ),
                rewrite_for_summary=mode == "detailed",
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

    async def finalize(state: ResearchState, config: RunnableConfig) -> dict[str, Any]:
        run_id = uuid.UUID(state["run_id"])
        user_id = uuid.UUID(state["user_id"])
        worker_id = (config.get("configurable") or {}).get("worker_id")
        await set_run_phase(deps, run_id, "finalizing")

        evidence = await load_evidence_by_label(deps, run_id)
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

        checked = validate_citations(
            draft,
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

        verdict = state.get("judge_verdict")
        coverage = {
            item["sq_id"]: item["status"]
            for item in (verdict or {}).get("sub_question_coverage") or []
        }

        # The meaning, assumption and alternatives decided in code win over the writer's.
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

        val_report = state.get("validation_report") or checked.to_report()

        async with deps.pool.connection() as conn:
            completed = await run_endings.complete_run(
                conn,
                run_id=run_id,
                end_reason=end_reason,
                answer_payload=answer_payload,
                validation_report=val_report,
                judge_verdict=verdict,
                claims=_claim_rows(draft, checked.label_to_no, state.get("claim_support") or {}),
                citations=citations,
                worker_id=str(worker_id) if worker_id else None,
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
                    conn, run_id=run_id, user_id=user_id, topics=draft.topics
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
