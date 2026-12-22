"""What a run sends to Langfuse; nothing here leaves the machine."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from evals.fakes import (
    FakeWikimedia,
    ScriptedModel,
    make_agent_settings,
    make_analysis,
    make_answer,
    make_runner,
    scripted_provider_gateway,
)
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from tests.integration.agent_helpers import go_wiki, load_detail, submit_and_admit
from wikiwoowoo.core.config import SecretsBundle
from wikiwoowoo.core.logging import never_show
from wikiwoowoo.db.repos import run_queue
from wikiwoowoo.llm import tracing
from wikiwoowoo.worker.runner import RunWorker

pytestmark = pytest.mark.integration

KNOWN_KEY = "known-credential-value-1"


def start_tracing(exporter: Any) -> None:
    # The SDK keeps one client per public key, so every test needs its own.
    keys = SecretsBundle(
        langfuse_public_key=SecretStr(f"pk-lf-{uuid.uuid4()}"),
        langfuse_secret_key=SecretStr("sk-lf-test"),
    )
    settings = make_agent_settings(secrets=keys, LANGFUSE_BASE_URL="http://127.0.0.1:9")
    tracing.start(settings, span_exporter=exporter)


@pytest.fixture
def exporter(monkeypatch: pytest.MonkeyPatch) -> Iterator[InMemorySpanExporter]:
    memory = InMemorySpanExporter()
    start_tracing(memory)
    # Scores do not go through the exporter.
    monkeypatch.setattr(tracing._client, "create_score", lambda **_score: None)
    yield memory
    tracing.stop()


async def run_once(env: dict[str, Any], row: dict[str, Any], wiki: FakeWikimedia) -> None:
    script = ScriptedModel(analyze=make_analysis(), write=make_answer(("Go is from Google.", "E1")))
    gateway = scripted_provider_gateway(env["app_pool"], script)
    worker = RunWorker(
        pool=env["app_pool"],
        db_url="",
        settings=make_agent_settings(),
        executor=make_runner(env, wiki=wiki, gateway=gateway),
        worker_id="w-test",
    )
    await worker._execute_run(row["id"], row, asyncio.Event())


def exported(exporter: InMemorySpanExporter) -> list[Any]:
    tracing._client.flush()
    return list(exporter.get_finished_spans())


async def test_a_run_is_one_trace_with_nested_steps(
    agent_env: dict[str, Any], exporter: InMemorySpanExporter
) -> None:
    never_show(KNOWN_KEY)
    question = f"Who designed Go? {KNOWN_KEY}"
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question=question, mode="fast"
    )
    await run_once(agent_env, row, go_wiki())

    spans = exported(exporter)
    assert {span.context.trace_id for span in spans} == {row["id"].int}
    names = {span.context.span_id: span.name for span in spans}
    parents = {
        (span.name, names.get(span.parent.span_id) if span.parent else None) for span in spans
    }
    assert {
        ("research_fast", "answer_question"),
        ("search_wikipedia", "search"),
        ("read_article", "fetch_article"),
        ("embed_chunks", "read_article"),
        ("retrieve_passages", "retrieve"),
        ("write", "write"),
        ("check_citations", "validate_citations"),
    } <= parents, parents
    root = next(span for span in spans if span.name == "answer_question")
    assert "Go is from Google." in root.attributes["langfuse.observation.output"]
    everything = "".join(span.to_json() for span in spans)
    assert KNOWN_KEY not in everything and "Who designed Go?" in everything


async def test_a_resumed_run_stays_in_its_trace(
    agent_env: dict[str, Any], exporter: InMemorySpanExporter
) -> None:
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Who designed Go?", mode="fast"
    )
    searching = asyncio.Event()

    class SlowWikimedia(FakeWikimedia):
        async def search(self, query: str, **_kwargs: Any) -> Any:
            searching.set()
            await asyncio.sleep(60)

    first = asyncio.create_task(run_once(agent_env, row, SlowWikimedia()))
    await asyncio.wait_for(searching.wait(), 20)
    first.cancel()
    await asyncio.wait({first})
    async with agent_env["app_pool"].connection() as conn:
        await run_queue.requeue_run_on_drain(conn, run_id=row["id"], worker_id="w-test")
        row = await run_queue.admit_next_run(conn, worker_id="w-test") or {}
    await run_once(agent_env, row, go_wiki())

    spans = exported(exporter)
    assert {span.context.trace_id for span in spans} == {row["id"].int}
    assert sum(span.name == "answer_question" for span in spans) == 2


async def test_an_error_message_is_exported_without_the_key(
    exporter: InMemorySpanExporter,
) -> None:
    never_show(KNOWN_KEY)
    with pytest.raises(RuntimeError), tracing.observe("write", "generation"):
        raise RuntimeError(f"refused {KNOWN_KEY}")
    text = exported(exporter)[0].to_json()
    assert "refused [REDACTED]" in text and KNOWN_KEY not in text


async def test_an_unreachable_langfuse_does_not_disturb_the_run(
    agent_env: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    start_tracing(None)
    row = await submit_and_admit(
        agent_env["app_pool"], agent_env["ctx"], question="Who designed Go?", mode="fast"
    )
    await run_once(agent_env, row, go_wiki())
    assert (await load_detail(agent_env, row["id"]))["status"] == "completed"
    started = time.monotonic()
    await asyncio.to_thread(tracing.stop)
    assert time.monotonic() - started < tracing.TIMEOUT_SECONDS + 1
    assert not [r for r in caplog.records if r.name.startswith(("langfuse", "opentelemetry"))]
