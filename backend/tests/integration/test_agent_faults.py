"""The research graph when a search, a fetch, a model call or the worker fails."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import psycopg
import pytest
from evals.fakes import (
    FakeEmbeddings,
    FakeGateway,
    FakeWikimedia,
    ScriptedModel,
    cite_by_title,
    make_analysis,
    make_answer,
    make_article,
    make_meanings,
    make_page,
    make_runner,
    scripted_provider_gateway,
)
from langchain_core.exceptions import ModelAuthenticationError
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from tests.integration.agent_helpers import (
    GO,
    apple_wiki,
    execution_context,
    go_wiki,
    load_detail,
    load_events,
    run_question,
    submit_and_admit,
)
from wikiwoowoo.agent.fetch_tool import fetch_article
from wikiwoowoo.agent.schemas import (
    AnalyzeInitialOutput,
)
from wikiwoowoo.db.repos import run_clarifications, run_queue
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.sources.wiki_http import WikimediaError
from wikiwoowoo.sources.wikimedia import SearchCandidate, SearchResult

pytestmark = pytest.mark.integration


async def test_resumed_run_does_not_search_again(agent_env: dict[str, Any]) -> None:
    wiki = FakeWikimedia(
        search_candidates=[
            SearchCandidate(
                rank=1,
                page_id=501,
                title="Go",
                description="Language",
                overview="Go was designed at Google in 2009.",
                is_disambiguation=False,
                latest_rev_id=9001,
                length_bytes=2000,
                url="https://en.wikipedia.org/wiki/Go",
            )
        ],
        articles={
            501: make_article(
                501, "Go", 9001, "Go is a programming language designed at Google in 2009."
            )
        },
    )
    crashed_once = False

    def handler(stage: str, call_key: str, _msgs: list[Any]) -> Any:
        nonlocal crashed_once
        if stage == "analyze":
            return {
                "question_type": "simple",
                "ambiguity_suspected": False,
                "subject_term": "Go",
                "candidate_titles": [],
                "first_query": "Go",
                "parts": [],
                "standalone_question": "",
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        if stage == "decompose":
            return {
                "sub_questions": [{"sq_id": "sq1", "text": "Who designed Go?", "queries": ["Go"]}]
            }
        if stage == "decide":
            if call_key == "decide:0":
                return {
                    "action": "search",
                    "query": "Go",
                    "page_ids": [],
                    "coverage": [],
                    "reason": "s",
                }
            if call_key == "decide:1" and not crashed_once:
                crashed_once = True
                raise RuntimeError("Simulated SIGKILL mid-run")
            if call_key == "decide:1":
                return {
                    "action": "fetch",
                    "query": "",
                    "page_ids": [501],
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
                "interpretation": "",
                "assumptions": [],
                "other_interpretations": [],
                "sections": [
                    {
                        "heading": "Go",
                        "claims": [
                            {
                                "sub_question_id": "sq1",
                                "text": "Go was designed at Google in 2009.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            }
                        ],
                    }
                ],
                "gaps": [],
                "summary": "Go was designed at Google. It appeared in 2009.",
                "topics": ["Go"],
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

    gw = FakeGateway(handler)
    runner1 = make_runner(agent_env, wiki=wiki, gateway=gw)
    r = await submit_and_admit(
        agent_env["app_pool"],
        agent_env["ctx"],
        question="Who designed Go?",
        mode="detailed",
        worker_id="w1",
    )
    with pytest.raises(RuntimeError, match="SIGKILL"):
        await runner1(execution_context(agent_env, r, worker_id="w1"))
    assert len(wiki.search_calls) == 1

    # A new worker takes the run over.
    async with agent_env["app_pool"].connection() as conn:
        await run_queue.requeue_run_on_drain(conn, run_id=r["id"], worker_id="w1")
        r_resumed = await run_queue.admit_next_run(conn, worker_id="w2")
        await conn.commit()
    assert r_resumed is not None and r_resumed["previous_queued_reason"] == "resume_drain"

    runner2 = make_runner(agent_env, wiki=wiki, gateway=gw)
    await runner2(execution_context(agent_env, r_resumed, worker_id="w2"))

    assert len(wiki.search_calls) == 1
    async with agent_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, agent_env["ctx"], r["id"])
        assert detail["status"] == "completed"
        assert detail["budget"]["searches_used"] == 1


async def test_fetch_refuses_disambiguation_and_unlisted_articles(
    agent_env: dict[str, Any],
) -> None:
    wiki = FakeWikimedia(
        articles={
            n: make_article(n, f"Page {n}", n, "Some text about the page.") for n in (601, 602)
        }
    )

    def no_llm(stage: str, call_key: str, _msgs: list[Any]) -> Any:
        raise AssertionError(f"Unexpected {stage}/{call_key}")

    deps = make_runner(agent_env, wiki=wiki, gateway=FakeGateway(no_llm))._deps
    run = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Tell me about Mercury", mode="fast"
    )
    candidates = [
        {
            "page_id": 601,
            "title": "Mercury",
            "url": "https://en.wikipedia.org/wiki/Mercury",
            "latest_rev_id": 601,
            "length_bytes": 100,
            "is_disambiguation": True,
        }
    ]
    listed = await fetch_article(deps, run_id=run["id"], page_id=601, candidates=candidates)
    assert (listed["status"], listed["reason"]) == ("skipped", "disambiguation")
    unlisted = await fetch_article(deps, run_id=run["id"], page_id=602, candidates=candidates)
    assert (unlisted["status"], unlisted["reason"]) == ("skipped", "not_in_candidates")
    assert wiki.fetch_calls == []
    async with agent_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, agent_env["ctx"], run["id"])
    assert detail["budget"]["fetches_used"] == 0


async def test_failed_fetch_is_a_headline(agent_env: dict[str, Any]) -> None:
    other = make_page(502, "Rust", "Rust is a programming language.")
    wiki = go_wiki(
        search_candidates=[GO[0], other[0]],
        articles={501: GO[2], 502: other[2]},
        fail_page_ids={502},
    )
    script = ScriptedModel(analyze=make_analysis(), write=make_answer())
    detail = await run_question(agent_env, wiki, script, question="Who designed Go?", mode="fast")
    failed = [
        (e["headline"], e["visibility"])
        for e in await load_events(agent_env, detail["run_id"])
        if e["event_type"] == "fetch.failed"
    ]
    assert failed == [("Could not read 'Rust'", "headline")]


async def test_shipped_fast_preset_serves_every_stage_the_graph_calls(
    agent_env: dict[str, Any],
) -> None:
    pages = [make_page(600 + i, f"Go {i}", f"Go {i} is a thing.") for i in range(5)]
    wiki = FakeWikimedia(
        search_candidates=[p[0] for p in pages],
        articles={600 + i: p[2] for i, p in enumerate(pages)},
    )
    script = ScriptedModel(
        analyze=make_analysis(),
        write=cite_by_title(("Go 0 is a thing.", "Go 0")),
    )
    gateway = scripted_provider_gateway(agent_env["app_pool"], script)
    runner = make_runner(agent_env, wiki=wiki, gateway=gateway)
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Go?", mode="fast"
    )
    await runner(execution_context(agent_env, row))
    assert sorted(wiki.fetch_calls) == [600, 601, 602]
    assert (await load_detail(agent_env, row["id"]))["status"] == "completed"


async def test_rejected_provider_keys_end_the_run_with_a_clear_message(
    agent_env: dict[str, Any],
) -> None:
    def rejected(*_args: Any) -> Any:
        raise ModelAuthenticationError("401 invalid key")

    gateway = scripted_provider_gateway(agent_env["app_pool"], rejected)
    runner = make_runner(agent_env, wiki=go_wiki(), gateway=gateway)
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Go?", mode="fast"
    )
    await runner(execution_context(agent_env, row))
    detail = await load_detail(agent_env, row["id"])
    assert detail["status"] == "failed"
    assert detail["error"]["code"] == "provider_unavailable"
    assert detail["error"]["message"].startswith("None of the AI models could answer right now.")


async def test_replayed_llm_call_is_charged_again(agent_env: dict[str, Any]) -> None:
    gateway = scripted_provider_gateway(
        agent_env["app_pool"], ScriptedModel(analyze=make_analysis())
    )
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Go?", mode="fast"
    )

    async def call() -> Decimal:
        res = await gateway.invoke_structured(
            stage="analyze",
            schema=AnalyzeInitialOutput,
            messages=[SystemMessage(content="s"), HumanMessage(content="q")],
            mode="fast",
            run_id=row["id"],
            call_key="analyze:init",
        )
        return res.cost_usd

    async def spent() -> Decimal:
        async with agent_env["app_pool"].connection() as conn:
            cur = await conn.execute("SELECT cost_usd FROM runs WHERE id = %s", (row["id"],))
            return Decimal((await cur.fetchone())["cost_usd"])

    cost = await call()
    assert await spent() == cost > 0
    await call()  # the worker died before the checkpoint, so the node runs again
    assert await spent() == 2 * cost

    async with agent_env["app_pool"].connection() as conn:  # died while the call was in flight
        await conn.execute(
            "INSERT INTO llm_usage (run_id, call_key, stage, provider, model, state, reserved_usd)"
            " VALUES (%s, 'write:0', 'write', 'openai', 'm', 'reserved', 0.01)",
            (row["id"],),
        )
        await conn.execute("UPDATE runs SET cost_usd = cost_usd + 0.01 WHERE id = %s", (row["id"],))
        await conn.commit()
    await gateway.invoke_structured(
        stage="analyze",
        schema=AnalyzeInitialOutput,
        messages=[SystemMessage(content="s"), HumanMessage(content="q")],
        mode="fast",
        run_id=row["id"],
        call_key="write:0",
    )
    assert await spent() == 3 * cost


async def test_failed_search_is_a_headline(agent_env: dict[str, Any]) -> None:
    wiki = go_wiki()

    async def broken_search(_query: str, **_kwargs: Any) -> SearchResult:
        raise WikimediaError("timeout", "no answer")

    wiki.search = broken_search  # type: ignore[method-assign, assignment]
    script = ScriptedModel(analyze=make_analysis(subject_term="Go"), write=make_answer())
    detail = await run_question(agent_env, wiki, script, question="Who designed Go?", mode="fast")
    assert detail["status"] == "completed_with_gaps"
    events = await load_events(agent_env, detail["run_id"])
    assert [e["headline"] for e in events if e["event_type"] == "search.failed"] == [
        "Wikipedia search failed for 'first query'",
        "Wikipedia search failed for 'Go'",  # nothing found, so it looked once more
    ]


async def _admit_after_clarification(
    env: dict[str, Any], wiki: FakeWikimedia, script: ScriptedModel
) -> dict[str, Any]:
    paused = await run_question(
        env, wiki, script, question="Tell me about Apple", mode="fast", interactive=True
    )
    async with env["app_pool"].connection() as conn:
        await run_clarifications.reply_clarification(
            conn, env["ctx"], paused["run_id"], option_id="option_2"
        )
        row = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert row is not None
    return row


async def test_error_inside_the_graph_does_not_restart_a_resumed_run(
    agent_env: dict[str, Any],
) -> None:
    script = ScriptedModel(
        analyze=make_analysis(ambiguity_suspected=True, subject_term="Apple"),
        score=make_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, 0.4)),
        write=ValueError("a bug, not an old checkpoint"),
    )
    wiki = apple_wiki()
    row = await _admit_after_clarification(agent_env, wiki, script)
    runner = make_runner(
        agent_env,
        wiki=wiki,
        gateway=FakeGateway(script),
    )
    with pytest.raises(ValueError, match="a bug"):
        await runner(execution_context(agent_env, row))
    assert len(script.prompts["analyze"]) == 1


def _apple_script() -> ScriptedModel:
    return ScriptedModel(
        analyze=make_analysis(ambiguity_suspected=True, subject_term="Apple"),
        score=make_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, 0.4)),
        write=make_answer(("An apple is an edible fruit.", "E1")),
    )


@pytest.mark.parametrize(("kind", "blob"), [("msgpack", b"\xc1"), ("a-newer-format", b"")])
async def test_unreadable_checkpoint_starts_the_run_again(
    agent_env: dict[str, Any], kind: str, blob: bytes
) -> None:
    wiki, script = apple_wiki(), _apple_script()
    row = await _admit_after_clarification(agent_env, wiki, script)
    async with agent_env["app_pool"].connection() as conn:
        cur = await conn.execute(
            "UPDATE checkpoint_blobs SET type = %s, blob = %s "
            "WHERE thread_id = %s AND type = 'msgpack'",
            (kind, blob, str(row["id"])),
        )
        await conn.commit()
        assert cur.rowcount > 0
    runner = make_runner(agent_env, wiki=wiki, gateway=FakeGateway(script))
    await runner(execution_context(agent_env, row))
    assert len(script.prompts["analyze"]) == 2
    detail = await load_detail(agent_env, row["id"])
    assert detail["status"] == "completed"
    assert detail["answer"]["interpretation"] == "Apple (fruit)"


@pytest.mark.parametrize(
    "error",
    [
        psycopg.errors.UndefinedTable('relation "checkpoints" does not exist'),
        psycopg.OperationalError("the connection is lost while reading a checkpoint"),
    ],
)
async def test_database_error_on_resume_keeps_the_saved_work(
    agent_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    wiki, script = apple_wiki(), _apple_script()
    row = await _admit_after_clarification(agent_env, wiki, script)
    runner = make_runner(agent_env, wiki=wiki, gateway=FakeGateway(script))

    async def broken_read(*_args: Any) -> Any:
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(AsyncPostgresSaver, "aget_tuple", broken_read)
        with pytest.raises(type(error)):
            await runner(execution_context(agent_env, row))
    await runner(execution_context(agent_env, row))
    assert len(script.prompts["analyze"]) == 1
    assert (await load_detail(agent_env, row["id"]))["status"] == "completed"


async def test_unexpected_search_error_is_settled_and_the_run_goes_on(
    agent_env: dict[str, Any],
) -> None:
    wiki = go_wiki()

    async def broken_search(_query: str, **_kwargs: Any) -> SearchResult:
        raise RuntimeError("bug in the client")

    wiki.search = broken_search  # type: ignore[method-assign, assignment]
    script = ScriptedModel(analyze=make_analysis(), write=make_answer())
    detail = await run_question(agent_env, wiki, script, question="Who designed Go?", mode="fast")
    assert detail["status"] == "completed_with_gaps"
    async with agent_env["app_pool"].connection() as conn:
        cur = await conn.execute(
            "SELECT DISTINCT state FROM budget_ledger WHERE run_id = %s AND kind = 'search'",
            (detail["run_id"],),
        )
        assert [r["state"] for r in await cur.fetchall()] == ["failed"]


class _WatchedBackend(FakeEmbeddings):
    """Notes how many pooled connections are in use during a query embedding."""

    def __init__(self, pool: Any, *, broken: bool = False) -> None:
        super().__init__()
        self._pool = pool
        self._broken = broken
        self.connections_in_use: list[int] = []

    async def aembed_query(self, text: str, *_args: Any, **_kwargs: Any) -> list[float]:
        stats = self._pool.get_stats()
        self.connections_in_use.append(stats["pool_size"] - stats["pool_available"])
        if self._broken:
            raise ConnectionError("embedding provider down")
        return self._vec(text)


@pytest.mark.parametrize("broken", [False, True])
async def test_query_embedding_holds_no_connection_and_may_fail(
    agent_env: dict[str, Any], broken: bool
) -> None:
    script = ScriptedModel(
        analyze=make_analysis(), write=make_answer(("Go was designed at Google.", "E1"))
    )
    runner = make_runner(
        agent_env,
        wiki=go_wiki(),
        gateway=FakeGateway(script),
    )
    backend = _WatchedBackend(agent_env["app_pool"], broken=broken)
    runner._deps.embeddings._backend = backend
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Who designed Go?", mode="fast"
    )
    await runner(execution_context(agent_env, row))
    assert backend.connections_in_use == [0, 0]  # the question and the search query
    detail = await load_detail(agent_env, row["id"])
    assert detail["status"] == "completed"
    assert len(detail["answer"]["citations"]) == 1


async def test_waiting_for_another_run_reading_the_article_is_shown(
    agent_env: dict[str, Any],
) -> None:
    deps = make_runner(agent_env, wiki=go_wiki(), gateway=FakeGateway(ScriptedModel()))._deps
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Who designed Go?", mode="fast"
    )

    class _BusyArticle:
        async def ensure_article(self, *, on_waiting: Any = None, **_kwargs: Any) -> Any:
            await on_waiting(501)
            raise RuntimeError("the rest does not matter here")

    deps.ingestion = _BusyArticle()  # type: ignore[assignment]
    candidate = {"page_id": 501, "title": "Go", "latest_rev_id": 501, "url": "u"}
    await fetch_article(deps, run_id=row["id"], page_id=501, candidates=[candidate])
    waiting = [
        e for e in await load_events(agent_env, row["id"]) if e["event_type"] == "article.waiting"
    ]
    assert [(e["visibility"], e["headline"]) for e in waiting] == [
        ("detail", "Another research run is reading 'Go'")
    ]


async def test_out_of_scope_explanation_reaches_the_reader(agent_env: dict[str, Any]) -> None:
    summary = "Wikipedia has no live Tesla prices. Try Yahoo Finance."
    script = ScriptedModel(
        analyze=make_analysis(out_of_scope=True, out_of_scope_reason="live price"),
        write=make_answer(summary=summary),
    )
    detail = await run_question(
        agent_env, go_wiki(), script, question="Tesla price now?", mode="fast"
    )
    assert detail["answer"]["summary"] == summary
