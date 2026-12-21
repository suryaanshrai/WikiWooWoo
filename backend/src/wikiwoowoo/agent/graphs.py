"""Fast and Detailed LangGraph StateGraphs for Wikipedia research (M5, D-27..D-65)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from contextlib import suppress
from decimal import Decimal
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy, Send, interrupt
from pydantic import BaseModel

from wikiwoowoo.agent.prompts import (
    build_analyze_messages,
    build_decide_messages,
    build_decompose_messages,
    build_judge_messages,
    build_pick_articles_messages,
    build_rewrite_messages,
    build_score_ambiguity_messages,
    build_write_messages,
)
from wikiwoowoo.agent.schemas import (
    AmbiguityScoreOutput,
    AnalyzeInitialOutput,
    AnswerDraft,
    ClarificationReply,
    DecideActionOutput,
    DecomposeOutput,
    GapItem,
    JudgeVerdict,
    PickArticlesOutput,
)
from wikiwoowoo.agent.state import FLOW_VERSION, ResearchState
from wikiwoowoo.agent.tools import (
    MAX_RETRIEVE_CALLS_PER_RUN,
    AgentDeps,
    emit_run_event,
    exec_fetch_article,
    exec_lookup_titles,
    exec_retrieve_passages,
    exec_search_wikipedia,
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
    extract_numbers_years_and_proper_nouns,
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

AMBIGUITY_LIKELIHOOD_THRESHOLD = 0.20
MAX_AMBIGUITY_OPTIONS = 5
NON_INTERACTIVE_WINNER_THRESHOLD = 0.55
NON_INTERACTIVE_LEAD_THRESHOLD = 0.20
MAX_RESEARCH_TURNS = 10
MIN_REMAINING_STEPS_TO_CONTINUE = 12
MIN_REMAINING_STEPS_FOR_REVISION = 16
FAST_EVIDENCE_LIMIT = 16
FAST_EXTRA_EVIDENCE = 8  # for the part that the first draft could not answer
DETAILED_EVIDENCE_LIMIT = 20
# Keeps the answer JSON well below the write stage's max_output_tokens.
FAST_MAX_CLAIMS = 12
DETAILED_MAX_CLAIMS = 25


def _is_llm_node_retryable(exc: BaseException) -> bool:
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


_LLM_RETRY_POLICY = RetryPolicy(max_attempts=2, retry_on=_is_llm_node_retryable)


def _cost_cap_decimal(deps: AgentDeps) -> Decimal:
    return Decimal(str(deps.settings.RUN_COST_CAP_USD))


def _resolve_interpretation(reply: Mapping[str, Any], options: Sequence[Mapping[str, Any]]) -> str:
    opt_id = reply.get("option_id")
    if opt_id:
        for opt in options:
            if str(opt.get("option_id")) == str(opt_id):
                return str(opt.get("label") or opt_id)
    free_text = reply.get("free_text")
    if free_text:
        return str(free_text).strip()
    if options:
        return str(options[0].get("label") or "")
    return ""


def _evaluate_ambiguity(
    context_resolves_it: bool,
    interpretations: Sequence[Mapping[str, Any]],
    lookup_entries: Sequence[Mapping[str, Any]] = (),
    *,
    several_subjects: bool = False,
) -> tuple[bool, list[dict[str, Any]]]:
    """Trigger ambiguity iff !context_resolves_it and >=2 distinct options >=0.20 (D-35).

    One article is one meaning, however many options the model made of it, and every article
    found by the title lookup is offered even if the model left it out. With several subjects
    that does not hold: "Microsoft" is no meaning of "Apple" in "compare Apple and Microsoft".
    """
    pages = {int(e["page_id"]): e for e in lookup_entries if e.get("page_id")}
    unscored = [
        {
            "label": f"{e['title']} ({e['description']})" if e.get("description") else e["title"],
            "description": str(e.get("description") or ""),
            "page_id": pid,
            "likelihood": 0.0,
        }
        for pid, e in pages.items()
    ]
    distinct: list[dict[str, Any]] = []
    for item in [*interpretations, *([] if several_subjects else unscored)]:
        label = str(item.get("label") or item.get("option_id") or "").strip()
        page_id = int(item.get("page_id") or 0)
        if not label or pages.get(page_id, {}).get("is_disambiguation"):
            continue
        if pages and page_id not in pages:
            page_id = 0
        likelihood = float(item.get("likelihood") or 0.0)
        same = next(
            (
                o
                for o in distinct
                if o["label"].lower() == label.lower() or (page_id and o["page_id"] == page_id)
            ),
            None,
        )
        if same is not None:
            same["likelihood"] += likelihood
            continue
        option_id = str(item.get("option_id") or "")
        if not option_id or any(o["option_id"] == option_id for o in distinct):
            option_id = f"option_{len(distinct) + 1}"
        distinct.append(
            {
                "option_id": option_id,
                "label": label,
                "description": str(item.get("description") or ""),
                "page_id": page_id,
                "likelihood": likelihood,
            }
        )
    distinct.sort(key=lambda o: o["likelihood"], reverse=True)
    strong = [o for o in distinct if o["likelihood"] >= AMBIGUITY_LIKELIHOOD_THRESHOLD]
    return (not context_resolves_it) and len(strong) >= 2, distinct[:MAX_AMBIGUITY_OPTIONS]


def _assume_meaning(options: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """State updates for an ambiguous question nobody is asked about (FR-8, D-46)."""
    top, second = options[0], options[1]
    lead = float(top["likelihood"]) - float(second["likelihood"])
    if float(second["likelihood"]) < AMBIGUITY_LIKELIHOOD_THRESHOLD or (
        float(top["likelihood"]) >= NON_INTERACTIVE_WINNER_THRESHOLD
        and lead >= NON_INTERACTIVE_LEAD_THRESHOLD
    ):
        return {
            "interpretation": top["label"],
            "assumptions": [f"Assumed you meant {str(top['label']).rstrip('.')}."],
            "other_interpretations": [o["label"] for o in options[1:]],
            "pinned_page_ids": _option_page_ids([top]),
        }
    top_two = [str(top["label"]), str(second["label"])]
    return {
        "interpretation": " / ".join(top_two),
        "assumptions": [
            "Your question is ambiguous and interactive clarification was disabled, "
            "so this answer briefly covers the top two likely meanings. "
            "Resubmit with a specific meaning for a deeper dive."
        ],
        "other_interpretations": top_two,
        "non_interactive_dual": True,
        "pinned_page_ids": _option_page_ids([top, second]),
    }


def _option_page_ids(options: Sequence[Mapping[str, Any]]) -> list[int]:
    return [int(o["page_id"]) for o in options if o.get("page_id")]


def _other_subjects(page_ids: Sequence[int], options: Sequence[Mapping[str, Any]]) -> list[int]:
    """Compared subjects that are not one of the ambiguous name's meanings."""
    meanings = _option_page_ids(options)
    return [pid for pid in page_ids if pid not in meanings]


def _retrieval_query(state: ResearchState) -> str:
    """The question itself, plus the chosen meaning: a bare title only finds generic passages."""
    return f"{state['question']} {state.get('interpretation') or ''}".strip()


def _addressable(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Readable candidates, each with an id a model can pick.

    Backup search hits have no page id until they are fetched (D-79 C-7), so they get a
    negative stand-in that ``_fetch_action`` maps back to the title.
    """
    return [
        {**c, "page_id": c["page_id"] if c.get("page_id") is not None else -(i + 1)}
        for i, c in enumerate(candidates)
        if not c.get("is_disambiguation")
    ]


def _fetch_action(ids: Sequence[int], addressable: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    titles = {c["page_id"]: str(c["title"]) for c in addressable}
    return {
        "page_ids": [i for i in ids if i >= 0],
        "titles": [titles[i] for i in ids if i < 0 and i in titles],
    }


def _fetch_sends(state: ResearchState) -> list[Send]:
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


def _attempt_key(state: ResearchState) -> str:
    """Suffix for write/validate keys, unique across writer retries and the revision round."""
    retries = int(state.get("writer_retries") or 0)
    revision = int(state.get("revision_round") or 0)
    return f"r{revision}:{retries}" if revision else str(retries)


def _support_by_text(draft: Mapping[str, Any], verdict: JudgeVerdict) -> dict[str, str]:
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


def _unread(
    candidates: Sequence[Mapping[str, Any]], outcomes: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Candidates the run has not tried to read yet, whether that worked or not."""
    tried = {o.get("page_id") for o in outcomes} | {o.get("title") for o in outcomes}
    return [c for c in _addressable(candidates) if not tried & {c["page_id"], c["title"]}]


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


def _merge_candidates_dedupe(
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


def _make_shared_nodes(deps: AgentDeps, *, mode: Literal["fast", "detailed"]) -> dict[str, Any]:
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
                cost_cap_usd=_cost_cap_decimal(deps),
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
                updates["pinned_page_ids"] = _option_page_ids(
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
                    cost_cap_usd=_cost_cap_decimal(deps),
                    trace_id=state["run_id"],
                )
                resolved = score_res.parsed.context_resolves_it
                is_ambiguous, options = _evaluate_ambiguity(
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
                    updates |= _assume_meaning(options)
                    updates["pinned_page_ids"] += _other_subjects(subjects, options)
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
        interp = _resolve_interpretation(reply_dict, options)
        updates = {
            "clarification_answer": reply_dict,
            "interpretation": interp,
            "pinned_page_ids": _option_page_ids([o for o in options if o["label"] == interp])
            + _other_subjects(state.get("pinned_page_ids") or [], options),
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
                cost_cap_usd=_cost_cap_decimal(deps),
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
                [_retrieval_query(state), *(state.get("other_interpretations") or [])]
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


def build_fast_graph(deps: AgentDeps, *, checkpointer: Any) -> Any:
    """Compile the fast-mode LangGraph pipeline (D-27, D-30, D-65)."""
    shared = _make_shared_nodes(deps, mode="fast")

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
        new_cands = _merge_candidates_dedupe(state.get("candidates") or [], cands)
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
        eligible = _unread(state.get("candidates") or [], state.get("article_outcomes") or [])
        by_id = {int(c["page_id"]): c for c in eligible}
        extra_round = int(state.get("revision_round") or 0)
        max_picks = 3 - max(
            int(state.get("fetches_used") or 0), int(state.get("fetch_failures") or 0)
        )
        # Compared subjects and chosen meanings are always read; the model fills the rest.
        picked = [pid for pid in state.get("pinned_page_ids") or [] if pid in by_id][:max_picks]
        if len(eligible) <= max_picks:
            return {"next_action": _fetch_action(list(by_id), eligible)}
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
                    cost_cap_usd=_cost_cap_decimal(deps),
                    trace_id=state["run_id"],
                )
                picked += [pid for pid in res.parsed.page_ids if pid in by_id]
            except CostReserveReachedError:
                return {"cost_cap_hit": True, "next_action": _fetch_action([], eligible)}
            except InvalidModelOutputError:
                logger.warning("pick_articles_failed_using_top_results", run_id=state["run_id"])
        if not picked and not extra_round:
            picked = list(by_id)
        picked = list(dict.fromkeys(picked))[:max_picks]
        return {"next_action": _fetch_action(picked, eligible)}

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
            (_retrieval_query(state), min(12, FAST_EVIDENCE_LIMIT - per_title * len(extra))),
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
                cost_cap_usd=_cost_cap_decimal(deps),
                trace_id=state["run_id"],
            )
            return {
                "judge_verdict": res.parsed.model_dump(),
                "claim_support": _support_by_text(raw_draft, res.parsed),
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
        return _fetch_sends(state) or (finish() if state.get("revision_round") else "retrieve")

    def route_after_collect(state: ResearchState) -> str:
        if not state.get("revision_round"):
            return "retrieve"
        read_now = state["article_outcomes"][-len(_fetch_sends(state)) :]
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
    builder.add_node("analyze", shared["analyze"], retry_policy=_LLM_RETRY_POLICY)
    builder.add_node("clarify", shared["clarify"])  # NO RetryPolicy (pitfalls 6.7)
    builder.add_node("search", search)  # NO RetryPolicy
    builder.add_node("pick_articles", pick_articles, retry_policy=_LLM_RETRY_POLICY)
    builder.add_node("fetch_article", shared["fetch_article"])  # NO RetryPolicy
    builder.add_node("collect", shared["collect"], defer=True)
    builder.add_node("retrieve", retrieve)
    builder.add_node("write", shared["write"], retry_policy=_LLM_RETRY_POLICY)
    builder.add_node("validate_citations", shared["validate_citations"])
    builder.add_node("light_judge", light_judge, retry_policy=_LLM_RETRY_POLICY)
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


def build_detailed_graph(deps: AgentDeps, *, checkpointer: Any) -> Any:
    """Compile the detailed-mode LangGraph pipeline (D-27, D-31, D-35, D-48)."""
    shared = _make_shared_nodes(deps, mode="detailed")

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
                cost_cap_usd=_cost_cap_decimal(deps),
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

        candidates = _addressable(state.get("candidates") or [])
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
                cost_cap_usd=_cost_cap_decimal(deps),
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
            for c in _unread(state.get("candidates") or [], outcomes)
            if c["page_id"] in act.page_ids
        ]
        next_action = {
            "action": chosen,
            # Minted here: a unit id repeated by the model would replay the earlier search.
            "unit_id": f"s{snap['searches_used'] + 1}",
            "query": act.query.strip(),
            **_fetch_action(wanted[:fetches_left], candidates),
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
        new_cands = _merge_candidates_dedupe(state.get("candidates") or [], cands)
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
        query = str(nxt.get("query") or _retrieval_query(state))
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
                cost_cap_usd=_cost_cap_decimal(deps),
                trace_id=state["run_id"],
            )
            verdict = res.parsed
            updates: dict[str, Any] = {
                "judge_verdict": verdict.model_dump(),
                "claim_support": _support_by_text(raw_draft, verdict),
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
                cost_cap_usd=_cost_cap_decimal(deps),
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
            return _fetch_sends(state) or "retrieve_node"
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
    builder.add_node("analyze", shared["analyze"], retry_policy=_LLM_RETRY_POLICY)
    builder.add_node("clarify", shared["clarify"])  # NO RetryPolicy
    builder.add_node("decompose", decompose, retry_policy=_LLM_RETRY_POLICY)
    builder.add_node("decide", decide, retry_policy=_LLM_RETRY_POLICY)
    builder.add_node("search_node", search_node)  # NO RetryPolicy
    builder.add_node("fetch_article", shared["fetch_article"])  # NO RetryPolicy
    builder.add_node("collect", shared["collect"], defer=True)
    builder.add_node("retrieve_node", retrieve_node)
    builder.add_node("collect_evidence", collect_evidence)
    builder.add_node("write", shared["write"], retry_policy=_LLM_RETRY_POLICY)
    builder.add_node("validate_citations", shared["validate_citations"])
    builder.add_node("judge", judge, retry_policy=_LLM_RETRY_POLICY)
    builder.add_node("rewrite", rewrite, retry_policy=_LLM_RETRY_POLICY)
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
