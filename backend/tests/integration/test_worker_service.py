"""The worker process: everything it starts does its job, and a stop signal drains it."""

from __future__ import annotations

import asyncio
import signal
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from psycopg.conninfo import make_conninfo
from pydantic import SecretStr

from tests.integration.helpers import ANSWER, Env, wait_for_mail, wait_until
from wikiwoowoo.core.config import Settings
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.repos import run_endings
from wikiwoowoo.llm import tracing
from wikiwoowoo.worker import main as worker_main
from wikiwoowoo.worker.runner import RunExecutionContext, RunExecutor, RunWorker

pytestmark = pytest.mark.integration

CONFIG = Path(__file__).resolve().parents[3] / "config"
CONNECTIONS = "wk-service-under-test"

Stop = Callable[[signal.Signals], Awaitable[None]]


@pytest.fixture(autouse=True)
def quick_worker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class QuickWorker(RunWorker):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs, heartbeat_file=tmp_path / "heartbeat")

        async def drain(self, timeout_seconds: float) -> int:
            # The real 30 seconds are too long to wait for a run that never ends.
            return await super().drain(timeout_seconds=0.1)

    monkeypatch.setattr(worker_main, "RunWorker", QuickWorker)


@asynccontextmanager
async def running_service(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    *,
    executor: RunExecutor | None = None,
    **changes: Any,
) -> AsyncIterator[Stop]:
    """Run the service with named connections, so that the ones it leaves open can be seen."""
    url = SecretStr(make_conninfo(env.db_url, application_name=CONNECTIONS))
    secrets = env.settings.secrets.model_copy(update={"db_app_url": url, **changes.pop("keys", {})})
    settings: Settings = env.settings.model_copy(update={"secrets": secrets, **changes})

    # Windows has no signal handlers in asyncio, so the test calls what the service registered.
    handlers: dict[int, Callable[[], None]] = {}
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", handlers.__setitem__)
    service = asyncio.create_task(worker_main.run_worker_service(settings, executor=executor))

    async def reports_alive() -> bool:
        if service.done():
            service.result()  # Shows why it could not start.
        return bool((await env.one("SELECT count(*) AS n FROM worker_heartbeats"))["n"])

    async def stop(sig: signal.Signals) -> None:
        assert await _open_connections(env) > 0
        handlers[sig]()
        await asyncio.wait_for(service, 20)

    try:
        await wait_until(reports_alive, "the worker to report that it is alive", limit=30)
        yield stop
    finally:
        service.cancel()
        await asyncio.gather(service, return_exceptions=True)


async def _open_connections(env: Env) -> int:
    row = await env.one(
        "SELECT count(*) AS n FROM pg_stat_activity WHERE application_name = %s", CONNECTIONS
    )
    return int(row["n"])


async def _assert_all_connections_closed(env: Env) -> None:
    async def closed() -> bool:
        return await _open_connections(env) == 0

    await wait_until(closed, "the service to close its connections")


async def test_service_does_its_work_and_gives_open_runs_back_when_stopped(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = f"away-{uuid.uuid4().hex[:8]}"
    away, _ = await env.user(name)
    unseen = await env.run(away)
    await env.complete(unseen)
    await env.execute("UPDATE notifications SET browser_deadline_at = now() - interval '1 second'")

    ctx, _ = await env.user("service")
    short = await env.run(ctx, admit_as=None)
    endless = await env.run(ctx, admit_as=None)

    async def executor(run: RunExecutionContext) -> None:
        if run.run_id == endless:
            await asyncio.Event().wait()
        async with run.pool.connection() as conn:
            await run_endings.complete_run(
                conn,
                run_id=run.run_id,
                end_reason="answered",
                answer_payload=ANSWER,
                worker_id=run.worker_id,
            )

    async def both_taken() -> bool:
        states = (await env.status(short), await env.status(endless))
        return states == ("completed", "running")

    async with running_service(env, monkeypatch, executor=executor) as stop:
        await wait_until(both_taken, "the worker to finish one run and start the other")
        # Takes the maintenance leader, which finds the overdue notice, and the dispatcher.
        await wait_for_mail(f"{name}@example.com", timeout_s=15)
        await stop(signal.SIGTERM)

    row = await env.one(
        "SELECT status, queued_reason, lease_owner FROM runs WHERE id = %s", endless
    )
    assert row == {"status": "queued", "queued_reason": "resume_drain", "lease_owner": None}
    assert await env.status(short) == "completed"
    await _assert_all_connections_closed(env)


async def test_service_with_the_real_agent_starts_and_stops_cleanly(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _ = await env.user("overview")
    # Left by a worker that died; closing it is the one job of the writer that calls no model.
    await env.execute(
        """
        INSERT INTO map_overviews (id, user_id, kind, run_ids, status, started_at)
        VALUES (%s, %s, 'summary', '{}', 'writing', now() - interval '1 hour')
        """,
        new_uuid7(),
        ctx.user_id,
    )

    async def overview_closed() -> bool:
        return bool((await env.one("SELECT status FROM map_overviews"))["status"] == "failed")

    async with running_service(
        env,
        monkeypatch,
        MODEL_PRESETS_PATH=CONFIG / "model-presets.yaml",
        PRICING_CONFIG_PATH=CONFIG / "pricing.yaml",
        LANGFUSE_BASE_URL="http://127.0.0.1:9",  # Nothing listens there.
        keys={
            "openai_api_key": SecretStr("sk-test"),
            # The SDK keeps one client per public key, so every start needs its own.
            "langfuse_public_key": SecretStr(f"pk-lf-{uuid.uuid4()}"),
            "langfuse_secret_key": SecretStr("sk-lf-test"),
        },
    ) as stop:
        await wait_until(overview_closed, "the overview writer to close the interrupted overview")
        assert tracing.graph_callbacks(), "tracing is on while the worker runs"
        await stop(signal.SIGINT)

    assert not tracing.graph_callbacks(), "tracing is off after the stop"
    await _assert_all_connections_closed(env)
