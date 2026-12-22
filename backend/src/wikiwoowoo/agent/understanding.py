"""Graph steps that work out what the question asks, before any research."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from langgraph.types import interrupt
from pydantic import BaseModel

from wikiwoowoo.agent.ambiguity import (
    assume_meaning,
    evaluate_ambiguity,
    option_page_ids,
    other_subjects,
    resolve_interpretation,
)
from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.model_calls import call_model
from wikiwoowoo.agent.plan import MAX_LOOKUP_CHARS, announce_parts, make_parts
from wikiwoowoo.agent.progress import emit_run_event, read_budget, set_run_phase
from wikiwoowoo.agent.prompts import build_analyze_messages, build_score_ambiguity_messages
from wikiwoowoo.agent.schemas import (
    AmbiguityScoreOutput,
    AnalyzeInitialOutput,
    ClarificationReply,
)
from wikiwoowoo.agent.search_tools import (
    lookup_candidates,
    lookup_titles,
    validate_lookup_titles,
)
from wikiwoowoo.agent.state import ResearchState
from wikiwoowoo.core.text import one_line
from wikiwoowoo.db.repos.run_submission import RunMode
from wikiwoowoo.llm.errors import CostReserveReachedError

# The third article comes from the search, in case the model remembers a title wrongly.
FAST_MAX_NAMED_TITLES = 2


async def _first_analysis(
    state: ResearchState,
    *,
    deps: AgentDeps,
    mode: RunMode,
    split: bool,
    history: Sequence[Mapping[str, str]],
) -> AnalyzeInitialOutput | None:
    """What the model makes of the question, or None once the cost cap is reached."""
    try:
        res = await call_model(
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
            uuid.UUID(state["run_id"]),
            event_key="cost:cap:analyze",
            event_type="cost.cap_reached",
            visibility="headline",
            phase="analyzing",
            headline="Cost limit reached; preparing best answer",
            payload={"stage": "analyze"},
        )
        return None
    return res.parsed


async def _announce_rewrite(deps: AgentDeps, run_id: uuid.UUID, question: str) -> None:
    await emit_run_event(
        deps,
        run_id,
        event_key="analyze:rewritten",
        event_type="question.rewritten",
        visibility="headline",
        phase="analyzing",
        headline=f"Understood as: {question}",
        payload={"question": question},
    )


async def _announce_done(deps: AgentDeps, run_id: uuid.UUID, payload: dict[str, Any]) -> None:
    await emit_run_event(
        deps,
        run_id,
        event_key="analyze:done",
        event_type="analysis.completed",
        visibility="detail",
        phase="analyzing",
        headline=None,
        payload=payload,
    )


async def choose_meaning(
    state: ResearchState,
    *,
    deps: AgentDeps,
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
    updates: dict[str, Any] = {"ambiguity_options": options} if is_ambiguous else {}
    # Without any score there is no likeliest meaning to assume.
    scored = len(options) >= 2 and options[0]["likelihood"] > 0
    if scored and not resolved and not (is_ambiguous and state["interactive"]):
        updates |= assume_meaning(options)
        updates["pinned_page_ids"] += other_subjects(subjects or [], options)
    return updates


async def _look_up_subjects(
    state: ResearchState,
    *,
    deps: AgentDeps,
    subject_term: str,
    named_titles: list[str],
    suspected: bool,
    several_subjects: bool,
) -> dict[str, Any]:
    """Free title lookup before any search, and the choice of a meaning if one is in doubt."""
    # The bare term is itself a meaning ("Apple" is the fruit), so look it up if in doubt.
    titles = [subject_term, *named_titles] if suspected else named_titles
    lookup_status, found = await lookup_titles(
        deps, run_id=uuid.UUID(state["run_id"]), titles=titles
    )
    entries = [e for e in found if not e.get("missing")]
    updates: dict[str, Any] = {"candidates": await lookup_candidates(deps, entries)}
    if several_subjects:
        # Not the bare term, unless the model named it: it may be a meaning nobody asked about.
        named = {t.lower() for t in validate_lookup_titles(named_titles)}
        updates["pinned_page_ids"] = option_page_ids(
            [
                e
                for e in entries
                if e["requested_title"].lower() in named and not e.get("is_disambiguation")
            ]
        )
    if lookup_status != "succeeded":
        entries = [{"title": t} for t in titles]

    if suspected and entries:
        try:
            updates |= await choose_meaning(
                state,
                deps=deps,
                subject_term=subject_term,
                entries=entries,
                subjects=updates.get("pinned_page_ids"),
            )
        except CostReserveReachedError:
            updates["cost_cap_hit"] = True
    return updates


async def analyze(state: ResearchState, *, deps: AgentDeps, mode: RunMode) -> dict[str, Any]:
    run_id = uuid.UUID(state["run_id"])
    await set_run_phase(deps, run_id, "analyzing")
    is_long = len(state["question"]) > MAX_LOOKUP_CHARS
    # Detailed mode has its own step for this.
    split = mode == "fast" and is_long
    # A long pasted question explains itself, and a rewrite could lose parts of it.
    history = [] if is_long else state.get("history") or []
    parsed = await _first_analysis(state, deps=deps, mode=mode, split=split, history=history)
    if parsed is None:
        return {"cost_cap_hit": True, "first_query": state["question"][:100]}

    rewritten = one_line(parsed.standalone_question) if history else ""
    if rewritten and rewritten != state["question"]:
        state = {**state, "question": rewritten}
        await _announce_rewrite(deps, run_id, rewritten)
    updates: dict[str, Any] = {
        "question": state["question"],
        "out_of_scope": parsed.out_of_scope,
        "out_of_scope_reason": parsed.out_of_scope_reason or None,
        "subject_term": parsed.subject_term or state["question"][:60],
        "first_query": parsed.first_query.strip() or state["question"][:100],
    }

    if parsed.out_of_scope:
        await _announce_done(
            deps, run_id, {"question_type": parsed.question_type, "out_of_scope": True}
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
    named_titles = parsed.candidate_titles[:5]

    if mode == "fast" and parsed.question_type == "simple" and not suspected:
        # Looked up together with the search, which saves a round trip.
        updates["named_titles"] = named_titles[:FAST_MAX_NAMED_TITLES]

    if suspected or (named_titles and several_subjects):
        updates |= await _look_up_subjects(
            state,
            deps=deps,
            subject_term=str(updates["subject_term"]),
            named_titles=named_titles,
            suspected=suspected,
            several_subjects=several_subjects,
        )

    updates["lookups_used"] = (await read_budget(deps, run_id)).lookups_used
    await _announce_done(
        deps,
        run_id,
        {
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
