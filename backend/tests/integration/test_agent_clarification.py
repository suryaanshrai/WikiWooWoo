"""Questions with more than one meaning."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from evals.fakes import (
    FakeGateway,
    FakeWikimedia,
    ScriptedModel,
    make_analysis,
    make_answer,
    make_article,
    make_meanings,
    make_page,
    make_runner,
)

from tests.integration.agent_helpers import (
    COMPANY,
    FRUIT,
    apple_wiki,
    execution_context,
    load_detail,
    load_events,
    run_question,
    submit_and_admit,
)
from wikiwoowoo.db.repos import run_clarifications, run_endings, run_queue
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.sources.wikimedia import LookupEntry, SearchCandidate

pytestmark = pytest.mark.integration


async def test_clarification_pauses_the_run_and_survives_a_lost_checkpoint(
    agent_env: dict[str, Any],
) -> None:
    wiki = FakeWikimedia(
        lookup_entries=[
            LookupEntry(
                requested_title="Mercury (planet)",
                page_id=301,
                title="Mercury (planet)",
                canonical_url="https://en.wikipedia.org/wiki/Mercury_(planet)",
                latest_rev_id=7001,
                length_bytes=3000,
                description="Smallest planet",
                overview="Mercury is the first planet from the Sun.",
            ),
            LookupEntry(
                requested_title="Mercury (element)",
                page_id=302,
                title="Mercury (element)",
                canonical_url="https://en.wikipedia.org/wiki/Mercury_(element)",
                latest_rev_id=7002,
                length_bytes=3000,
                description="Chemical element",
                overview="Mercury is a chemical element with symbol Hg.",
            ),
        ],
        search_candidates=[
            SearchCandidate(
                rank=1,
                page_id=301,
                title="Mercury (planet)",
                description="Smallest planet",
                overview="Mercury is the first planet from the Sun.",
                is_disambiguation=False,
                latest_rev_id=7001,
                length_bytes=3000,
                url="https://en.wikipedia.org/wiki/Mercury_(planet)",
            )
        ],
        articles={
            301: make_article(
                301, "Mercury (planet)", 7001, "Mercury is the closest planet to the Sun."
            )
        },
    )

    seen_interps: list[str] = []

    def handler(stage: str, call_key: str, msgs: list[Any]) -> Any:
        if stage == "analyze" and call_key == "analyze:init":
            return {
                "question_type": "ambiguous_candidate",
                "ambiguity_suspected": True,
                "subject_term": "Mercury",
                "candidate_titles": ["Mercury (planet)", "Mercury (element)"],
                "first_query": "Mercury",
                "parts": [],
                "standalone_question": "",
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        if stage == "analyze" and call_key == "analyze:score":
            return {
                "context_resolves_it": False,
                "interpretations": [
                    {
                        "option_id": "planet",
                        "label": "Mercury (planet)",
                        "description": "Planet",
                        "page_id": 301,
                        "likelihood": 0.45,
                    },
                    {
                        "option_id": "element",
                        "label": "Mercury (element)",
                        "description": "Element",
                        "page_id": 302,
                        "likelihood": 0.40,
                    },
                ],
            }
        if stage == "decompose":
            seen_interps.append(str(msgs[1].content))
            return {
                "sub_questions": [
                    {"sq_id": "sq1", "text": "About Mercury planet", "queries": ["Mercury planet"]}
                ]
            }
        if stage == "decide":
            if call_key == "decide:0":
                return {
                    "action": "search",
                    "query": "Mercury planet",
                    "page_ids": [],
                    "coverage": [],
                    "reason": "s",
                }
            if call_key == "decide:1":
                return {
                    "action": "fetch",
                    "query": "",
                    "page_ids": [301],
                    "coverage": [],
                    "reason": "f",
                }
            return {
                "action": "finish",
                "query": "",
                "page_ids": [],
                "coverage": [{"sq_id": "sq1", "status": "covered"}],
                "reason": "done",
            }
        if stage == "write":
            return {
                "interpretation": "Mercury (planet)",
                "assumptions": [],
                "other_interpretations": [],
                "sections": [
                    {
                        "heading": "Overview",
                        "claims": [
                            {
                                "sub_question_id": "sq1",
                                "text": "Mercury is the closest planet to the Sun.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            }
                        ],
                    }
                ],
                "gaps": [],
                "summary": "Mercury is the closest planet to the Sun. It is the smallest planet.",
                "topics": ["Mercury"],
            }
        if stage == "judge":
            return {
                "verdict": "pass",
                "claim_judgments": [{"claim_no": 1, "verdict": "supported", "note": "ok"}],
                "sub_question_coverage": [{"sq_id": "sq1", "status": "covered"}],
                "missing_aspects": [],
                "suggested_queries": [],
                "summary": "ok",
            }
        raise AssertionError(f"Unexpected {stage}/{call_key}")

    runner = make_runner(agent_env, wiki=wiki, gateway=FakeGateway(handler))

    r1 = await submit_and_admit(
        agent_env["app_pool"],
        agent_env["ctx"],
        question="Tell me about Mercury",
        mode="detailed",
        interactive=True,
    )
    await runner(execution_context(agent_env, r1))
    assert wiki.search_calls == []  # nothing is spent before the user has answered

    async with agent_env["app_pool"].connection() as conn:
        d1 = await runs_repo.get_run_detail(conn, agent_env["ctx"], r1["id"])
        assert d1["status"] == "awaiting_clarification"
        await run_clarifications.reply_clarification(
            conn, agent_env["ctx"], r1["id"], option_id="option_1"
        )
        r1_resumed = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert r1_resumed is not None and r1_resumed["previous_queued_reason"] == "resume_clarification"
    await runner(execution_context(agent_env, r1_resumed))
    async with agent_env["app_pool"].connection() as conn:
        d1_done = await runs_repo.get_run_detail(conn, agent_env["ctx"], r1["id"])
        assert d1_done["status"] == "completed"
        assert d1_done["answer"]["interpretation"] == "Mercury (planet)"

    r2 = await submit_and_admit(
        agent_env["app_pool"],
        agent_env["ctx"],
        question="Explain Mercury",
        mode="detailed",
        interactive=True,
    )
    await runner(execution_context(agent_env, r2))
    async with agent_env["app_pool"].connection() as conn:
        # A deploy that cannot read the old checkpoint looks like a lost one.
        await run_endings.delete_checkpoint_thread(conn, r2["id"])
        await run_clarifications.reply_clarification(
            conn, agent_env["ctx"], r2["id"], option_id="option_1"
        )
        r2_resumed = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert r2_resumed is not None
    await runner(execution_context(agent_env, r2_resumed))
    async with agent_env["app_pool"].connection() as conn:
        d2_done = await runs_repo.get_run_detail(conn, agent_env["ctx"], r2["id"])
        assert d2_done["status"] == "completed"
        assert d2_done["answer"]["interpretation"] == "Mercury (planet)"
    assert any("Mercury (planet)" in s for s in seen_interps)


async def test_non_interactive_run_covers_both_meanings_and_survives_a_failed_fetch(
    agent_env: dict[str, Any],
) -> None:
    wiki = FakeWikimedia(
        lookup_entries=[
            LookupEntry(
                requested_title="Mercury (planet)",
                page_id=401,
                title="Mercury (planet)",
                canonical_url="https://en.wikipedia.org/wiki/Mercury_(planet)",
                latest_rev_id=8001,
                length_bytes=2000,
            ),
            LookupEntry(
                requested_title="Mercury (element)",
                page_id=402,
                title="Mercury (element)",
                canonical_url="https://en.wikipedia.org/wiki/Mercury_(element)",
                latest_rev_id=8002,
                length_bytes=2000,
            ),
        ],
        search_candidates=[
            SearchCandidate(
                rank=1,
                page_id=401,
                title="Mercury (planet)",
                description="Planet",
                overview="Planet overview",
                is_disambiguation=False,
                latest_rev_id=8001,
                length_bytes=2000,
                url="https://en.wikipedia.org/wiki/Mercury_(planet)",
            ),
            SearchCandidate(
                rank=2,
                page_id=402,
                title="Mercury (element)",
                description="Element",
                overview="Element overview",
                is_disambiguation=False,
                latest_rev_id=8002,
                length_bytes=2000,
                url="https://en.wikipedia.org/wiki/Mercury_(element)",
            ),
        ],
        articles={
            401: make_article(
                401, "Mercury (planet)", 8001, "Mercury is the first planet from the Sun."
            ),
        },
        fail_page_ids={402},  # Article 402 fails; 401 is read at the same time and must be kept.
    )

    write_seen_dual = False

    def handler(stage: str, call_key: str, msgs: list[Any]) -> Any:
        nonlocal write_seen_dual
        if stage == "analyze" and call_key == "analyze:init":
            return {
                "question_type": "ambiguous_candidate",
                "ambiguity_suspected": True,
                "subject_term": "Mercury",
                "candidate_titles": ["Mercury (planet)", "Mercury (element)"],
                "first_query": "Mercury",
                "parts": [],
                "standalone_question": "",
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        if stage == "analyze" and call_key == "analyze:score":
            return {
                "context_resolves_it": False,
                "interpretations": [
                    {
                        "option_id": "planet",
                        "label": "Mercury (planet)",
                        "description": "Planet",
                        "page_id": 401,
                        "likelihood": 0.45,
                    },
                    {
                        "option_id": "element",
                        "label": "Mercury (element)",
                        "description": "Element",
                        "page_id": 402,
                        "likelihood": 0.40,
                    },
                ],
            }
        if stage == "decompose":
            assert "non_interactive_dual: True" in str(msgs[1].content)
            return {
                "sub_questions": [
                    {"sq_id": "sq1", "text": "Mercury (planet)", "queries": ["Mercury planet"]},
                    {"sq_id": "sq2", "text": "Mercury (element)", "queries": ["Mercury element"]},
                ]
            }
        if stage == "decide":
            if call_key == "decide:0":
                return {
                    "action": "search",
                    "query": "Mercury",
                    "page_ids": [],
                    "coverage": [],
                    "reason": "s",
                }
            if call_key == "decide:1":
                return {
                    "action": "fetch",
                    "query": "",
                    "page_ids": [401, 402],
                    "coverage": [],
                    "reason": "parallel fetch",
                }
            return {
                "action": "finish",
                "query": "",
                "page_ids": [],
                "coverage": [],
                "reason": "done",
            }
        if stage == "write":
            write_seen_dual = "non_interactive_dual: True" in str(msgs[1].content)
            return {
                "interpretation": "Mercury (planet) / Mercury (element)",
                "assumptions": ["Covered both meanings briefly."],
                "other_interpretations": ["Mercury (planet)", "Mercury (element)"],
                "sections": [
                    {
                        "heading": "Planet",
                        "claims": [
                            {
                                "sub_question_id": "sq1",
                                "text": "Mercury is the first planet from the Sun.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            }
                        ],
                    }
                ],
                "gaps": [],
                "summary": (
                    "Mercury is the first planet. The chemical element article failed to load."
                ),
                "topics": ["Mercury"],
            }
        if stage == "judge":
            return {
                "verdict": "pass",
                "claim_judgments": [{"claim_no": 1, "verdict": "supported", "note": "ok"}],
                "sub_question_coverage": [
                    {"sq_id": "sq1", "status": "covered"},
                    {"sq_id": "sq2", "status": "missing"},
                ],
                "missing_aspects": [],
                "suggested_queries": [],
                "summary": "ok",
            }
        raise AssertionError(f"Unexpected {stage}/{call_key}")

    runner = make_runner(agent_env, wiki=wiki, gateway=FakeGateway(handler))
    r = await submit_and_admit(
        agent_env["app_pool"],
        agent_env["ctx"],
        question="Tell me about Mercury",
        mode="detailed",
        interactive=False,
    )
    await runner(execution_context(agent_env, r))

    assert write_seen_dual is True
    async with agent_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, agent_env["ctx"], r["id"])
        assert detail["status"] == "completed_with_gaps"
        assert any(g["kind"] == "fetch_failed" for g in detail["answer"]["gaps"])
        rels = {a["page_id"]: set(a["relations"]) for a in detail["articles"]}
        assert "added" in rels[401]
        assert "failed" in rels[402]


@pytest.mark.parametrize("mode", ["fast", "detailed"])
async def test_ambiguous_question_without_candidate_titles_still_asks(
    agent_env: dict[str, Any], mode: str
) -> None:
    script = ScriptedModel(
        analyze=make_analysis(question_type="ambiguous_candidate", subject_term="Apple"),
        score=make_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, 0.4)),
    )
    detail = await run_question(
        agent_env,
        apple_wiki(),
        script,
        question="Tell me about Apple",
        mode=mode,
        interactive=True,
    )
    assert detail["status"] == "awaiting_clarification"
    labels = [o["label"] for o in detail["clarification"]["options"]["items"]]
    assert labels == ["Apple Inc.", "Apple (fruit)"]


async def test_clear_winner_answer_states_the_assumption_and_the_other_meaning(
    agent_env: dict[str, Any],
) -> None:
    script = ScriptedModel(
        analyze=make_analysis(
            ambiguity_suspected=True, subject_term="Apple", candidate_titles=["Apple Inc."]
        ),
        score=make_meanings(("Apple Inc.", 1, 0.95)),  # the model forgot the fruit
        write=make_answer(("Apple Inc. was founded in 1976.", "E1")),  # and so did the writer
    )
    detail = await run_question(
        agent_env, apple_wiki(), script, question="Tell me about Apple", mode="fast"
    )
    assert detail["status"] == "completed"
    assert detail["answer"]["assumptions"] == ["Assumed you meant Apple Inc."]
    assert detail["answer"]["other_interpretations"] == ["Apple (About Apple)"]


async def test_no_clear_winner_reads_both_meanings_in_fast_mode(agent_env: dict[str, Any]) -> None:
    wiki = apple_wiki()
    script = ScriptedModel(
        analyze=make_analysis(
            ambiguity_suspected=True, subject_term="Apple", candidate_titles=["Apple Inc."]
        ),
        score=make_meanings(("Apple Inc.", 1, 0.5), ("Apple (fruit)", 2, 0.4)),
        write=make_answer(("Apple Inc. was founded in 1976.", "E1")),
    )
    await run_question(agent_env, wiki, script, question="Tell me about Apple", mode="fast")
    assert sorted(wiki.fetch_calls) == [1, 2]
    assert "technology company" in script.prompts["write"][0]
    assert "edible fruit" in script.prompts["write"][0]


async def test_clarified_meaning_decides_what_is_searched_read_and_retrieved(
    agent_env: dict[str, Any],
) -> None:
    wiki = apple_wiki()
    script = ScriptedModel(
        analyze=make_analysis(
            ambiguity_suspected=True, subject_term="Apple", first_query="Apple Inc. history"
        ),
        score=make_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, 0.4)),
        write=make_answer(("An apple is an edible fruit.", "E1")),
    )
    paused = await run_question(
        agent_env,
        wiki,
        script,
        question="Where does Apple come from?",
        mode="fast",
        interactive=True,
    )
    async with agent_env["app_pool"].connection() as conn:
        await run_clarifications.reply_clarification(
            conn, agent_env["ctx"], paused["run_id"], option_id="option_2"
        )
        row = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert row is not None
    runner = make_runner(
        agent_env,
        wiki=wiki,
        gateway=FakeGateway(script),
    )
    await runner(execution_context(agent_env, row))

    assert wiki.search_calls == ["Apple (fruit)"]
    assert 2 in wiki.fetch_calls
    queries = [
        e["payload"]["query"]
        for e in await load_events(agent_env, row["id"])
        if e["event_type"] == "retrieval.completed"
    ]
    assert queries == ["Where does Apple come from? Apple (fruit)"]


async def test_answered_clarification_survives_a_crash_before_the_resume(
    agent_env: dict[str, Any],
) -> None:
    wiki = apple_wiki()
    script = ScriptedModel(
        analyze=make_analysis(ambiguity_suspected=True, subject_term="Apple"),
        score=make_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, 0.4)),
        write=make_answer(("An apple is an edible fruit.", "E1")),
    )
    paused = await run_question(
        agent_env, wiki, script, question="Tell me about Apple", mode="fast", interactive=True
    )
    async with agent_env["app_pool"].connection() as conn:
        await run_clarifications.reply_clarification(
            conn, agent_env["ctx"], paused["run_id"], option_id="option_2"
        )
        # The first worker takes the run and dies before it touches the checkpoint.
        await run_queue.admit_next_run(conn, worker_id="w-dead")
        await run_queue.requeue_run_on_drain(conn, run_id=paused["run_id"], worker_id="w-dead")
        row = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert row is not None and row["previous_queued_reason"] == "resume_drain"
    runner = make_runner(
        agent_env,
        wiki=wiki,
        gateway=FakeGateway(script),
    )
    await runner(execution_context(agent_env, row))
    detail = await load_detail(agent_env, row["id"])
    assert detail["status"] == "completed"
    assert detail["answer"]["interpretation"] == "Apple (fruit)"


@pytest.mark.parametrize("interactive", [False, True])
async def test_second_compared_subject_is_not_a_meaning_of_the_ambiguous_one(
    agent_env: dict[str, Any], interactive: bool
) -> None:
    microsoft = make_page(3, "Microsoft", "Microsoft is a technology company founded in 1975.")
    wiki = FakeWikimedia(
        search_candidates=[COMPANY[0]],
        lookup_entries=[COMPANY[1], FRUIT[1], microsoft[1]],
        articles={1: COMPANY[2], 2: FRUIT[2], 3: microsoft[2]},
    )
    fruit_likelihood = 0.4 if interactive else 0.1
    script = ScriptedModel(
        analyze=make_analysis(
            question_type="comparison",
            ambiguity_suspected=True,
            subject_term="Apple",
            candidate_titles=["Apple Inc.", "Microsoft"],
        ),
        score=make_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, fruit_likelihood)),
        write=make_answer(("Apple Inc. was founded in 1976.", "E1")),
    )
    detail = await run_question(
        agent_env,
        wiki,
        script,
        question="Compare Apple and Microsoft",
        mode="fast",
        interactive=interactive,
    )
    if interactive:
        labels = [o["label"] for o in detail["clarification"]["options"]["items"]]
        assert labels == ["Apple Inc.", "Apple (fruit)"]
        async with agent_env["app_pool"].connection() as conn:
            await run_clarifications.reply_clarification(
                conn, agent_env["ctx"], detail["run_id"], option_id="option_1"
            )
            row = await run_queue.admit_next_run(conn, worker_id="w-test")
            await conn.commit()
        assert row is not None
        await make_runner(
            agent_env,
            wiki=wiki,
            gateway=FakeGateway(script),
        )(execution_context(agent_env, row))
    else:
        assert detail["answer"]["other_interpretations"] == ["Apple (fruit)"]
    queries = [
        e["payload"]["query"]
        for e in await load_events(agent_env, detail["run_id"])
        if e["event_type"] == "retrieval.completed"
    ]
    assert queries[1:] == ["Apple Inc.", "Microsoft"]


@pytest.mark.parametrize("bare_term_is_named", [False, True])
async def test_comparison_reads_the_named_articles_and_not_the_bare_term(
    agent_env: dict[str, Any], bare_term_is_named: bool
) -> None:
    microsoft = make_page(3, "Microsoft", "Microsoft is a technology company founded in 1975.")
    google = make_page(4, "Google", "Google is a technology company founded in 1998.")
    # The lookup drops the second spelling of a repeated title.
    bare_term = "apple" if bare_term_is_named else "Apple"
    fruit_entry = replace(FRUIT[1], requested_title=bare_term)
    wiki = FakeWikimedia(
        search_candidates=[COMPANY[0]],
        lookup_entries=[COMPANY[1], fruit_entry, microsoft[1], google[1]],
        articles={1: COMPANY[2], 2: FRUIT[2], 3: microsoft[2], 4: google[2]},
    )
    apple = "Apple" if bare_term_is_named else "Apple Inc."
    script = ScriptedModel(
        analyze=make_analysis(
            question_type="comparison",
            ambiguity_suspected=True,
            subject_term=bare_term,
            candidate_titles=[apple, "Microsoft", "Google"],
        ),
        score=make_meanings((apple, 2 if bare_term_is_named else 1, 1.0), resolved=True),
        write=make_answer(("Google is a technology company founded in 1998.", "E1")),
    )
    await run_question(
        agent_env, wiki, script, question="Compare Apple, Microsoft and Google", mode="fast"
    )
    assert sorted(wiki.fetch_calls) == ([2, 3, 4] if bare_term_is_named else [1, 3, 4])


async def test_nothing_is_assumed_when_the_model_scores_no_meaning(
    agent_env: dict[str, Any],
) -> None:
    script = ScriptedModel(
        analyze=make_analysis(
            ambiguity_suspected=True, subject_term="Apple", candidate_titles=["Apple Inc."]
        ),
        score=make_meanings(("Apple Inc.", 1, 0.0), ("Apple (fruit)", 2, 0.0)),
        write=make_answer(("Apple Inc. was founded in 1976.", "E1")),
    )
    detail = await run_question(
        agent_env, apple_wiki(), script, question="Tell me about Apple", mode="fast"
    )
    assert detail["answer"]["assumptions"] == []
