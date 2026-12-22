"""The graph state. Only plain JSON values, because it is saved in checkpoints."""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from langgraph.managed import RemainingSteps

# A saved run of another version starts over, so raise this when a graph or its state changes.
FLOW_VERSION = 4


class ResearchState(TypedDict):
    """Article text never goes in here: passages are in ``run_evidence``, the state holds labels."""

    # Set once at the start
    run_id: str  # also the LangGraph thread id
    user_id: str
    chat_id: str
    mode: Literal["fast", "detailed"]
    flow_version: int
    question: str  # as typed, until analyze rewrites a follow-up to make sense on its own
    history: NotRequired[list[dict[str, str]]]  # only for analyze: never evidence for an answer
    interactive: bool
    preset_id: str
    models: dict[str, Any]

    # Analysis and clarification
    out_of_scope: NotRequired[bool]
    out_of_scope_reason: NotRequired[str | None]
    subject_term: NotRequired[str]
    ambiguity_options: NotRequired[list[dict[str, Any]]]
    interpretation: NotRequired[str | None]
    assumptions: NotRequired[list[str]]
    other_interpretations: NotRequired[list[str]]
    non_interactive_dual: NotRequired[bool]
    clarification_answer: NotRequired[dict[str, Any] | None]

    # Planning and research loop
    first_query: NotRequired[str]
    pinned_page_ids: NotRequired[list[int]]  # subjects, meanings or named articles: read first
    named_titles: NotRequired[list[str]]  # articles the plan of fast mode wants to read
    found_page_ids: NotRequired[list[int]]  # what the search of fast mode found, best first
    sub_questions: NotRequired[list[dict[str, Any]]]
    next_action: NotRequired[dict[str, Any] | None]
    research_turns: NotRequired[int]
    retrieve_calls: NotRequired[int]
    evidence_labels: list[str]  # the passages that the next model call reads

    # Copies for the prompts; the real budget is in the budget_ledger table
    searches_used: NotRequired[int]
    fetches_used: NotRequired[int]
    fetch_failures: NotRequired[int]
    lookups_used: NotRequired[int]
    cost_cap_hit: NotRequired[bool]
    budget_exhausted_flag: NotRequired[bool]

    # Reducers merge what the parallel fetch branches return
    candidates: Annotated[list[dict[str, Any]], operator.add]
    article_outcomes: Annotated[list[dict[str, Any]], operator.add]
    searched_queries: NotRequired[list[str]]
    search_log: NotRequired[Annotated[list[str], operator.add]]

    # Writing, validation and judge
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
