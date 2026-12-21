"""Deterministic citation validator & terminal status decision (100% branch cov)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from wikiwoowoo.agent.schemas import AnswerDraft, GapItem
from wikiwoowoo.retrieval.snapshots import EvidenceItem

MAX_KEY_CLAIMS = 5
RETRY_FAILURE_RATE_THRESHOLD = 0.30

_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")
_SENTENCE_END_RE = re.compile(r"(?<=[a-z0-9)\"'%][.!?])\s+(?=[A-Z0-9])")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'\-]*")
_COMMON_CAPS = frozenset(
    {
        "The",
        "This",
        "That",
        "These",
        "Those",
        "It",
        "Its",
        "In",
        "On",
        "At",
        "By",
        "For",
        "From",
        "With",
        "Without",
        "During",
        "After",
        "Before",
        "Under",
        "Over",
        "Between",
        "Although",
        "However",
        "Additionally",
        "According",
        "Because",
        "While",
        "When",
        "Where",
        "Since",
        "As",
        "An",
        "A",
        "And",
        "But",
        "Or",
        "Both",
        "Several",
        "Many",
        "Some",
        "Most",
        "Other",
        "Another",
        "One",
        "Two",
        "Three",
        "First",
        "Second",
        "Third",
        "Also",
        "Are",
        "Below",
        "Can",
        "Did",
        "Do",
        "Does",
        "Finally",
        "He",
        "Here",
        "How",
        "If",
        "Is",
        "Overall",
        "Overview",
        "She",
        "Summary",
        "Then",
        "There",
        "They",
        "Together",
        "Unlike",
        "Was",
        "We",
        "Were",
        "What",
        "Which",
        "Who",
        "Why",
        "You",
    }
)


@dataclass(frozen=True, slots=True)
class CitationSnapshot:
    """Immutable citation record persisted to ``citations`` (D-52)."""

    citation_no: int
    page_id: int
    rev_id: int
    title: str
    url: str
    permalink: str
    section_path: tuple[str, ...]
    passage_text: str
    evidence_label: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "citation_no": self.citation_no,
            "page_id": self.page_id,
            "rev_id": self.rev_id,
            "title": self.title,
            "url": self.url,
            "permalink": self.permalink,
            "section_path": list(self.section_path),
            "passage_text": self.passage_text,
            "evidence_label": self.evidence_label,
        }


@dataclass(slots=True)
class ValidationResult:
    """Output of ``validate_citations``."""

    action: Literal["proceed", "retry_writer"]
    validated_draft: AnswerDraft
    citations: list[CitationSnapshot] = field(default_factory=list)
    violations: list[dict[str, Any]] = field(default_factory=list)
    drift_warnings: list[dict[str, Any]] = field(default_factory=list)
    material_total: int = 0
    material_failed: int = 0
    dropped_claims: int = 0
    failure_rate: float = 0.0
    label_to_no: dict[str, int] = field(default_factory=dict)

    def to_report(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "material_total": self.material_total,
            "material_failed": self.material_failed,
            "dropped_claims": self.dropped_claims,
            "failure_rate": round(self.failure_rate, 4),
            "violations": self.violations,
            "drift_warnings": self.drift_warnings,
            "citation_count": len(self.citations),
        }


def _normalize_for_tokens(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def _extract_tokens(text: str) -> set[str]:
    norm = _normalize_for_tokens(text)
    out = {m.group(0).replace(",", "") for m in _NUMBER_RE.finditer(norm)}
    out.update(m.group(0).removesuffix("'s") for m in _WORD_RE.finditer(norm))
    return out


def extract_numbers_years_and_proper_nouns(text: str) -> set[str]:
    """Numbers and likely names: the parts of a sentence that can be checked word by word."""
    found: set[str] = {m.group(0).replace(",", "") for m in _NUMBER_RE.finditer(text)}
    for word in _WORD_RE.findall(text):
        if word[0].isupper() and len(word) > 1 and word not in _COMMON_CAPS:
            found.add(word.lower().removesuffix("'s"))
    return found


def _unsupported_summary_sentences(summary: str, known: set[str]) -> list[dict[str, Any]]:
    problems = []
    for sentence in _SENTENCE_END_RE.split(summary):
        first, _, rest = sentence.partition(" ")
        # A lone capital at the start says nothing: "Visitors can ..." is not a name.
        starts_with_fact = rest[:1].isupper() or first[:1].isdigit()
        facts = extract_numbers_years_and_proper_nouns(sentence if starts_with_fact else rest)
        if facts - known:
            problems.append(
                {
                    "rule": "unsupported_summary",
                    "claim": sentence,
                    "missing": sorted(facts - known),
                }
            )
    return problems


def build_permalink(rev_id: int) -> str:
    """Build canonical Wikipedia revision permalink strictly from metadata (SEC-3)."""
    return f"https://en.wikipedia.org/w/index.php?oldid={int(rev_id)}"


def validate_citations(
    draft: AnswerDraft,
    evidence_by_label: Mapping[str, EvidenceItem],
    retry_count: int = 0,
    *,
    has_retry_budget: bool = True,
    enforce_rejection: bool = True,
    question: str = "",
) -> ValidationResult:
    """Validate claim-level evidence labels and build sequential citation snapshots (FR-4).

    When ``enforce_rejection=False`` (fast-mode eval arm), unknown labels are still
    dropped and valid labels are still resolved to ``citations`` snapshots, but uncited
    material claims are not rejected and writer retry is not triggered (D-52, D-65).
    """
    working = draft.model_copy(deep=True)
    violations: list[dict[str, Any]] = []
    drift_warnings: list[dict[str, Any]] = []
    material_total = 0
    material_failed = 0
    dropped_claims = 0
    used_labels_ordered: list[str] = []
    used_labels_seen: set[str] = set()

    for section in working.sections:
        surviving = []
        for claim in section.claims:
            valid_labels: list[str] = []
            unknown: list[str] = []
            seen_in_claim: set[str] = set()
            for lbl in claim.evidence_labels:
                if lbl in evidence_by_label:
                    if lbl not in seen_in_claim:
                        seen_in_claim.add(lbl)
                        valid_labels.append(lbl)
                else:
                    unknown.append(lbl)

            if unknown:
                violations.append(
                    {"rule": "unknown_label", "claim": claim.text, "unknown": unknown}
                )

            # The model's own "material" flag must not excuse an uncited fact.
            if claim.material or (
                not valid_labels and extract_numbers_years_and_proper_nouns(claim.text)
            ):
                material_total += 1
                if not valid_labels:
                    material_failed += 1
                    violations.append({"rule": "uncited_material_claim", "claim": claim.text})
                    if enforce_rejection:
                        dropped_claims += 1
                        working.gaps.append(
                            GapItem(
                                sub_question_id=claim.sub_question_id,
                                kind="unverified_claim",
                                detail=(
                                    f"Could not verify from retrieved sources: {claim.text[:160]}"
                                ),
                            )
                        )
                        continue
                else:
                    cited_text = " ".join(evidence_by_label[lbl].text for lbl in valid_labels)
                    missing = extract_numbers_years_and_proper_nouns(claim.text) - _extract_tokens(
                        cited_text
                    )
                    if missing:
                        drift_warnings.append({"claim": claim.text, "missing": sorted(missing)})

            claim.evidence_labels = valid_labels
            for lbl in valid_labels:
                if lbl not in used_labels_seen:
                    used_labels_seen.add(lbl)
                    used_labels_ordered.append(lbl)
            surviving.append(claim)
        section.claims = surviving

    failure_rate = (material_failed / material_total) if material_total > 0 else 0.0

    bad_summary: list[dict[str, Any]] = []
    if enforce_rejection:
        cited = [c for section in working.sections for c in section.claims if c.evidence_labels]
        known = {"wikipedia", "english"} | _extract_tokens(
            " ".join(
                [
                    question,
                    *(claim.text for claim in cited),
                    *(g.detail for g in working.gaps if g.kind != "unverified_claim"),
                    *(
                        f"{evidence_by_label[label].title} {evidence_by_label[label].text}"
                        for label in used_labels_ordered
                    ),
                ]
            )
        )
        bad_summary = _unsupported_summary_sentences(working.summary, known)
        violations.extend(bad_summary)

    if (
        enforce_rejection
        and (failure_rate > RETRY_FAILURE_RATE_THRESHOLD or bad_summary)
        and retry_count == 0
        and has_retry_budget
    ):
        return ValidationResult(
            action="retry_writer",
            validated_draft=working,
            violations=violations,
            drift_warnings=drift_warnings,
            material_total=material_total,
            material_failed=material_failed,
            dropped_claims=dropped_claims,
            failure_rate=failure_rate,
        )

    if bad_summary:
        dropped = {problem["claim"] for problem in bad_summary}
        kept = [s for s in _SENTENCE_END_RE.split(working.summary) if s not in dropped]
        working.summary = " ".join(kept) or (
            cited[0].text if cited else "The sources did not give a verified answer."
        )

    # Rule 5: enforce is_key cap (<=5) and assign sequential citation_no 1..N.
    key_count = 0
    for section in working.sections:
        for claim in section.claims:
            if claim.is_key:
                if key_count < MAX_KEY_CLAIMS:
                    key_count += 1
                else:
                    claim.is_key = False

    label_to_no = {lbl: idx + 1 for idx, lbl in enumerate(used_labels_ordered)}
    citations = [
        CitationSnapshot(
            citation_no=label_to_no[lbl],
            page_id=ev.page_id,
            rev_id=ev.rev_id,
            title=ev.title,
            url=ev.url,
            permalink=build_permalink(ev.rev_id),
            section_path=ev.section_path,
            passage_text=ev.text,
            evidence_label=lbl,
        )
        for lbl in used_labels_ordered
        for ev in (evidence_by_label[lbl],)
    ]

    return ValidationResult(
        action="proceed",
        validated_draft=working,
        citations=citations,
        violations=violations,
        drift_warnings=drift_warnings,
        material_total=material_total,
        material_failed=material_failed,
        dropped_claims=dropped_claims,
        failure_rate=failure_rate,
        label_to_no=label_to_no,
    )


def append_systemic_gaps(
    gaps: Sequence[GapItem],
    *,
    article_outcomes: Sequence[Mapping[str, Any]],
    cited_page_ids: set[int],
    cost_cap_hit: bool,
    budget_exhausted: bool,
    has_evidence: bool,
    out_of_scope: bool,
) -> list[GapItem]:
    """Make the system gaps match what really happened in the run (agent-and-tools.md §9).

    Adds the ones the writer left out, and corrects the ones it made up: an invented
    truncation is dropped, any other unconfirmed cause becomes a plain ``no_evidence`` gap.
    """
    confirmed = {
        "cost_cap": cost_cap_hit,
        "budget_exhausted": budget_exhausted,
        "fetch_failed": any(o.get("status") == "failed" for o in article_outcomes),
        "out_of_scope": out_of_scope,
    }
    truncated = any(o.get("truncated") for o in article_outcomes)
    out = [
        g if confirmed.get(g.kind, True) else g.model_copy(update={"kind": "no_evidence"})
        for g in gaps
        if g.kind != "article_truncated" or truncated
    ]
    existing_kinds = {g.kind for g in out}
    existing_details = {g.detail.lower() for g in out}

    for outcome in article_outcomes:
        if outcome.get("status") == "failed":
            title = str(outcome.get("title") or f"page {outcome.get('page_id')}")
            reason = str(outcome.get("reason") or "fetch_failed")
            if not any(title.lower() in d for d in existing_details if "fetch" in d):
                out.append(
                    GapItem(
                        sub_question_id="",
                        kind="fetch_failed",
                        detail=f"Could not fetch '{title}' ({reason}).",
                    )
                )
        elif outcome.get("truncated") and int(outcome.get("page_id") or 0) in cited_page_ids:
            title = str(outcome.get("title") or f"page {outcome.get('page_id')}")
            if not any(title.lower() in d and "truncat" in d for d in existing_details):
                out.append(
                    GapItem(
                        sub_question_id="",
                        kind="article_truncated",
                        detail=f"Article '{title}' was truncated during extraction.",
                    )
                )

    if cost_cap_hit and "cost_cap" not in existing_kinds:
        out.append(
            GapItem(
                sub_question_id="",
                kind="cost_cap",
                detail="Run cost limit was reached before completing additional research.",
            )
        )

    if not has_evidence and not out_of_scope and "no_evidence" not in existing_kinds:
        out.append(
            GapItem(
                sub_question_id="",
                kind="no_evidence",
                detail="No usable Wikipedia passages were retrieved for this question.",
            )
        )

    return out


TerminalStatus = Literal["completed", "completed_with_gaps"]
TerminalEndReason = Literal[
    "answered", "gaps_reported", "budget_exhausted", "cost_cap", "no_evidence"
]


def decide_terminal_status(
    gaps: Sequence[GapItem],
    *,
    dropped_claims: int,
    cost_cap_hit: bool,
    out_of_scope: bool,
    has_citations: bool,
    budget_exhausted: bool = False,
) -> tuple[TerminalStatus, TerminalEndReason]:
    """Choose terminal status and end_reason following spec §9 priority rules."""
    if not gaps and dropped_claims == 0 and not cost_cap_hit and not out_of_scope:
        return "completed", "answered"

    if cost_cap_hit or any(g.kind == "cost_cap" for g in gaps):
        return "completed_with_gaps", "cost_cap"
    if not has_citations and not out_of_scope:
        return "completed_with_gaps", "no_evidence"
    if budget_exhausted or any(g.kind == "budget_exhausted" for g in gaps):
        return "completed_with_gaps", "budget_exhausted"
    return "completed_with_gaps", "gaps_reported"
