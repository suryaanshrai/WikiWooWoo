"""Checks on a draft: citations, gaps, summary and the final status."""

from __future__ import annotations

from typing import Any

import pytest

from tests.unit.agent_helpers import make_evidence
from wikiwoowoo.agent.schemas import AnswerDraft, ClaimDraft, GapItem, GapKind, SectionDraft
from wikiwoowoo.agent.validator import (
    ValidationResult,
    append_systemic_gaps,
    build_permalink,
    decide_terminal_status,
    extract_numbers_years_and_proper_nouns,
    validate_citations,
)
from wikiwoowoo.retrieval.snapshots import EvidenceItem

pytestmark = pytest.mark.unit


def test_clean_draft_passes_with_a_limited_number_of_key_claims() -> None:
    ev_map = {
        "E1": make_evidence(
            "E1", "Python was created in 1991 by Guido van Rossum.", page_id=1, rev_id=11
        ),
        "E2": make_evidence(
            "E2", "Python 3.0 was released in December 2008.", page_id=2, rev_id=22
        ),
    }
    claims = [
        ClaimDraft(
            sub_question_id="sq1",
            text=f"Python was created in 1991 by Guido (fact {i}).",
            material=True,
            is_key=True,
            evidence_labels=["E1", "E1"],
        )
        for i in range(6)
    ]
    claims.append(
        ClaimDraft(
            sub_question_id="sq1",
            text="Python 3.0 was released in December 2008.",
            material=True,
            is_key=True,
            evidence_labels=["E2"],
        )
    )
    claims.append(
        ClaimDraft(
            sub_question_id="",
            text="Overview of key milestones:",
            material=False,
            is_key=False,
            evidence_labels=[],
        )
    )
    draft = AnswerDraft(
        interpretation="",
        assumptions=[],
        other_interpretations=[],
        sections=[SectionDraft(heading="History", claims=claims)],
        gaps=[],
        summary="Python launched in 1991. Version 3.0 arrived in 2008.",
        topics=["Python"],
    )
    res = validate_citations(draft, ev_map)
    assert res.action == "proceed"
    assert res.material_total == 7
    assert res.material_failed == 0
    assert res.dropped_claims == 0
    assert res.failure_rate == 0.0
    assert len(res.citations) == 2
    assert res.citations[0].citation_no == 1
    assert res.citations[0].permalink == build_permalink(11)
    assert res.citations[1].citation_no == 2
    assert res.citations[1].permalink == build_permalink(22)
    assert res.validated_draft.sections[0].claims[0].evidence_labels == ["E1"]
    assert sum(1 for c in res.validated_draft.sections[0].claims if c.is_key) == 5
    report = res.to_report()
    assert report["citation_count"] == 2
    assert res.citations[0].to_dict()["evidence_label"] == "E1"


def test_uncited_or_drifting_claims_are_retried_then_dropped() -> None:
    ev_map = {
        "E1": make_evidence("E1", "The Eiffel Tower opened in 1889 in Paris."),
    }
    # One of two facts is uncited: above the 30% that is tolerated.
    draft = AnswerDraft(
        interpretation="",
        assumptions=[],
        other_interpretations=[],
        sections=[
            SectionDraft(
                heading="Facts",
                claims=[
                    ClaimDraft(
                        sub_question_id="sq1",
                        text="The Eiffel Tower is in Paris and opened in 1889 and 1999 in A.",
                        material=True,
                        is_key=False,
                        evidence_labels=["E1", "E99"],
                    ),
                    ClaimDraft(
                        sub_question_id="sq1",
                        text="Unsupported hallucinated claim.",
                        material=True,
                        is_key=False,
                        evidence_labels=["E77"],
                    ),
                ],
            )
        ],
        gaps=[],
        summary="Short summary. Second sentence.",
        topics=["Paris"],
    )
    retry_res = validate_citations(draft, ev_map, retry_count=0, has_retry_budget=True)
    assert retry_res.action == "retry_writer"
    assert retry_res.failure_rate == pytest.approx(0.5)
    assert any(v["rule"] == "unknown_label" for v in retry_res.violations)
    assert any(v["rule"] == "uncited_material_claim" for v in retry_res.violations)
    assert any("1999" in w["missing"] for w in retry_res.drift_warnings)

    # After the retry the uncited fact becomes a gap.
    proceed_res = validate_citations(draft, ev_map, retry_count=1, has_retry_budget=True)
    assert proceed_res.action == "proceed"
    assert proceed_res.dropped_claims == 1
    assert len(proceed_res.validated_draft.sections[0].claims) == 1
    assert proceed_res.validated_draft.gaps[0].kind == "unverified_claim"

    # No budget left: no retry.
    nobudget_res = validate_citations(draft, ev_map, retry_count=0, has_retry_budget=False)
    assert nobudget_res.action == "proceed"

    # With the check switched off the claim stays, but unknown labels still go.
    eval_res = validate_citations(draft, ev_map, retry_count=0, enforce_rejection=False)
    assert eval_res.action == "proceed"
    assert eval_res.dropped_claims == 0
    assert len(eval_res.validated_draft.sections[0].claims) == 2
    assert eval_res.validated_draft.sections[0].claims[0].evidence_labels == ["E1"]
    assert eval_res.validated_draft.sections[0].claims[1].evidence_labels == []
    assert len(eval_res.citations) == 1

    empty_res = validate_citations(
        AnswerDraft(
            interpretation="",
            assumptions=[],
            other_interpretations=[],
            sections=[],
            gaps=[],
            summary="No facts. Done.",
            topics=[],
        ),
        ev_map,
    )
    assert empty_res.action == "proceed"
    assert empty_res.failure_rate == 0.0

    # The first word of a sentence is not taken for a name.
    tokens = extract_numbers_years_and_proper_nouns("The Eiffel Tower has 3 levels.")
    assert "the" not in tokens
    assert "eiffel" in tokens
    assert "3" in tokens


def test_system_gaps_are_added_once_and_the_worst_decides_the_status() -> None:
    outcomes = [
        {"page_id": 10, "title": "Alpha", "status": "failed", "reason": "timeout"},
        {"page_id": 11, "title": "Beta", "status": "added", "truncated": True},
        {"page_id": 12, "title": "Gamma", "status": "added", "truncated": True},
    ]
    gaps = append_systemic_gaps(
        [GapItem(sub_question_id="", kind="fetch_failed", detail="Failed fetch Alpha")],
        article_outcomes=outcomes,
        cited_page_ids={11},  # nobody cites Gamma
        cost_cap_hit=True,
        budget_exhausted=False,
        has_evidence=False,
        out_of_scope=False,
    )
    kinds = [g.kind for g in gaps]
    assert kinds.count("fetch_failed") == 1
    assert "article_truncated" in kinds
    assert "cost_cap" in kinds
    assert "no_evidence" in kinds

    gaps2 = append_systemic_gaps(
        gaps,
        article_outcomes=outcomes,
        cited_page_ids={11},
        cost_cap_hit=True,
        budget_exhausted=False,
        has_evidence=False,
        out_of_scope=False,
    )
    assert len(gaps2) == len(gaps)

    oos_gaps = append_systemic_gaps(
        [],
        article_outcomes=[],
        cited_page_ids=set(),
        cost_cap_hit=False,
        budget_exhausted=False,
        has_evidence=False,
        out_of_scope=True,
    )
    assert oos_gaps == []

    assert decide_terminal_status(
        [], dropped_claims=0, cost_cap_hit=False, out_of_scope=False, has_citations=True
    ) == ("completed", "answered")
    assert decide_terminal_status(
        gaps, dropped_claims=0, cost_cap_hit=True, out_of_scope=False, has_citations=False
    ) == ("completed_with_gaps", "cost_cap")
    assert decide_terminal_status(
        [GapItem(sub_question_id="", kind="budget_exhausted", detail="cap")],
        dropped_claims=0,
        cost_cap_hit=False,
        out_of_scope=False,
        has_citations=False,
    ) == ("completed_with_gaps", "no_evidence")
    assert decide_terminal_status(
        [GapItem(sub_question_id="", kind="budget_exhausted", detail="cap")],
        dropped_claims=0,
        cost_cap_hit=False,
        out_of_scope=False,
        has_citations=True,
    ) == ("completed_with_gaps", "budget_exhausted")
    assert decide_terminal_status(
        [
            GapItem(
                sub_question_id="",
                kind="gaps_reported" if False else "unverified_claim",
                detail="x",
            )
        ],
        dropped_claims=1,
        cost_cap_hit=False,
        out_of_scope=False,
        has_citations=True,
    ) == ("completed_with_gaps", "gaps_reported")
    assert decide_terminal_status(
        [GapItem(sub_question_id="", kind="out_of_scope", detail="nope")],
        dropped_claims=0,
        cost_cap_hit=False,
        out_of_scope=True,
        has_citations=False,
    ) == ("completed_with_gaps", "gaps_reported")


def _gaps(kind: GapKind, **over: Any) -> list[str]:
    facts: dict[str, Any] = {
        "article_outcomes": [{"page_id": 1, "title": "A", "status": "added"}],
        "cited_page_ids": {1},
        "cost_cap_hit": False,
        "budget_exhausted": False,
        "has_evidence": True,
        "out_of_scope": False,
    }
    gap = GapItem(sub_question_id="", kind=kind, detail="Something is missing.")
    return [g.kind for g in append_systemic_gaps([gap], **(facts | over))]


@pytest.mark.parametrize(
    ("kind", "fact"),
    [
        ("cost_cap", {"cost_cap_hit": True}),
        ("budget_exhausted", {"budget_exhausted": True}),
        ("out_of_scope", {"out_of_scope": True}),
    ],
)
def test_writer_cannot_invent_the_cause_of_a_gap(kind: GapKind, fact: dict[str, Any]) -> None:
    assert _gaps(kind) == ["no_evidence"]
    assert _gaps(kind, **fact) == [kind]


def test_invented_fetch_failure_and_truncation_are_corrected() -> None:
    assert _gaps("fetch_failed") == ["no_evidence"]
    assert _gaps("article_truncated") == []


_PASSAGE = EvidenceItem(
    label="E1",
    chunk_id=1,
    page_id=1,
    rev_id=1,
    title="Eiffel Tower",
    url="u",
    section_path=("Eiffel Tower",),
    text="The tower was opened in 1889 by Gustave Eiffel's company. It is 330 metres tall.",
)


def _validate(
    summary: str, *uncited: str, retry_count: int = 1, question: str = "How tall is it?"
) -> ValidationResult:
    def claim(text: str, material: bool, labels: list[str]) -> ClaimDraft:
        return ClaimDraft(
            sub_question_id="", text=text, material=material, is_key=False, evidence_labels=labels
        )

    claims = [claim("The tower opened in 1889.", True, ["E1"])]
    claims += [claim(text, False, []) for text in uncited]
    draft = AnswerDraft(
        interpretation="",
        assumptions=[],
        other_interpretations=[],
        sections=[SectionDraft(heading="", claims=claims)],
        gaps=[],
        summary=summary,
        topics=[],
    )
    return validate_citations(draft, {"E1": _PASSAGE}, retry_count, question=question)


@pytest.mark.parametrize(
    "fact",
    ["It was sold in 1925.", "Paris owns the tower.", "It was designed by Stephen Sauvestre."],
)
def test_uncited_fact_marked_immaterial_is_rejected(fact: str) -> None:
    result = _validate("Fine.", fact)
    assert result.dropped_claims == 1
    assert [g.kind for g in result.validated_draft.gaps] == ["unverified_claim"]


@pytest.mark.parametrize(
    "line", ["Here is a short overview.", "Overall, two points matter. The first is age."]
)
def test_framing_line_without_facts_is_kept(line: str) -> None:
    assert _validate("Fine.", line).dropped_claims == 0


@pytest.mark.parametrize(
    "summary",
    [
        "The tower was opened in 1889 by Eiffel.",
        "Visitors can climb 330 metres.",  # first word is only capitalised by position
        "The Burj Khalifa is not covered.",  # named in the question
        "Wikipedia says that the Eiffel Tower opened in 1889.",
        "The 1889-opened Eiffel-Tower stands.",  # hyphens join words that are all known
    ],
)
def test_summary_backed_by_the_sources_or_the_question_is_untouched(summary: str) -> None:
    result = _validate(summary, retry_count=0, question="Is it taller than the Burj Khalifa?")
    assert result.action == "proceed"
    assert result.validated_draft.summary == summary


@pytest.mark.parametrize("bad", ["It has 9 million visitors.", "Its owner is Stephen Sauvestre."])
def test_unbacked_summary_is_retried_then_replaced_by_cited_claims(bad: str) -> None:
    summary = f"The tower opened in 1889. {bad}"
    first = _validate(summary, retry_count=0)
    assert first.action == "retry_writer"
    assert first.violations[0]["rule"] == "unsupported_summary"
    assert first.violations[0]["claim"] == summary
    assert set(first.violations[0]["missing"]) <= {"9", "stephen", "sauvestre"}
    assert _validate(summary).validated_draft.summary == "The tower opened in 1889."


def test_summary_of_one_unbacked_sentence_becomes_the_first_claim() -> None:
    result = _validate("It has 9 million visitors.")
    assert result.validated_draft.summary == "The tower opened in 1889."


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("The tower is 330 metres tall.", True),
        ("The tower is 450 metres tall.", False),
        ("It opened in 1889, not in 1925.", True),  # 1925 is in the question
        ("It opened in 1998.", False),
    ],
)
def test_reader_is_asked_to_check_a_number_when_no_judge_follows(text: str, found: bool) -> None:
    claim = ClaimDraft(
        sub_question_id="", text=text, material=True, is_key=False, evidence_labels=["E1"]
    )
    draft = AnswerDraft(
        interpretation="",
        assumptions=[],
        other_interpretations=[],
        sections=[SectionDraft(heading="", claims=[claim])],
        gaps=[],
        summary="Fine.",
        topics=[],
    )
    question = "Did it open in 1925?"
    evidence = {"E1": _PASSAGE}
    result = validate_citations(draft, evidence, 1, question=question, judged=False)
    assert result.dropped_claims == result.material_failed == 0
    assert [text in gap.detail for gap in result.validated_draft.gaps] == ([] if found else [True])
    judged = validate_citations(draft, evidence, 1, question=question)
    assert judged.validated_draft.gaps == []


@pytest.mark.parametrize(
    ("passage", "claim", "found"),
    [
        ("The crew had three members.", "The crew had 3 members.", True),
        ("It would be .035% better.", "It would be 0.035% better.", True),
        ("The tower is 330m tall.", "The tower is 330 metres tall.", True),
        ("The war of 1939\u201345 ended.", "The war ended in 1945.", True),
        ("It sold 1,234,567 copies.", "It sold 1234567 copies.", True),
        ("Wi-Fi uses the same band.", "Wi-Fi 802.11b uses the same band.", True),
        ("It sold 1,234,567 copies.", "It sold 1,234,568 copies.", False),
        ("It would be .035% better.", "It would be 0.35% better.", False),
        ("It costs 3.5 dollars.", "It costs 3.50 dollars.", True),
        ("The war lasted from 1939 to 1945.", "The war of 1939-45 ended.", True),
        ("The war lasted from 1939 to 1944.", "The war of 1939-45 ended.", False),
        ("It has twenty rooms.", "It has 20 rooms.", True),
        ("It is song No.5.", "It is song 5.", True),
        ("It has many rooms.", "It is one of the largest.", True),
    ],
)
def test_numbers_match_however_the_article_writes_them(
    passage: str, claim: str, found: bool
) -> None:
    draft = AnswerDraft(
        interpretation="",
        assumptions=[],
        other_interpretations=[],
        sections=[
            SectionDraft(
                heading="",
                claims=[
                    ClaimDraft(
                        sub_question_id="",
                        text=claim,
                        material=True,
                        is_key=False,
                        evidence_labels=["E1"],
                    )
                ],
            )
        ],
        gaps=[],
        summary="Fine.",
        topics=[],
    )
    evidence = {"E1": make_evidence("E1", passage)}
    result = validate_citations(draft, evidence, 1, judged=False)
    assert len(result.validated_draft.gaps) == (0 if found else 1)
    again = validate_citations(result.validated_draft, evidence, 1, judged=False)
    assert again.validated_draft.gaps == result.validated_draft.gaps


def test_blank_texts_never_reach_the_answer() -> None:
    result = _validate("  ")
    assert result.validated_draft.summary == "The tower opened in 1889."

    draft = result.validated_draft.model_copy(deep=True)
    draft.sections[0].claims.append(draft.sections[0].claims[0].model_copy(update={"text": " "}))
    draft.gaps.append(GapItem(kind="no_evidence", sub_question_id="", detail=""))
    checked = validate_citations(draft, {}, enforce_rejection=False).validated_draft
    assert all(claim.text.strip() for claim in checked.sections[0].claims)
    assert all(gap.detail for gap in checked.gaps)


def _check(
    summary: str,
    passage: str,
    *claims: tuple[str, bool],
    labels: tuple[str, ...] = ("E1",),
    out_of_scope: bool = False,
) -> ValidationResult:
    draft = AnswerDraft(
        interpretation="",
        assumptions=[],
        other_interpretations=[],
        sections=[
            SectionDraft(
                heading="",
                claims=[
                    ClaimDraft(
                        sub_question_id="",
                        text=text,
                        material=True,
                        is_key=is_key,
                        evidence_labels=list(labels),
                    )
                    for text, is_key in claims
                ],
            )
        ],
        gaps=[],
        summary=summary,
        topics=[],
    )
    evidence = {label: make_evidence(label, passage) for label in ("E1", "E2")}
    return validate_citations(draft, evidence, 1, out_of_scope=out_of_scope)


@pytest.mark.parametrize(
    ("passage", "summary"),
    [
        ("The tower is 330m tall.", "It is 330 metres tall."),
        ("The tower has three floors.", "It has 3 floors."),
        ("It is a Viking-age town.", "It was a Viking town."),
        ("The composer is Anton\u00edn Dvo\u0159\u00e1k.", "It is by Antonin Dvorak."),
        ("The port is Izmir.", "The port is \u0130zmir."),
        ("The city is Lodz.", "The city is \u0141\u00f3d\u017a."),
    ],
)
def test_summary_that_only_spells_a_fact_differently_is_kept(passage: str, summary: str) -> None:
    result = _check(summary, passage, ("It is old.", True))
    assert result.validated_draft.summary == summary


@pytest.mark.parametrize(
    ("claims", "summary"),
    [
        ((("A one.", False), ("B two.", True), ("C.", True), ("D.", True)), "B two. C."),
        ((("A one.", False), ("B two.", False), ("C.", False)), "A one. B two."),
        ((), "The sources did not give a verified answer."),
    ],
)
def test_unbacked_summary_is_replaced_as_a_whole(
    claims: tuple[tuple[str, bool], ...], summary: str
) -> None:
    result = _check("It lies near St. Petersburg in Russia.", "It is near a city.", *claims)
    assert result.validated_draft.summary == summary


def test_summary_of_an_out_of_scope_run_is_not_checked() -> None:
    summary = "Wikipedia has no live Tesla prices. Try Yahoo Finance."
    assert _check(summary, "", out_of_scope=True).validated_draft.summary == summary
    assert _check(summary, "").validated_draft.summary != summary


@pytest.mark.parametrize(
    ("written", "kept", "unknown"),
    [
        ("[E1]", ["E1"], []),
        ("e1", ["E1"], []),
        ("E1 ", ["E1"], []),
        ("E1, E2", ["E1", "E2"], []),
        ("E1, E9", ["E1"], ["E9"]),
        ("E12", [], ["E12"]),
        ("the article", [], ["the article"]),
    ],
)
def test_labels_are_read_however_the_model_writes_them(
    written: str, kept: list[str], unknown: list[str]
) -> None:
    result = _check("Fine.", "It is old.", ("It is old.", True), labels=(written,))
    assert list(result.label_to_no) == kept
    assert [v["unknown"] for v in result.violations if v["rule"] == "unknown_label"] == (
        [unknown] if unknown else []
    )


@pytest.mark.parametrize(
    ("name", "fact"),
    [
        ("\u0141\u00f3d\u017a", "lodz"),
        ("\u014csaka", "osaka"),
        ("\u0130zmir", "izmir"),
        ("\u0160ibenik", "sibenik"),
        ("G\u00f6del", "godel"),
        ("G\u00f6del's", "godel"),
    ],
)
def test_names_with_accents_are_facts(name: str, fact: str) -> None:
    assert extract_numbers_years_and_proper_nouns(f"near {name}") == {fact}


def test_cited_remark_is_kept_but_not_counted_as_a_fact() -> None:
    draft = _validate("Fine.").validated_draft
    draft.sections[0].claims[0].material = False
    result = validate_citations(draft, {"E1": _PASSAGE}, 1)
    assert (result.material_total, len(result.citations)) == (0, 1)


def test_failed_fetch_that_the_writer_left_out_becomes_a_gap() -> None:
    failed = [{"page_id": 10, "title": "Alpha", "status": "failed", "reason": "timeout"}]
    assert _gaps("no_evidence", article_outcomes=failed) == ["no_evidence", "fetch_failed"]
