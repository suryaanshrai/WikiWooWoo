"""Primitive-only ResearchState schema for strict msgpack checkpoints (D-45, M5)."""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from langgraph.managed import RemainingSteps

FLOW_VERSION = 1


def merge_unique_str(left: list[str], right: list[str]) -> list[str]:
    """Reducer preserving order while deduplicating evidence labels across branches."""
    seen = set(left)
    out = list(left)
    for item in right:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


class ResearchState(TypedDict):
    """JSON/msgpack-primitive graph state stored in Postgres checkpoints.

    Full article HTML and passage prose never enter graph state; passages live in
    ``run_evidence`` and state carries only ``evidence_labels`` (``['E1', ...]``).
    """

    # Immutable run identity (set once at intake)
    run_id: str  # == LangGraph thread_id
    user_id: str
    chat_id: str
    mode: Literal["fast", "detailed"]
    flow_version: int
    question: str
    interactive: bool
    preset_id: str
    models: dict[str, Any]

    # Analysis & clarification
    out_of_scope: NotRequired[bool]
    out_of_scope_reason: NotRequired[str | None]
    subject_term: NotRequired[str]
    ambiguity_options: NotRequired[list[dict[str, Any]]]
    interpretation: NotRequired[str | None]
    assumptions: NotRequired[list[str]]
    other_interpretations: NotRequired[list[str]]
    non_interactive_dual: NotRequired[bool]
    clarification_answer: NotRequired[dict[str, Any] | None]

    # Planning & research loop
    first_query: NotRequired[str]
    pinned_page_ids: NotRequired[list[int]]  # compared subjects or chosen meanings: always read
    sub_questions: NotRequired[list[dict[str, Any]]]
    next_action: NotRequired[dict[str, Any] | None]
    research_turns: NotRequired[int]
    retrieve_calls: NotRequired[int]

    # Ledger mirrors (advisory for prompts; Postgres budget_ledger is authoritative)
    searches_used: NotRequired[int]
    fetches_used: NotRequired[int]
    fetch_failures: NotRequired[int]
    lookups_used: NotRequired[int]
    cost_cap_hit: NotRequired[bool]
    budget_exhausted_flag: NotRequired[bool]

    # Candidate & article tracking (reducers support parallel Send branches)
    candidates: Annotated[list[dict[str, Any]], operator.add]
    article_outcomes: Annotated[list[dict[str, Any]], operator.add]
    evidence_labels: Annotated[list[str], merge_unique_str]
    search_log: NotRequired[Annotated[list[str], operator.add]]

    # Writing, validation & judge
    draft: NotRequired[dict[str, Any] | None]
    validation_report: NotRequired[dict[str, Any] | None]
    citations: NotRequired[list[dict[str, Any]]]
    writer_retries: NotRequired[int]
    dropped_claims_count: NotRequired[int]
    judge_verdict: NotRequired[dict[str, Any] | None]
    claim_support: NotRequired[dict[str, str]]  # claim text -> judge verdict
    revision_round: NotRequired[int]
    revision_triggered: NotRequired[bool]
    judge_notes: NotRequired[list[str]]
    terminal_status: NotRequired[str | None]
    terminal_end_reason: NotRequired[str | None]
    remaining_steps: RemainingSteps
