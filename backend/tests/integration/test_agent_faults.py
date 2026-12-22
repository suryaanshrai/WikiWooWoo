"""The research graph when a search, a fetch, a model call or the worker fails."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from langchain_core.exceptions import ModelAuthenticationError
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableLambda

from tests.integration.agent_helpers import (
    GO,
    FakeGateway,
    FakeWikimedia,
    HashEmbeddingBackend,
    ScriptedModel,
    _meanings,
    apple_wiki,
    execution_context,
    go_wiki,
    load_detail,
    load_events,
    make_agent_settings,
    make_analysis,
    make_answer,
    make_article,
    make_page,
    make_runner,
    run_question,
    submit_and_admit,
)
from wikiwoowoo.agent.fetch_tool import fetch_article
from wikiwoowoo.agent.schemas import (
    AmbiguityScoreOutput,
    AnalyzeInitialOutput,
    AnswerDraft,
    JudgeVerdict,
    PickArticlesOutput,
)
from wikiwoowoo.db.repos import run_clarifications, run_queue
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.llm.gateway import ModelGateway
from wikiwoowoo.llm.presets import load_presets_config
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.sources.wiki_http import WikimediaError
from wikiwoowoo.sources.wikimedia import LookupEntry, SearchCandidate, SearchResult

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
                    "unit_id": "s1",
                    "query": "Go",
                    "page_ids": [],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "s",
                }
            if call_key == "decide:1" and not crashed_once:
                crashed_once = True
                raise RuntimeError("Simulated SIGKILL mid-run")
            if call_key == "decide:1":
                return {
                    "action": "fetch",
                    "unit_id": "",
                    "query": "",
                    "page_ids": [501],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "f",
                }
            return {
                "action": "finish",
                "unit_id": "",
                "query": "",
                "page_ids": [],
                "k": 0,
                "coverage": [{"sq_id": "sq1", "status": "covered"}],
                "note": "",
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
    listed = await fetch_article(
        deps, run_id=run["id"], page_id=601, title=None, candidates=candidates
    )
    assert (listed["status"], listed["reason"]) == ("skipped", "disambiguation")
    unlisted = await fetch_article(
        deps, run_id=run["id"], page_id=602, title=None, candidates=candidates
    )
    assert (unlisted["status"], unlisted["reason"]) == ("skipped", "not_in_candidates")
    assert wiki.fetch_calls == []
    async with agent_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, agent_env["ctx"], run["id"])
    assert detail["budget"]["fetches_used"] == 0


async def test_failed_fetch_is_a_headline_even_when_the_title_lookup_fails(
    agent_env: dict[str, Any],
) -> None:
    hit = replace(GO[0], page_id=None, latest_rev_id=None)
    other = make_page(502, "Rust", "Rust is a programming language.")
    wiki = go_wiki(search_candidates=[hit, other[0]], articles={502: other[2]}, fail_page_ids={502})

    async def broken_lookup(_titles: list[str], **_kwargs: Any) -> list[LookupEntry]:
        raise WikimediaError("timeout", "no answer")

    wiki.lookup_titles = broken_lookup  # type: ignore[method-assign, assignment]
    script = ScriptedModel(analyze=make_analysis(), write=make_answer())
    detail = await run_question(agent_env, wiki, script, question="Who designed Go?", mode="fast")
    failed = [
        e
        for e in await load_events(agent_env, detail["run_id"])
        if e["event_type"] == "fetch.failed"
    ]
    assert {e["headline"] for e in failed} == {"Could not read 'Go'", "Could not read 'Rust'"}
    assert {e["visibility"] for e in failed} == {"headline"}


def _real_gateway(env: dict[str, Any], script: ScriptedModel) -> ModelGateway:
    """The production gateway and ledger; only the provider call is scripted."""
    config = Path(__file__).resolve().parents[3] / "config"

    class _Model:
        def with_structured_output(self, schema: type[Any], **_kwargs: Any) -> Any:
            async def reply(messages: list[Any]) -> dict[str, Any]:
                stage = next(n for n, model in _STAGE_SCHEMAS.items() if model is schema)
                usage = {"input_tokens": 1000, "output_tokens": 1000, "total_tokens": 2000}
                return {
                    "raw": AIMessage(content="", usage_metadata=usage),
                    "parsed": schema.model_validate(script(stage, "", messages)),
                    "parsing_error": None,
                }

            return RunnableLambda(reply)

    return ModelGateway(
        presets=load_presets_config(config / "model-presets.yaml"),
        pricing=load_pricing_config(config / "pricing.yaml"),
        db_pool=env["app_pool"],
        model_builder=lambda *_a, **_k: _Model(),
    )


_STAGE_SCHEMAS: dict[str, type[Any]] = {
    "analyze": AnalyzeInitialOutput,
    "score": AmbiguityScoreOutput,
    "pick_articles": PickArticlesOutput,
    "write": AnswerDraft,
    "judge": JudgeVerdict,
}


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
        pick_articles={"page_ids": [604], "reason": ""},
        write=make_answer(("Go 4 is a thing.", "E1")),
    )
    runner = make_runner(agent_env, wiki=wiki, gateway=_real_gateway(agent_env, script))  # type: ignore[arg-type]
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Go?", mode="fast"
    )
    await runner(execution_context(agent_env, row))
    assert wiki.fetch_calls == [604]  # the model's choice, not the top three
    assert len(script.prompts["judge"]) == 1
    assert (await load_detail(agent_env, row["id"]))["status"] == "completed"


async def test_rejected_provider_keys_end_the_run_with_a_clear_message(
    agent_env: dict[str, Any],
) -> None:
    def rejected(*_args: Any) -> Any:
        raise ModelAuthenticationError("401 invalid key")

    gateway = _real_gateway(agent_env, rejected)  # type: ignore[arg-type]
    runner = make_runner(agent_env, wiki=go_wiki(), gateway=gateway)  # type: ignore[arg-type]
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Go?", mode="fast"
    )
    await runner(execution_context(agent_env, row))
    detail = await load_detail(agent_env, row["id"])
    assert detail["status"] == "failed"
    assert detail["error"]["code"] == "provider_unavailable"
    assert detail["error"]["message"].startswith("None of the AI models could answer right now.")


async def test_replayed_llm_call_is_charged_again(agent_env: dict[str, Any]) -> None:
    gateway = _real_gateway(agent_env, ScriptedModel(analyze=make_analysis()))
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
    script = ScriptedModel(analyze=make_analysis(), write=make_answer())
    detail = await run_question(agent_env, wiki, script, question="Who designed Go?", mode="fast")
    assert detail["status"] == "completed_with_gaps"
    events = await load_events(agent_env, detail["run_id"])
    assert [e["headline"] for e in events if e["event_type"] == "search.failed"] == [
        "Wikipedia search failed for 'first query'",
        "Wikipedia search failed for 'Go'",  # nothing found, so it looked once more
    ]


async def test_error_inside_the_graph_does_not_restart_a_resumed_run(
    agent_env: dict[str, Any],
) -> None:
    script = ScriptedModel(
        analyze=make_analysis(ambiguity_suspected=True, subject_term="Apple"),
        score=_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, 0.4)),
        write=ValueError("a bug, not an old checkpoint"),
    )
    wiki = apple_wiki()
    paused = await run_question(
        agent_env, wiki, script, question="Tell me about Apple", mode="fast", interactive=True
    )
    async with agent_env["app_pool"].connection() as conn:
        await run_clarifications.reply_clarification(
            conn, agent_env["ctx"], paused["run_id"], option_id="m2"
        )
        row = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert row is not None
    runner = make_runner(
        agent_env,
        wiki=wiki,
        gateway=FakeGateway(script),
        settings=make_agent_settings(FAST_LIGHT_JUDGE_ENABLED=False),
    )
    with pytest.raises(ValueError, match="a bug"):
        await runner(execution_context(agent_env, row))
    assert len(script.prompts["analyze"]) == 1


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


class _WatchedBackend(HashEmbeddingBackend):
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
        settings=make_agent_settings(FAST_LIGHT_JUDGE_ENABLED=False),
    )
    backend = _WatchedBackend(agent_env["app_pool"], broken=broken)
    runner._deps.embeddings._backend = backend
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Who designed Go?", mode="fast"
    )
    await runner(execution_context(agent_env, row))
    assert backend.connections_in_use == [0]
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
    await fetch_article(deps, run_id=row["id"], page_id=501, title=None, candidates=[candidate])
    waiting = [
        e for e in await load_events(agent_env, row["id"]) if e["event_type"] == "article.waiting"
    ]
    assert [(e["visibility"], e["headline"]) for e in waiting] == [
        ("detail", "Another research run is reading 'Go'")
    ]
