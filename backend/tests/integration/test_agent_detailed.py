"""Detailed mode: the research loop, the judge and the one revision."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from tests.integration.agent_helpers import (
    GO,
    WRITTEN,
    FakeGateway,
    FakeWikimedia,
    ScriptedModel,
    execution_context,
    go_wiki,
    load_events,
    make_analysis,
    make_answer,
    make_article,
    make_decision,
    make_page,
    make_runner,
    make_verdict,
    run_question,
    submit_and_admit,
)
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    ProviderUnavailableError,
)
from wikiwoowoo.sources.wikimedia import SearchCandidate

pytestmark = pytest.mark.integration


async def test_detailed_mode_revises_once_at_most(agent_env: dict[str, Any]) -> None:
    wiki = FakeWikimedia(
        search_candidates=[
            SearchCandidate(
                rank=1,
                page_id=201,
                title="Rust",
                description="Systems language",
                overview="Rust was started by Graydon Hoare in 2006.",
                is_disambiguation=False,
                latest_rev_id=6001,
                length_bytes=4000,
                url="https://en.wikipedia.org/wiki/Rust",
            )
        ],
        articles={
            201: make_article(
                201, "Rust", 6001, "Rust began as a personal project by Graydon Hoare in 2006."
            )
        },
    )
    decide_count = 0
    judge_count = 0
    rewrite_count = 0

    def handler(stage: str, call_key: str, _msgs: list[Any]) -> Any:
        nonlocal decide_count, judge_count, rewrite_count
        if stage == "analyze":
            return {
                "question_type": "simple",
                "ambiguity_suspected": False,
                "subject_term": "Rust",
                "candidate_titles": [],
                "first_query": "Rust language",
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        if stage == "decompose":
            return {
                "sub_questions": [
                    {"sq_id": "sq1", "text": "Who created Rust?", "queries": ["Rust"]}
                ]
            }
        if stage == "decide":
            decide_count += 1
            if decide_count == 1:
                return {
                    "action": "search",
                    "unit_id": "s1",
                    "query": "Rust language",
                    "page_ids": [],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "find rust",
                }
            if decide_count == 2:
                return {
                    "action": "fetch",
                    "unit_id": "",
                    "query": "",
                    "page_ids": [201],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "read rust",
                }
            return {
                "action": "finish",
                "unit_id": "",
                "query": "",
                "page_ids": [],
                "k": 0,
                "coverage": [{"sq_id": "sq1", "status": "covered"}],
                "note": "done",
                "reason": "enough",
            }
        if stage == "write":
            return {
                "interpretation": "",
                "assumptions": [],
                "other_interpretations": [],
                "sections": [
                    {
                        "heading": "Rust",
                        "claims": [
                            {
                                "sub_question_id": "sq1",
                                "text": "Rust began in 2006 by Graydon Hoare.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            },
                            {
                                "sub_question_id": "sq1",
                                "text": "Rust was written in 1995.",
                                "material": True,
                                "is_key": False,
                                "evidence_labels": ["E1"],
                            },
                        ],
                    }
                ],
                "gaps": [],
                "summary": "Rust began in 2006. Graydon Hoare started it.",
                "topics": ["Rust"],
            }
        if stage == "judge":
            judge_count += 1
            # ALWAYS return revise + missing coverage -> graph MUST loop at most once!
            return {
                "verdict": "revise",
                "claim_judgments": [
                    {"claim_no": 1, "verdict": "supported", "note": "ok"},
                    {"claim_no": 2, "verdict": "unsupported", "note": "wrong year"},
                ],
                "sub_question_coverage": [{"sq_id": "sq1", "status": "partial"}],
                "missing_aspects": ["Need version history"],
                "suggested_queries": ["Rust version history"],
                "summary": "Needs revision.",
            }
        if stage == "rewrite":
            rewrite_count += 1
            return {
                "interpretation": "",
                "assumptions": [],
                "other_interpretations": [],
                "sections": [
                    {
                        "heading": "Rust",
                        "claims": [
                            {
                                "sub_question_id": "sq1",
                                "text": "Rust began in 2006 by Graydon Hoare.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            }
                        ],
                    }
                ],
                "gaps": [
                    {
                        "sub_question_id": "sq1",
                        "kind": "unverified_claim",
                        "detail": "Removed unsupported 1995 claim.",
                    }
                ],
                "summary": "Rust began in 2006. One claim was removed.",
                "topics": ["Rust"],
            }
        raise AssertionError(f"Unexpected call {stage}/{call_key}")

    runner = make_runner(agent_env, wiki=wiki, gateway=FakeGateway(handler))
    run_row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Tell me about Rust", mode="detailed"
    )
    await runner(execution_context(agent_env, run_row))

    assert judge_count == 2  # initial + 1 post-revision pass
    assert rewrite_count == 1
    async with agent_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, agent_env["ctx"], run_row["id"])
        assert detail["status"] == "completed_with_gaps"
        assert detail["sub_questions"][0]["coverage"] == "partial"


async def test_decide_sees_the_evidence_and_earlier_searches(agent_env: dict[str, Any]) -> None:
    script = ScriptedModel(
        analyze=make_analysis(),
        decide=[
            make_decision("search", query="Go language"),
            make_decision("fetch", page_ids=[501, 501]),
            make_decision("finish"),
        ],
        write=make_answer(("Go was designed at Google.", "E1")),
    )
    wiki = go_wiki()
    await run_question(agent_env, wiki, script, question="Who designed Go?", mode="detailed")
    assert wiki.fetch_calls == [501]
    assert "Go language" in script.prompts["decide"][1]
    passages = script.prompts["decide"][2].split("<passage label=")[1:]
    assert any("designed at Google in 2009" in p for p in passages)


async def test_last_fetch_is_not_spent_on_an_article_already_read(
    agent_env: dict[str, Any],
) -> None:
    pages = [
        GO,
        make_page(502, "Rust", "Rust is a language."),
        make_page(503, "C", "C is a language."),
    ]
    wiki = go_wiki(
        search_candidates=[p[0] for p in pages],
        articles={501 + i: p[2] for i, p in enumerate(pages)},
    )
    script = ScriptedModel(
        analyze=make_analysis(),
        decide=[
            make_decision("search", query="languages"),
            make_decision("fetch", page_ids=[501, 502]),
            make_decision("fetch", page_ids=[501, 503]),
            make_decision("finish"),
        ],
        write=make_answer(),
    )
    await run_question(agent_env, wiki, script, question="Compare three languages", mode="detailed")
    assert sorted(wiki.fetch_calls) == [501, 502, 503]


async def test_two_searches_with_the_same_model_unit_id_both_run(agent_env: dict[str, Any]) -> None:
    script = ScriptedModel(
        analyze=make_analysis(),
        decide=[
            make_decision("search", unit_id="sq1", query="first"),
            make_decision("search", unit_id="sq1", query="second"),
            make_decision("finish"),
        ],
        write=make_answer(),
    )
    wiki = go_wiki()
    detail = await run_question(
        agent_env, wiki, script, question="Who designed Go?", mode="detailed"
    )
    assert wiki.search_calls == ["first", "second"]
    assert detail["budget"]["searches_used"] == 2


async def test_detailed_mode_can_read_a_backup_search_hit_without_page_id(
    agent_env: dict[str, Any],
) -> None:
    hit = replace(GO[0], page_id=None, latest_rev_id=None, length_bytes=None)
    wiki = go_wiki(search_candidates=[hit], lookup_entries=[GO[1]])
    script = ScriptedModel(
        analyze=make_analysis(),
        decide=[
            make_decision("search", query="Go"),
            make_decision("fetch", page_ids=[-1]),
            make_decision("finish"),
        ],
        write=make_answer(("Go was designed at Google.", "E1")),
    )
    await run_question(agent_env, wiki, script, question="Who designed Go?", mode="detailed")
    assert "page_id=-1 title='Go'" in script.prompts["decide"][1]
    assert wiki.fetch_calls == [501]


SEARCH_READ_FINISH = [
    make_decision("search", query="Go"),
    make_decision("fetch", page_ids=[501]),
    make_decision("finish"),
]


@pytest.mark.parametrize("mode", ["fast", "detailed"])
@pytest.mark.parametrize(
    "error",
    [ProviderUnavailableError("down"), InvalidModelOutputError("bad"), CostReserveReachedError("")],
)
async def test_answer_is_kept_when_the_judge_call_fails(
    agent_env: dict[str, Any], mode: str, error: Exception
) -> None:
    script = ScriptedModel(
        analyze=make_analysis(),
        decide=list(SEARCH_READ_FINISH),
        write=make_answer(WRITTEN[0]),
        judge=error,
    )
    detail = await run_question(
        agent_env,
        go_wiki(),
        script,
        question="Who designed Go?",
        mode=mode,
        FAST_LIGHT_JUDGE_ENABLED=True,
    )
    assert detail["status"] in ("completed", "completed_with_gaps")
    assert len(detail["answer"]["citations"]) == 1


@pytest.mark.parametrize(
    "rewrite",
    [
        InvalidModelOutputError("bad"),
        make_answer(*WRITTEN),  # the editor kept the rejected claim
        make_answer(WRITTEN[0]),  # the editor removed it without telling the reader
    ],
)
async def test_unsupported_claim_becomes_a_gap_whatever_the_rewrite_does(
    agent_env: dict[str, Any], rewrite: Any
) -> None:
    script = ScriptedModel(
        analyze=make_analysis(),
        decide=list(SEARCH_READ_FINISH),
        write=make_answer(*WRITTEN),
        judge=make_verdict("pass", "supported", "unsupported"),
        rewrite=rewrite,
    )
    detail = await run_question(
        agent_env, go_wiki(), script, question="Who designed Go?", mode="detailed"
    )
    texts = [c["text"] for s in detail["answer"]["sections"] for c in s["claims"]]
    assert texts == ["Go was designed at Google."]
    assert detail["status"] == "completed_with_gaps"
    assert [g["kind"] for g in detail["answer"]["gaps"] if "1995" in g["detail"]] == [
        "unverified_claim"
    ]


async def test_support_labels_follow_their_claims_after_a_rewrite(
    agent_env: dict[str, Any],
) -> None:
    good = [("Go was designed at Google.", "E1"), ("Go is a language.", "E1")]
    script = ScriptedModel(
        analyze=make_analysis(),
        decide=list(SEARCH_READ_FINISH),
        write=make_answer(("Go is from 1995.", "E1"), *good),
        judge=make_verdict("revise", "unsupported", "supported", "partial"),
        rewrite=make_answer(*good),
    )
    detail = await run_question(
        agent_env, go_wiki(), script, question="Who designed Go?", mode="detailed"
    )
    async with agent_env["app_pool"].connection() as conn:
        cur = await conn.execute(
            "SELECT text, support FROM answer_claims WHERE run_id = %s ORDER BY claim_no",
            (detail["run_id"],),
        )
        rows = [(r["text"], r["support"]) for r in await cur.fetchall()]
    assert rows == [("Go was designed at Google.", "supported"), ("Go is a language.", "partial")]


async def test_cost_cap_at_the_writer_ends_with_gaps_not_a_failure(
    agent_env: dict[str, Any],
) -> None:
    script = ScriptedModel(analyze=make_analysis(), write=CostReserveReachedError("cap"))
    detail = await run_question(
        agent_env, go_wiki(), script, question="Who designed Go?", mode="fast"
    )
    assert (detail["status"], detail["end_reason"]) == ("completed_with_gaps", "cost_cap")


async def test_revision_round_keeps_its_own_events(agent_env: dict[str, Any]) -> None:
    script = ScriptedModel(
        analyze=make_analysis(),
        decide=[*SEARCH_READ_FINISH, make_decision("finish")],
        write=make_answer(WRITTEN[0]),
        judge=[
            make_verdict("revise", sub_question_coverage=[{"sq_id": "sq1", "status": "missing"}]),
            make_verdict(),
        ],
    )
    detail = await run_question(
        agent_env, go_wiki(), script, question="Who designed Go?", mode="detailed"
    )
    types = [e["event_type"] for e in await load_events(agent_env, detail["run_id"])]
    assert types.count("answer.drafted") == 2
    assert types.count("citations.validated") == 2
