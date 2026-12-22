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

# A leading point counts only at the start of a word: ".035%" but not "No.5".
_NUMBER_RE = re.compile(r"(?:(?<![\w.])\.)?\d+(?:[.,]\d+)*")
_SHORT_RANGE_RE = re.compile(r"\b(\d\d)(\d\d)[-\u2013](\d\d)(?![\w-])")
_SENTENCE_END_RE = re.compile(r"(?<=[a-z0-9)\"'%][.!?])\s+(?=[A-Z0-9])")
_WORD_RE = re.compile(r"[^\W\d_]\w*(?:['\-]\w+)*")
_LABEL_RE = re.compile(r"\bE\d+\b")
# Letters that Unicode does not split into a base letter and an accent.
_PLAIN_LETTERS = str.maketrans("łŁøØđĐı", "lLoOdDi")
_NUMBER_WORDS = dict(
    zip(
        "zero one two three four five six seven eight nine ten eleven twelve "
        "twenty thirty forty fifty sixty seventy eighty ninety".split(),
        map(str, [*range(13), *range(20, 100, 10)]),
        strict=True,
    )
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


def _plain(text: str) -> str:
    """The text without accents, so that "Dvorak" equals "Dvořák"."""
    decomposed = unicodedata.normalize("NFKD", text.translate(_PLAIN_LETTERS))
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _numbers_in(plain: str) -> set[str]:
    """Every number in one spelling: 1,234 is 1234, 3.50 is 3.5 and 1939-45 is 1939 and 1945."""
    found = set()
    for number in _NUMBER_RE.findall(_SHORT_RANGE_RE.sub(r"\1\2 \1\3", plain)):
        number = number.replace(",", "")
        if "." in number:
            number = number.rstrip("0").rstrip(".")
        found.add(f"0{number}" if number.startswith(".") else number)
    return found


def _numbers_to_check(plain: str) -> set[str]:
    """The numbers of a sentence, without names such as K2 or 802.11b."""
    return _numbers_in(
        re.sub(r"[\w.,]+", lambda m: " " if any(c.isalpha() for c in m[0]) else m[0], plain)
    )


def _known_in(text: str) -> set[str]:
    """Every word and number of a source, also as in "330m", "three" and "Viking-age"."""
    plain = _plain(text)
    words = {
        part
        for word in _WORD_RE.findall(plain.lower())
        for part in word.removesuffix("'s").split("-")
    }
    return words | _numbers_in(plain) | {_NUMBER_WORDS[w] for w in words & _NUMBER_WORDS.keys()}


def extract_numbers_years_and_proper_nouns(text: str) -> set[str]:
    """Numbers and likely names: the parts of a sentence that can be checked word by word."""
    plain = _plain(text)
    found = _numbers_to_check(plain)
    for word in _WORD_RE.findall(plain):
        name = word.removesuffix("'s")
        if name[0].isupper() and len(name) > 1 and name not in _COMMON_CAPS:
            found.add(name.lower())
    return found


def _missing_from(known: set[str], facts: set[str]) -> set[str]:
    """The facts that ``known`` lacks; "Viking-age" is there if "Viking" and "age" are."""
    return {fact for fact in facts if not set(fact.split("-")) <= known}


def _facts_of_summary(summary: str) -> set[str]:
    facts = set()
    for sentence in _SENTENCE_END_RE.split(_plain(summary)):
        first, _, rest = sentence.partition(" ")
        # A lone capital at the start says nothing: "Visitors can ..." is not a name.
        starts_with_fact = rest[:1].isupper() or first[:1].isdigit()
        facts |= extract_numbers_years_and_proper_nouns(sentence if starts_with_fact else rest)
    return facts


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
    out_of_scope: bool = False,
) -> ValidationResult:
    """Turn evidence labels into citations and reject facts that cite nothing.

    With ``enforce_rejection=False`` uncited facts are kept, but unknown labels are still dropped:
    the last step only numbers the citations of a draft that was already checked. With
    ``judged=False`` no model reviews the draft after this: a number that the cited passages lack
    is reported as a gap, and an unsupported summary is replaced without asking the writer again.
    The summary of an ``out_of_scope`` run explains why there is no answer, so no source backs it.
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
            # Models also write "[E1]", "e1" or "E1, E2" in one string.
            labels = [
                found
                for label in claim.evidence_labels
                for found in _LABEL_RE.findall(label.upper()) or [label]
            ]
            unknown = [label for label in labels if label not in evidence_by_label]
            if unknown:
                violations.append(
                    {"rule": "unknown_label", "claim": claim.text, "unknown": unknown}
                )
            claim.evidence_labels = [
                label for label in dict.fromkeys(labels) if label in evidence_by_label
            ]
            facts = extract_numbers_years_and_proper_nouns(claim.text)
            cited = [evidence_by_label[label] for label in claim.evidence_labels]
            if cited:
                # Often only the format differs, so the claim stays and the reader is told.
                if not judged:
                    sources = [f"{e.title} {' '.join(e.section_path)} {e.text}" for e in cited]
                    known = _known_in(" ".join([question, *sources]))
                    numbers = sorted(_numbers_to_check(_plain(claim.text)) - known)
                    # A draft that is checked twice already has the gap.
                    if numbers and (gap := _check_number_gap(claim, numbers)) not in checked.gaps:
                        checked.gaps.append(gap)
                if claim.material:
                    material_total += 1
                    cited_text = " ".join(evidence.text for evidence in cited)
                    missing = _missing_from(_known_in(cited_text), facts)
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

    unbacked: set[str] = set()
    if enforce_rejection and not out_of_scope:
        used_evidence = [evidence_by_label[label] for label in used_labels]
        backed_text = [
            question,
            *(claim.text for claim in cited_claims),
            *(gap.detail for gap in checked.gaps if gap.kind != "unverified_claim"),
            *(f"{evidence.title} {evidence.text}" for evidence in used_evidence),
        ]
        known = {"wikipedia", "english"} | _known_in(" ".join(backed_text))
        unbacked = _missing_from(known, _facts_of_summary(checked.summary))
    if unbacked:
        violations.append(
            {
                "rule": "unsupported_summary",
                "claim": checked.summary,
                "missing": sorted(unbacked),
            }
        )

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
    needs_rewrite = too_many_failed or (bool(unbacked) and judged)
    if needs_rewrite and retry_count == 0 and has_retry_budget:
        result.action = "retry_writer"
        return result

    if unbacked or not checked.summary.strip():
        # Cited claims are already checked, so they are a safe summary.
        best = [claim for claim in cited_claims if claim.is_key] or cited_claims
        checked.summary = (
            " ".join(claim.text for claim in best[:2])
            or "The sources did not give a verified answer."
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
