"""Flat, all-required strict Pydantic schemas for agent LLM stages (D-45, M5)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from wikiwoowoo.llm.schemas import StrictLLMOutput

GapKind = Literal[
    "budget_exhausted",
    "cost_cap",
    "fetch_failed",
    "no_evidence",
    "unverified_claim",
    "article_truncated",
    "out_of_scope",
]

CoverageStatus = Literal["covered", "partial", "missing"]


class ClarificationReply(BaseModel):
    """Response schema validated by LangGraph ``interrupt()`` at the clarify node."""

    model_config = ConfigDict(extra="forbid")
    option_id: str | None
    free_text: str | None


class AnalyzeInitialOutput(StrictLLMOutput):
    """Structured output of initial ``analyze`` pass (before any search)."""

    question_type: Literal[
        "simple",
        "composite",
        "comparison",
        "ambiguous_candidate",
        "out_of_scope",
    ]
    ambiguity_suspected: bool
    subject_term: str
    candidate_titles: list[str]
    first_query: str
    out_of_scope: bool
    out_of_scope_reason: str


class InterpretationCandidate(StrictLLMOutput):
    """One candidate meaning scored during ambiguity disambiguation."""

    option_id: str
    label: str
    description: str
    page_id: int
    likelihood: float


class AmbiguityScoreOutput(StrictLLMOutput):
    """Second compact ``analyze`` pass scoring candidate interpretations."""

    context_resolves_it: bool
    interpretations: list[InterpretationCandidate]


class PickArticlesOutput(StrictLLMOutput):
    """Fast-mode article selector choosing up to 3 candidate page IDs."""

    page_ids: list[int]
    reason: str


class SubQuestionDraft(StrictLLMOutput):
    """One decomposed sub-question (max 3 per run, D-48)."""

    sq_id: str
    text: str
    queries: list[str]


class DecomposeOutput(StrictLLMOutput):
    """Detailed-mode decomposition output (1..3 non-overlapping sub-questions)."""

    sub_questions: list[SubQuestionDraft]


class CoverageItem(StrictLLMOutput):
    """Coverage status for a single sub-question."""

    sq_id: str
    status: CoverageStatus


class DecideActionOutput(StrictLLMOutput):
    """Structured controller action emitted by detailed-mode ``decide``."""

    action: Literal["search", "fetch", "retrieve", "finish"]
    unit_id: str
    query: str
    page_ids: list[int]
    k: int
    coverage: list[CoverageItem]
    note: str
    reason: str


class ClaimDraft(StrictLLMOutput):
    """Single factual sentence or framing line in ``AnswerDraft``."""

    sub_question_id: str
    text: str
    material: bool
    is_key: bool
    evidence_labels: list[str]


class SectionDraft(StrictLLMOutput):
    """Heading + ordered claims in ``AnswerDraft``."""

    heading: str
    claims: list[ClaimDraft]


class GapItem(StrictLLMOutput):
    """Explicit gap or limitation reported to the user."""

    sub_question_id: str
    kind: GapKind
    detail: str


class AnswerDraft(StrictLLMOutput):
    """Claim-level structured answer produced by ``write`` and ``rewrite`` (FR-4, D-52)."""

    interpretation: str
    assumptions: list[str]
    other_interpretations: list[str]
    sections: list[SectionDraft]
    gaps: list[GapItem]
    summary: str
    topics: list[str]


class ClaimJudgment(StrictLLMOutput):
    """Groundedness verdict for one numbered claim."""

    claim_no: int
    verdict: Literal["supported", "partial", "unsupported"]
    note: str


class JudgeVerdict(StrictLLMOutput):
    """Independent groundedness & coverage audit produced by ``judge`` / ``light_judge``."""

    verdict: Literal["pass", "revise"]
    claim_judgments: list[ClaimJudgment]
    sub_question_coverage: list[CoverageItem]
    missing_aspects: list[str]
    suggested_queries: list[str]
    summary: str
