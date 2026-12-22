"""Fast mode: what is read, one draft and its checks."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

import pytest
from evals.fakes import (
    FakeGateway,
    FakeWikimedia,
    ScriptedModel,
    cite_by_title,
    make_analysis,
    make_answer,
    make_article,
    make_decision,
    make_meanings,
    make_page,
    make_runner,
    make_verdict,
)
from typer.testing import CliRunner

from tests.integration.agent_helpers import (
    GO,
    WRITTEN,
    execution_context,
    go_wiki,
    load_detail,
    load_events,
    run_question,
    submit_and_admit,
)
from wikiwoowoo.cli.main import app as cli_app
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.db.repos import run_queue
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.llm.errors import InvalidModelOutputError
from wikiwoowoo.sources.wikimedia import SearchCandidate

pytestmark = pytest.mark.integration


async def test_fast_answer_survives_the_purge_of_its_article(agent_env: dict[str, Any]) -> None:
    wiki = FakeWikimedia(
        search_candidates=[
            SearchCandidate(
                rank=1,
                page_id=101,
                title="Python",
                description="Programming language",
                overview="Python is a high-level programming language created in 1991.",
                is_disambiguation=False,
                latest_rev_id=5001,
                length_bytes=4000,
                url="https://en.wikipedia.org/wiki/Python",
            )
        ],
        articles={
            101: make_article(
                101, "Python", 5001, "Python was created in 1991 by Guido van Rossum."
            )
        },
    )

    def handler(stage: str, call_key: str, _msgs: list[Any]) -> Any:
        if stage == "analyze":
            return {
                "question_type": "simple",
                "ambiguity_suspected": False,
                "subject_term": "Python",
                "candidate_titles": [],
                "first_query": "Python programming language",
                "parts": [],
                "standalone_question": "",
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        if stage == "write":
            return {
                "interpretation": "",
                "assumptions": [],
                "other_interpretations": [],
                "sections": [
                    {
                        "heading": "Origin",
                        "claims": [
                            {
                                "sub_question_id": "",
                                "text": "Python was created in 1991 by Guido van Rossum.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            }
                        ],
                    }
                ],
                "gaps": [],
                "summary": "Python was created in 1991. Guido van Rossum designed it.",
                "topics": ["Python", "Programming Languages"],
            }
        raise AssertionError(f"Unexpected call {stage}/{call_key}")

    runner = make_runner(agent_env, wiki=wiki, gateway=FakeGateway(handler))
    run_row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Who created Python?", mode="fast"
    )
    await runner(execution_context(agent_env, run_row))

    async with agent_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, agent_env["ctx"], run_row["id"])
        assert detail["status"] == "completed"
        assert detail["end_reason"] == "answered"
        assert detail["answer"] is not None
        assert len(detail["answer"]["citations"]) == 1
        assert "oldid=5001" in detail["answer"]["citations"][0]["permalink"]
        assert "#History" in detail["answer"]["citations"][0]["url"]

        tcur = await conn.execute(
            "SELECT count(*)::int AS cnt FROM run_topics WHERE run_id = %s",
            (run_row["id"],),
        )
        assert (await tcur.fetchone())["cnt"] == 2

        purged = CliRunner().invoke(
            cli_app, ["article", "purge", "101", "--yes", "--db-url", agent_env["db_url"]]
        )
        assert purged.exit_code == 0, purged.output

        detail_after = await runs_repo.get_run_detail(conn, agent_env["ctx"], run_row["id"])
        assert detail_after["answer"]["citations"][0]["passage_text"] != ""
        ecur = await conn.execute(
            "SELECT count(*)::int AS cnt FROM run_evidence WHERE run_id = %s",
            (run_row["id"],),
        )
        assert (await ecur.fetchone())["cnt"] == 1
        art_status = await collection_repo.get_article_status(conn, 101)
        assert art_status is not None and art_status.status == "purged"


async def test_fast_comparison_reads_and_retrieves_both_sides(agent_env: dict[str, Any]) -> None:
    k2 = make_page(11, "K2", "K2 is 8,611 metres tall.")
    everest = make_page(12, "Mount Everest", "Mount Everest is 8,849 metres tall.")
    noise = [make_page(20 + i, f"K2 film {i}", f"K2 film {i} is a movie.") for i in range(4)]
    wiki = FakeWikimedia(
        search_candidates=[k2[0], *(n[0] for n in noise)],  # the search never finds Everest
        lookup_entries=[k2[1], everest[1]],
        articles={11: k2[2], 12: everest[2]} | {20 + i: n[2] for i, n in enumerate(noise)},
    )
    script = ScriptedModel(
        analyze=make_analysis(
            question_type="comparison",
            subject_term="K2",
            candidate_titles=["K2", "Mount Everest"],
            first_query="K2 height",
        ),
        write=cite_by_title(("K2 is 8,611 metres tall.", "K2")),
    )
    detail = await run_question(
        agent_env, wiki, script, question="How much taller is Mount Everest than K2?", mode="fast"
    )
    assert sorted(wiki.fetch_calls) == [11, 12, 20]  # the last place belongs to the search
    assert "8,849 metres" in script.prompts["write"][0]
    assert "8,611 metres" in script.prompts["write"][0]
    assert detail["budget"]["searches_used"] == 1
    queries = [
        e["payload"]["query"]
        for e in await load_events(agent_env, detail["run_id"])
        if e["event_type"] == "retrieval.completed"
    ]
    assert queries[1:] == ["K2", "Mount Everest"]  # neither side can crowd out the other


async def test_compared_subject_without_a_lookup_is_read_from_the_search(
    agent_env: dict[str, Any],
) -> None:
    lhotse = make_page(13, "Lhotse", "Lhotse is 8,516 metres tall.")
    wiki = _heights_wiki(
        search_candidates=[_K2[0], lhotse[0]],
        articles={11: _K2[2], 12: _EVEREST[2], 13: lhotse[2]},
    )
    script = ScriptedModel(
        analyze=make_analysis(
            question_type="comparison",
            candidate_titles=["K2", "Mount Everest", "Lhotse (mountain)"],
        ),
        write=cite_by_title(("Lhotse is 8,516 metres tall.", "Lhotse")),
    )
    question = "How tall are K2, Mount Everest and Lhotse?"
    detail = await run_question(agent_env, wiki, script, question=question, mode="fast")
    assert sorted(wiki.fetch_calls) == [11, 12, 13]
    assert [c["title"] for c in detail["answer"]["citations"]] == ["Lhotse"]


async def test_third_meaning_is_not_read_when_the_top_two_are_answered(
    agent_env: dict[str, Any],
) -> None:
    pages = [make_page(n, f"Mercury {n}", f"Mercury {n} is a thing.") for n in (1, 2, 3)]
    wiki = FakeWikimedia(
        search_candidates=[pages[2][0], pages[0][0]],
        lookup_entries=[p[1] for p in pages],
        articles={p[0].page_id: p[2] for p in pages},
    )
    script = ScriptedModel(
        analyze=make_analysis(
            ambiguity_suspected=True,
            subject_term="Mercury 1",
            candidate_titles=["Mercury 2", "Mercury 3"],
        ),
        score=make_meanings(("Mercury 1", 1, 0.4), ("Mercury 2", 2, 0.35), ("Mercury 3", 3, 0.25)),
        write=cite_by_title(("Mercury 1 is a thing.", "Mercury 1")),
    )
    await run_question(agent_env, wiki, script, question="Tell me about Mercury", mode="fast")
    assert sorted(wiki.fetch_calls) == [1, 2]


async def test_out_of_scope_question_is_never_researched(agent_env: dict[str, Any]) -> None:
    wiki = go_wiki()
    script = ScriptedModel(
        analyze=make_analysis(out_of_scope=True, out_of_scope_reason="live price"),
        judge=make_verdict("revise", sub_question_coverage=[{"sq_id": "sq1", "status": "missing"}]),
        decide=[make_decision("search", query="bitcoin"), make_decision("finish")],
        write=make_answer(),
    )
    detail = await run_question(
        agent_env, wiki, script, question="Bitcoin price now?", mode="detailed"
    )
    assert wiki.search_calls == []
    assert detail["status"] == "completed_with_gaps"


async def test_first_draft_is_kept_when_the_writer_retry_fails(agent_env: dict[str, Any]) -> None:
    script = ScriptedModel(
        analyze=make_analysis(),
        write=[
            make_answer(WRITTEN[0], ("Uncited claim.", "")),
            InvalidModelOutputError("cut off twice"),
        ],
    )
    detail = await run_question(
        agent_env, go_wiki(), script, question="Who designed Go?", mode="fast"
    )
    assert detail["status"] == "completed_with_gaps"
    texts = [c["text"] for s in detail["answer"]["sections"] for c in s["claims"]]
    assert texts == ["Go was designed at Google."]


_K2 = make_page(11, "K2", "K2 is 8,611 metres tall.")
_EVEREST = make_page(12, "Mount Everest", "Mount Everest is 8,849 metres tall.")
_HEIGHTS = "How tall are K2 and Mount Everest?"
_EVEREST_GAP = {
    "sub_question_id": "",
    "kind": "no_evidence",
    "detail": "Mount Everest: the passages do not give its height.",
}
_HALF_ANSWER = cite_by_title(("K2 is 8,611 metres tall.", "K2"), gaps=[_EVEREST_GAP])
_FULL_ANSWER = cite_by_title(
    ("Mount Everest is 8,849 metres tall.", "Mount Everest"), ("K2 is 8,611 metres tall.", "K2")
)


def _heights_wiki(**over: Any) -> FakeWikimedia:
    """The first search finds K2 only; searching for "Mount Everest" finds Everest too."""
    script: dict[str, Any] = {
        "search_candidates": [_K2[0]],
        "results": {"Mount Everest": [_K2[0], _EVEREST[0]]},
        "lookup_entries": [_K2[1], _EVEREST[1]],
        "articles": {11: _K2[2], 12: _EVEREST[2]},
    }
    return FakeWikimedia(**(script | over))


async def test_unsupported_summary_sentence_costs_no_second_draft(
    agent_env: dict[str, Any],
) -> None:
    summary = "K2 is 8,611 metres tall. It was first climbed by Lino Lacedelli."
    script = ScriptedModel(
        analyze=make_analysis(),
        write=cite_by_title(("K2 is 8,611 metres tall.", "K2"), summary=summary),
    )
    detail = await run_question(
        agent_env, _heights_wiki(), script, question="How tall is K2?", mode="fast"
    )
    assert len(script.prompts["write"]) == 1
    assert detail["answer"]["summary"] == "K2 is 8,611 metres tall."


async def test_fast_mode_makes_two_model_calls_and_reports_what_is_missing(
    agent_env: dict[str, Any],
) -> None:
    wiki = _heights_wiki()
    script = ScriptedModel(analyze=make_analysis(), write=_HALF_ANSWER)
    detail = await run_question(agent_env, wiki, script, question=_HEIGHTS, mode="fast")
    assert {stage: len(p) for stage, p in script.prompts.items()} == {"analyze": 1, "write": 1}
    assert wiki.search_calls == ["first query"]
    assert wiki.fetch_calls == [11]
    assert detail["status"] == "completed_with_gaps"
    assert [g["detail"] for g in detail["answer"]["gaps"]] == [_EVEREST_GAP["detail"]]


async def test_named_articles_are_read_also_when_the_search_misses_them(
    agent_env: dict[str, Any],
) -> None:
    films = [make_page(30 + i, f"K2 film {i}", f"K2 film {i} is a movie.") for i in range(4)]
    wiki = _heights_wiki(
        search_candidates=[f[0] for f in films],
        articles={11: _K2[2], 12: _EVEREST[2]} | {f[0].page_id: f[2] for f in films},
    )
    script = ScriptedModel(
        analyze=make_analysis(candidate_titles=["Mount Everest", "K2", "K2 film 3"]),
        write=cite_by_title(("Mount Everest is 8,849 metres tall.", "Mount Everest")),
    )
    detail = await run_question(agent_env, wiki, script, question=_HEIGHTS, mode="fast")
    assert wiki.lookup_calls == [["Mount Everest", "K2"]]
    assert sorted(wiki.fetch_calls) == [11, 12, 30]  # the last place belongs to the search
    assert "8,849 metres" in script.prompts["write"][0]
    assert detail["budget"]["fetches_used"] == 3


async def test_passages_are_also_looked_up_with_the_search_query(agent_env: dict[str, Any]) -> None:
    script = ScriptedModel(
        analyze=make_analysis(first_query="K2 height"),
        write=cite_by_title(("K2 is 8,611 metres tall.", "K2")),
    )
    question = "How far up is the savage mountain?"
    detail = await run_question(agent_env, _heights_wiki(), script, question=question, mode="fast")
    events = await load_events(agent_env, detail["run_id"])
    queries = [e["payload"]["query"] for e in events if e["event_type"] == "retrieval.completed"]
    assert queries == [question, "K2 height"]


async def test_a_title_the_model_made_up_leaves_its_place_to_the_search(
    agent_env: dict[str, Any],
) -> None:
    wiki = _heights_wiki(search_candidates=[_K2[0], _EVEREST[0]], lookup_entries=[])
    script = ScriptedModel(
        analyze=make_analysis(candidate_titles=["Heights of the Himalaya"]), write=_FULL_ANSWER
    )
    detail = await run_question(agent_env, wiki, script, question=_HEIGHTS, mode="fast")
    assert sorted(wiki.fetch_calls) == [11, 12]
    assert detail["status"] == "completed"


@pytest.mark.parametrize(
    "question",
    ["How tall is Mount Everest?", "Mount Everest height in metres?", "Mount Everest"],
)
async def test_empty_search_is_tried_again_with_the_bare_subject(
    agent_env: dict[str, Any], question: str
) -> None:
    wiki = _heights_wiki(search_candidates=[])
    script = ScriptedModel(
        analyze=make_analysis(subject_term="Mount Everest"),
        write=cite_by_title(("Mount Everest is 8,849 metres tall.", "Mount Everest")),
    )
    await run_question(agent_env, wiki, script, question=question, mode="fast")
    assert wiki.search_calls == ["first query", "Mount Everest"]
    assert 12 in wiki.fetch_calls
    assert len(script.prompts["analyze"]) == 1


async def test_a_question_cut_short_is_not_searched(agent_env: dict[str, Any]) -> None:
    wiki = _heights_wiki(search_candidates=[])
    script = ScriptedModel(analyze=make_analysis(), write=make_answer())
    question = "How tall is the mountain that Hillary and Tenzing were the first to climb?"
    await run_question(agent_env, wiki, script, question=question, mode="fast")
    assert wiki.search_calls == ["first query"]


async def test_another_article_is_read_in_place_of_a_disambiguation_page(
    agent_env: dict[str, Any],
) -> None:
    several = replace(_EVEREST[1], page_id=40, title="Everest", requested_title="Everest")
    wiki = _heights_wiki(lookup_entries=[replace(several, is_disambiguation=True)])
    script = ScriptedModel(
        analyze=make_analysis(candidate_titles=["Everest"]),
        write=cite_by_title(("K2 is 8,611 metres tall.", "K2")),
    )
    await run_question(agent_env, wiki, script, question="How tall is K2?", mode="fast")
    assert wiki.fetch_calls == [11]


async def test_crash_while_writing_does_not_repeat_searches_lookups_or_fetches(
    agent_env: dict[str, Any],
) -> None:
    wiki = _heights_wiki()
    script = ScriptedModel(
        analyze=make_analysis(candidate_titles=["Mount Everest"]),
        write=[ValueError("worker died"), _FULL_ANSWER],
    )
    runner = make_runner(
        agent_env,
        wiki=wiki,
        gateway=FakeGateway(script),
    )
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question=_HEIGHTS, mode="fast", interactive=False
    )
    with pytest.raises(ValueError, match="worker died"):
        await runner(execution_context(agent_env, row))
    async with agent_env["app_pool"].connection() as conn:
        await run_queue.requeue_run_on_drain(conn, run_id=row["id"], worker_id="w-test")
        again = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert again is not None
    await runner(execution_context(agent_env, again))
    detail = await load_detail(agent_env, row["id"])
    assert detail["status"] == "completed"
    assert wiki.search_calls == ["first query"]
    assert wiki.lookup_calls == [["Mount Everest"]]
    assert sorted(wiki.fetch_calls) == [11, 12]


async def test_uncited_fact_is_dropped_even_if_the_writer_calls_it_immaterial(
    agent_env: dict[str, Any],
) -> None:
    answer = make_answer(("Go was designed at Google.", "E1"), ("Go was released in 1995.", ""))
    answer["sections"][0]["claims"][1]["material"] = False
    answer["summary"] = "Go was designed at Google. It was released in 1995."
    script = ScriptedModel(analyze=make_analysis(), write=answer)
    detail = await run_question(
        agent_env, go_wiki(), script, question="Who designed Go?", mode="fast"
    )
    texts = [c["text"] for s in detail["answer"]["sections"] for c in s["claims"]]
    assert texts == ["Go was designed at Google."]
    assert detail["answer"]["summary"] == "Go was designed at Google."


@pytest.mark.parametrize(
    ("parts", "expected"),
    [(["Height of K2", "Height of Mount Everest"], None), ([], ["first query"])],
)
async def test_long_question_is_looked_up_with_short_queries(
    agent_env: dict[str, Any], parts: list[str], expected: list[str] | None
) -> None:
    question = "Please check this text.\n\n" + "K2 and Mount Everest are mountains. " * 30
    script = ScriptedModel(
        analyze=make_analysis(parts=parts), write=cite_by_title(("K2 is 8,611 metres tall.", "K2"))
    )
    detail = await run_question(agent_env, _heights_wiki(), script, question=question, mode="fast")
    events = await load_events(agent_env, detail["run_id"])
    queries = [e["payload"]["query"] for e in events if e["event_type"] == "retrieval.completed"]
    assert queries == (expected or parts)
    assert any(e["headline"] == "Split into 2 parts" for e in events) is bool(parts)
    assert "Split into parts: True" in script.prompts["analyze"][0]


async def test_cited_article_has_its_picture_also_when_it_was_stored_without_one(
    agent_env: dict[str, Any],
) -> None:
    picture = {"url": "https://upload.wikimedia.org/go.png", "width": 250, "height": 93}
    hit, _, article = GO
    script = ScriptedModel(analyze=make_analysis(), write=make_answer(WRITTEN[0]))
    for known, fetches in ((None, 1), (picture, 0)):
        wiki = FakeWikimedia(
            search_candidates=[replace(hit, picture=known)], articles={501: article}
        )
        detail = await run_question(agent_env, wiki, script, question="Who made Go?", mode="fast")
        assert [c["picture"] for c in detail["answer"]["citations"]] == [known]
        assert len(wiki.fetch_calls) == fetches


_FOLLOW_UP = "And who designed it?"
_REWRITTEN = "Who designed the Go programming language?"


def _go_script(rewritten: str = "", **over: Any) -> ScriptedModel:
    replies = {
        "analyze": make_analysis(standalone_question=rewritten),
        "write": make_answer(WRITTEN[0], summary="Google designed Go."),
    }
    return ScriptedModel(**(replies | over))


async def test_follow_up_is_rewritten_once_from_the_chat_also_after_a_crash(
    agent_env: dict[str, Any],
) -> None:
    first_script = _go_script("Something the model made up")
    first = await run_question(
        agent_env, go_wiki(), first_script, question="What is Go?", mode="fast"
    )
    assert "earlier_answer" not in first_script.prompts["analyze"][0]
    assert "Question: What is Go?" in first_script.prompts["write"][0]

    script = _go_script(_REWRITTEN, write=[ValueError("worker died"), make_answer(WRITTEN[0])])
    runner = make_runner(
        agent_env,
        wiki=go_wiki(),
        gateway=FakeGateway(script),
    )
    row = await submit_and_admit(
        agent_env["app_pool"],
        agent_env["ctx"],
        question=_FOLLOW_UP,
        mode="fast",
        chat_id=first["chat_id"],
    )
    with pytest.raises(ValueError, match="worker died"):
        await runner(execution_context(agent_env, row))
    async with agent_env["app_pool"].connection() as conn:
        await run_queue.requeue_run_on_drain(conn, run_id=row["id"], worker_id="w-test")
        again = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert again is not None
    await runner(execution_context(agent_env, again))

    [analyze] = script.prompts["analyze"]
    assert "Question: What is Go?\nAnswer: Go was designed at Google." in analyze
    assert analyze.endswith(f"Question: {_FOLLOW_UP}")
    for prompt in script.prompts["write"]:
        assert _REWRITTEN in prompt
        assert _FOLLOW_UP not in prompt
        assert "earlier_answer" not in prompt
    detail = await load_detail(agent_env, row["id"])
    assert (detail["status"], detail["question"]) == ("completed", _FOLLOW_UP)
    headlines = [e["headline"] for e in await load_events(agent_env, row["id"])]
    assert headlines.count(f"Understood as: {_REWRITTEN}") == 1


async def test_follow_up_about_the_gaps_sees_them_and_researches_them(
    agent_env: dict[str, Any],
) -> None:
    first = await run_question(
        agent_env,
        go_wiki(),
        _go_script(write=make_answer(WRITTEN[0], gaps=[_EVEREST_GAP])),
        question="Who designed Go and how high is Everest?",
        mode="fast",
    )
    assert first["status"] == "completed_with_gaps"

    script = _go_script("How high is Mount Everest?")
    await run_question(
        agent_env,
        _heights_wiki(),
        script,
        question="let us address the gaps and the limitations as well?",
        mode="fast",
        chat_id=first["chat_id"],
    )
    [analyze] = script.prompts["analyze"]
    assert f"\nGaps and limitations:\n- {_EVEREST_GAP['detail']}\n</earlier_answer>" in analyze
    assert "Question: How high is Mount Everest?" in script.prompts["write"][0]


async def test_history_stays_in_its_chat_and_shortens_older_answers(
    agent_env: dict[str, Any],
) -> None:
    chat_id = None
    for n in range(1, 4):
        detail = await run_question(
            agent_env, go_wiki(), _go_script(), question=f"Go {n}?", mode="fast", chat_id=chat_id
        )
        chat_id = detail["chat_id"]

    script = _go_script()
    await run_question(
        agent_env, go_wiki(), script, question=_FOLLOW_UP, mode="fast", chat_id=chat_id
    )
    turns = [
        "Question: Go 1?\nAnswer: Google designed Go.\n",
        "Question: Go 2?\nAnswer: Go was designed at Google.\n",
        "Question: Go 3?\nAnswer: Go was designed at Google.\n",
    ]
    places = [script.prompts["analyze"][0].find(turn) for turn in turns]
    assert -1 not in places
    assert places == sorted(places)

    # A long text is researched as it was pasted.
    long_question = "Is this right? " + "Go was designed at Google. " * 20
    long_script = _go_script("Is it right?")
    await run_question(
        agent_env, go_wiki(), long_script, question=long_question, mode="fast", chat_id=chat_id
    )
    assert "earlier_answer" not in long_script.prompts["analyze"][0]
    assert long_question.strip() in long_script.prompts["write"][0]

    other_id = uuid.uuid4()
    async with agent_env["app_pool"].connection() as conn:
        await conn.execute(
            "INSERT INTO users (id, email, password_hash, status) "
            "VALUES (%s, 'other@example.com', 'hash', 'active')",
            (other_id,),
        )
    other_user = agent_env | {"ctx": replace(agent_env["ctx"], user_id=other_id)}
    for env in (agent_env, other_user):
        new_chat = _go_script()
        await run_question(env, go_wiki(), new_chat, question=_FOLLOW_UP, mode="fast")
        assert "earlier_answer" not in new_chat.prompts["analyze"][0]
