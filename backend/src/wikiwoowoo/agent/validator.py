"""Checks every citation of a draft in code and decides how a run ends."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from wikiwoowoo.agent.schemas import AnswerDraft, ClaimDraft, GapItem
from wikiwoowoo.retrieval.snapshots import EvidenceItem

MAX_KEY_CLAIMS = 5
RETRY_FAILURE_RATE_THRESHOLD = 0.30

_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")
_SENTENCE_END_RE = re.compile(r"(?<=[a-z0-9)\"'%][.!?])\s+(?=[A-Z0-9])")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'\-]*")
_NUMBER_WORDS = (
    "zero one two three four five six seven eight nine ten eleven twelve".split()  # noqa: SIM905
)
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
    citation_no: int
    page_id: int
    rev_id: int
    title: str
    url: str
    permalink: str
    section_path: Sequence[str]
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


def _missing_from(known: set[str], facts: set[str]) -> set[str]:
    """The facts that ``known`` lacks; "Viking-age" is there if "Viking" and "age" are."""
    return {f for f in facts if f not in known and not ("-" in f and set(f.split("-")) <= known)}


def _numbers_in(text: str) -> set[str]:
    """Every number of a source, also as in "330m", ".035%", "1939-45" and "three"."""
    text = _normalize_for_tokens(text)
    found = {n.replace(",", "") for n in re.findall(r"\d+(?:[.,]\d+)*", text)}
    found |= {f"0{n}" for n in re.findall(r"(?<!\d)\.\d+", text)}
    found |= {century + end for century, end in re.findall(r"\b(\d\d)\d\d[-\u2013](\d\d)\b", text)}
    words = set(_WORD_RE.findall(text))
    return found | {str(n) for n, word in enumerate(_NUMBER_WORDS) if word in words}


def _numbers_to_check(claim: str, cited: Sequence[EvidenceItem], question: str) -> list[str]:
    """Numbers of a claim that are neither in its cited passages nor in the question."""
    sources = [f"{e.title} {' '.join(e.section_path)} {e.text}" for e in cited]
    # A name such as 802.11b is not a number.
    found = re.findall(r"(?<![\w.])\d+(?:[.,]\d+)*(?!\w|[.,]\d)", claim)
    numbers = {n.replace(",", "") for n in found}
    return sorted(numbers - _numbers_in(" ".join([question, *sources])))


def _unsupported_summary_sentences(summary: str, known: set[str]) -> list[dict[str, Any]]:
    problems = []
    for sentence in _SENTENCE_END_RE.split(summary):
        first, _, rest = sentence.partition(" ")
        # A lone capital at the start says nothing: "Visitors can ..." is not a name.
        starts_with_fact = rest[:1].isupper() or first[:1].isdigit()
        facts = extract_numbers_years_and_proper_nouns(sentence if starts_with_fact else rest)
        if missing := _missing_from(known, facts):
            problems.append(
                {
                    "rule": "unsupported_summary",
                    "claim": sentence,
                    "missing": sorted(missing),
                }
            )
    return problems


def build_permalink(rev_id: int) -> str:
    """Link to the exact revision that was read; built from ids, never from model output."""
    return f"https://en.wikipedia.org/w/index.php?oldid={int(rev_id)}"


def validate_citations(
    draft: AnswerDraft,
    evidence_by_label: Mapping[str, EvidenceItem],
    retry_count: int = 0,
    *,
    has_retry_budget: bool = True,
    enforce_rejection: bool = True,
    question: str = "",
    judged: bool = True,
) -> ValidationResult:
    """Turn evidence labels into citations and reject facts that cite nothing.

    With ``enforce_rejection=False`` uncited facts are kept, but unknown labels are still dropped:
    the last step only numbers the citations of a draft that was already checked. With
    ``judged=False`` no model reviews the draft after this: a number that the cited passages lack
    is reported as a gap, and an unsupported summary sentence is removed without asking the writer
    again.
    """
    checked = draft.model_copy(deep=True)
    checked.gaps = [gap for gap in checked.gaps if gap.detail.strip()]
    violations: list[dict[str, Any]] = []
    drift_warnings: list[dict[str, Any]] = []
    material_total = 0
    material_failed = 0
    dropped_claims = 0

    for section in checked.sections:
        kept_claims = []
        for claim in section.claims:
            if not claim.text.strip():
                continue
            unknown = [label for label in claim.evidence_labels if label not in evidence_by_label]
            if unknown:
                violations.append(
                    {"rule": "unknown_label", "claim": claim.text, "unknown": unknown}
                )
            claim.evidence_labels = [
                label
                for label in dict.fromkeys(claim.evidence_labels)
                if label in evidence_by_label
            ]
            facts = extract_numbers_years_and_proper_nouns(claim.text)
            cited = [evidence_by_label[label] for label in claim.evidence_labels]
            if cited:
                # Often only the format differs, so the claim stays and the reader is told.
                if not judged and (numbers := _numbers_to_check(claim.text, cited, question)):
                    checked.gaps.append(_check_number_gap(claim, numbers))
                if claim.material:
                    material_total += 1
                    cited_text = " ".join(evidence.text for evidence in cited)
                    missing = _missing_from(_extract_tokens(cited_text), facts)
                    if missing:
                        drift_warnings.append({"claim": claim.text, "missing": sorted(missing)})
            # The model's own "material" flag must not excuse an uncited fact.
            elif claim.material or facts:
                material_total += 1
                material_failed += 1
                violations.append({"rule": "uncited_material_claim", "claim": claim.text})
                if enforce_rejection:
                    dropped_claims += 1
                    checked.gaps.append(_unverified_claim_gap(claim))
                    continue
            kept_claims.append(claim)
        section.claims = kept_claims

    failure_rate = material_failed / material_total if material_total else 0.0
    cited_claims = [c for section in checked.sections for c in section.claims if c.evidence_labels]
    used_labels = list(dict.fromkeys(label for c in cited_claims for label in c.evidence_labels))

    bad_summary: list[dict[str, Any]] = []
    if enforce_rejection:
        used_evidence = [evidence_by_label[label] for label in used_labels]
        backed_text = [
            question,
            *(claim.text for claim in cited_claims),
            *(gap.detail for gap in checked.gaps if gap.kind != "unverified_claim"),
            *(f"{evidence.title} {evidence.text}" for evidence in used_evidence),
        ]
        known = {"wikipedia", "english"} | _extract_tokens(" ".join(backed_text))
        bad_summary = _unsupported_summary_sentences(checked.summary, known)
        violations.extend(bad_summary)

    result = ValidationResult(
        action="proceed",
        validated_draft=checked,
        violations=violations,
        drift_warnings=drift_warnings,
        material_total=material_total,
        material_failed=material_failed,
        dropped_claims=dropped_claims,
        failure_rate=failure_rate,
    )
    too_many_failed = enforce_rejection and failure_rate > RETRY_FAILURE_RATE_THRESHOLD
    needs_rewrite = too_many_failed or (bool(bad_summary) and judged)
    if needs_rewrite and retry_count == 0 and has_retry_budget:
        result.action = "retry_writer"
        return result

    if bad_summary:
        dropped = {problem["claim"] for problem in bad_summary}
        kept = [s for s in _SENTENCE_END_RE.split(checked.summary) if s not in dropped]
        checked.summary = " ".join(kept)
    if not checked.summary.strip():
        checked.summary = (
            cited_claims[0].text if cited_claims else "The sources did not give a verified answer."
        )
    _limit_key_claims(checked)
    # Citations are numbered in reading order.
    result.label_to_no = {label: number for number, label in enumerate(used_labels, 1)}
    result.citations = [
        _cite(evidence_by_label[label], number) for label, number in result.label_to_no.items()
    ]
    return result


def _unverified_claim_gap(claim: ClaimDraft) -> GapItem:
    return GapItem(
        sub_question_id=claim.sub_question_id,
        kind="unverified_claim",
        detail=f"Could not verify from retrieved sources: {claim.text[:160]}",
    )


def _check_number_gap(claim: ClaimDraft, numbers: list[str]) -> GapItem:
    return GapItem(
        sub_question_id=claim.sub_question_id,
        kind="unverified_claim",
        detail=f"Please check {', '.join(numbers)} against the source, which may write it "
        f"differently: {claim.text[:160]}",
    )


def _limit_key_claims(draft: AnswerDraft) -> None:
    key_claims = [c for section in draft.sections for c in section.claims if c.is_key]
    for claim in key_claims[MAX_KEY_CLAIMS:]:
        claim.is_key = False


def _cite(evidence: EvidenceItem, number: int) -> CitationSnapshot:
    return CitationSnapshot(
        citation_no=number,
        page_id=evidence.page_id,
        rev_id=evidence.rev_id,
        title=evidence.title,
        url=evidence.url,
        permalink=build_permalink(evidence.rev_id),
        section_path=evidence.section_path,
        passage_text=evidence.text,
        evidence_label=evidence.label,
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
    """Make the system gaps match what really happened in the run.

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
    """Return the final status and end reason; the first matching rule wins."""
    if not gaps and dropped_claims == 0 and not cost_cap_hit and not out_of_scope:
        return "completed", "answered"

    if cost_cap_hit or any(g.kind == "cost_cap" for g in gaps):
        return "completed_with_gaps", "cost_cap"
    if not has_citations and not out_of_scope:
        return "completed_with_gaps", "no_evidence"
    if budget_exhausted or any(g.kind == "budget_exhausted" for g in gaps):
        return "completed_with_gaps", "budget_exhausted"
    return "completed_with_gaps", "gaps_reported"
