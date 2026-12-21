"""Rules that must hold even when nothing looks broken: ownership, live streams, leases, cancel.

Each test here was added because removing the rule from the code left the rest of the suite green.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest
import pytest_asyncio

from tests.integration.test_m4_runs_worker_sse_notif import (
    _auth_headers,
    _make_settings,
    _reset_tables,
    _seed_verified_user,
)
from wikiwoowoo.api.app import create_app
from wikiwoowoo.api.routes import streams
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import run_clarifications, run_endings, run_queue, run_submission
from wikiwoowoo.worker.leader import LEADER_LOCK_KEY, MaintenanceLeader
from wikiwoowoo.worker.runner import RunExecutionContext, RunWorker

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

ANSWER = {"sections": [], "citations": [], "gaps": [], "summary": "Done."}


class Env:
    def __init__(self, app: Any, client: httpx.AsyncClient, db_url: str, settings: Any) -> None:
        self.app, self.client, self.db_url, self.settings = app, client, db_url, settings
        self.pool = app.state.wk.pools.app_pool
        self.hub = app.state.wk.event_hub

    async def user(self, name: str) -> tuple[UserContext, dict[str, str]]:
        async with self.pool.connection() as conn:
            _, ctx = await _seed_verified_user(conn, email=f"{name}@example.com")
            await conn.commit()
        return ctx, _auth_headers(self.app, ctx)

    async def run(self, ctx: UserContext, *, admit_as: str | None = "w1") -> uuid.UUID:
        async with self.pool.connection() as conn:
            sub, _ = await run_submission.submit_run(
                conn,
                ctx,
                request_id=f"r-{uuid.uuid4().hex[:8]}",
                question="What is Mars?",
                mode="fast",
                interactive=True,
                chat_id=None,
                preset_id="fast-p6-v1",
                models={},
                embedding_model="openai:text-embedding-3-small",
                cost_cap_usd=Decimal("0.50"),
                default_daily_quota=20,
                global_daily_cap_usd=Decimal("50.00"),
            )
            if admit_as is not None:
                row = await run_queue.admit_next_run(conn, worker_id=admit_as)
                assert row is not None and row["id"] == sub["run_id"]
            await conn.commit()
        run_id: uuid.UUID = sub["run_id"]
        return run_id

    async def complete(self, run_id: uuid.UUID, worker_id: str = "w1") -> bool:
        async with self.pool.connection() as conn:
            ok = await run_endings.complete_run(
                conn,
                run_id=run_id,
                end_reason="answered",
                answer_payload=ANSWER,
                worker_id=worker_id,
            )
            await conn.commit()
        return bool(ok)

    async def ask(self, run_id: uuid.UUID, ttl: timedelta = timedelta(hours=3)) -> None:
        async with self.pool.connection() as conn:
            assert await run_clarifications.pause_for_clarification(
                conn,
                run_id=run_id,
                worker_id="w1",
                prompt="Which Mercury?",
                options=[
                    {"option_id": "o1", "label": "Planet"},
                    {"option_id": "o2", "label": "Element"},
                ],
                ttl=ttl,
            )
            await conn.commit()

    async def one(self, sql: str, *params: Any) -> dict[str, Any]:
        async with self.pool.connection() as conn:
            row = await (await conn.execute(sql, params)).fetchone()
            await conn.commit()
        assert row is not None
        return dict(row)

    async def status(self, run_id: uuid.UUID) -> str:
        return str((await self.one("SELECT status FROM runs WHERE id = %s", run_id))["status"])

    async def execute(self, sql: str, *params: Any) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(sql, params)
            await conn.commit()


@pytest_asyncio.fixture
async def env(test_db_url: str) -> AsyncIterator[Env]:
    settings = _make_settings(test_db_url)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        await _reset_tables(app.state.wk.pools.app_pool)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            yield Env(app, client, test_db_url, settings)


async def _until(check: Callable[[], Awaitable[bool]], what: str, limit: float = 5.0) -> None:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if await check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


# --- Ownership (MU-1) -----------------------------------------------------------------------


async def test_other_user_cannot_touch_my_run(env: Env) -> None:
    alice, alice_h = await env.user("alice")
    _, bob_h = await env.user("bob")
    run = await env.run(alice)

    assert (await env.client.get(f"/v1/runs/{run}/events", headers=bob_h)).status_code == 404
    assert (await env.client.post(f"/v1/runs/{run}/cancel", headers=bob_h)).status_code == 404
    assert (await env.client.get("/v1/runs", headers=bob_h)).json()["items"] == []
    flag = await env.one("SELECT cancel_requested_at AS c FROM runs WHERE id = %s", run)
    assert flag["c"] is None

    await env.ask(run)
    url = f"/v1/runs/{run}/clarification"
    assert (await env.client.post(url, headers=bob_h, json={"option_id": "o1"})).status_code == 404
    assert await env.status(run) == "awaiting_clarification"
    assert (
        await env.client.post(url, headers=alice_h, json={"option_id": "o1"})
    ).status_code == 202

    async with env.pool.connection() as conn:
        await run_queue.admit_next_run(conn, worker_id="w1")
        await conn.commit()
    assert await env.complete(run)
    nid = (await env.one("SELECT id FROM notifications WHERE run_id = %s", run))["id"]
    ack = f"/v1/notifications/{nid}/ack"
    assert (await env.client.post(ack, headers=bob_h)).status_code == 404
    row = await env.one("SELECT status FROM notifications WHERE id = %s", nid)
    assert row["status"] == "pending_browser"
    assert (await env.client.post(ack, headers=alice_h)).status_code == 200


# --- Clarification replies --------------------------------------------------------------------


async def test_clarification_rejects_unknown_option_and_late_reply(env: Env) -> None:
    ctx, hdr = await env.user("clar")
    run = await env.run(ctx)
    await env.ask(run)
    url = f"/v1/runs/{run}/clarification"

    bad = await env.client.post(url, headers=hdr, json={"option_id": "nope"})
    assert bad.status_code == 422

    await env.execute(
        "UPDATE clarifications SET expires_at = now() - interval '1 second' WHERE run_id = %s", run
    )
    late = await env.client.post(url, headers=hdr, json={"option_id": "o1"})
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "run_expired"
    assert await env.status(run) == "awaiting_clarification"


# --- Live streams -----------------------------------------------------------------------------


async def _open_stream(env: Env, path: str, hdr: dict[str, str]) -> asyncio.Task[httpx.Response]:
    """Start a stream; the test transport returns the body once the server closes it."""
    before = env.hub._run_subs.copy(), env.hub._user_subs.copy()
    task = asyncio.create_task(env.client.get(path, headers=hdr))

    async def subscribed() -> bool:
        return (env.hub._run_subs, env.hub._user_subs) != before

    await _until(subscribed, "stream subscription")
    await asyncio.sleep(0.2)  # let it finish the first read and start waiting
    return task


async def test_run_stream_is_woken_by_new_events(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(streams, "RUN_POLL_FALLBACK_SECONDS", 60.0)  # no polling: notify only
    ctx, hdr = await env.user("live")
    run = await env.run(ctx)
    task = await _open_stream(env, f"/v1/runs/{run}/events", hdr)
    assert await env.complete(run)
    body = (await asyncio.wait_for(task, 5)).text
    assert "event: answer.ready" in body and "event: run.finished" in body


async def test_run_finishing_between_reads_still_sends_the_final_event(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, hdr = await env.user("race")
    run = await env.run(ctx)
    real = events_repo.list_events_for_run
    finished = False

    async def finish_right_after_read(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        nonlocal finished
        rows = await real(*args, **kwargs)
        if not finished:
            finished = True
            assert await env.complete(run)
        return rows

    monkeypatch.setattr(events_repo, "list_events_for_run", finish_right_after_read)
    resp = await asyncio.wait_for(env.client.get(f"/v1/runs/{run}/events", headers=hdr), 10)
    assert "event: run.finished" in resp.text


async def test_streams_close_when_the_token_expires(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _ = await env.user("exp")
    run = await env.run(ctx)
    monkeypatch.setattr(streams, "TOKEN_EXPIRY_GRACE_SECONDS", 598.0)  # 600 s token: 2 s left
    hdr = _auth_headers(env.app, ctx)
    run_task = await _open_stream(env, f"/v1/runs/{run}/events", hdr)
    user_task = await _open_stream(env, "/v1/stream", hdr)
    # A signal sent while the user stream is open must arrive on it.
    assert await env.complete(run, worker_id="someone-else") is False
    async with env.pool.connection() as conn:
        await events_repo.notify_user_signal(
            conn, ctx.user_id, "run.status_changed", {"run_id": str(run), "status": "running"}
        )
        await conn.commit()
    run_body = (await asyncio.wait_for(run_task, 8)).text
    user_body = (await asyncio.wait_for(user_task, 8)).text
    assert '"reason":"token_expiring"' in run_body
    assert "event: hello" in user_body
    assert "event: run.status_changed" in user_body
    assert '"reason":"token_expiring"' in user_body


async def test_run_stream_closes_when_the_session_is_revoked(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(streams, "REVOCATION_RECHECK_SECONDS", 0.0)
    ctx, hdr = await env.user("rev")
    run = await env.run(ctx)
    task = await _open_stream(env, f"/v1/runs/{run}/events", hdr)
    assert ctx.session_id is not None
    env.app.state.wk.revocation_cache.mark_family_revoked(ctx.session_id)
    async with env.pool.connection() as conn:
        await events_repo.append_event(
            conn,
            run,
            event_key="stage:searching:1",
            event_type="stage.started",
            visibility="headline",
            phase="searching",
            headline="Searching Wikipedia",
            payload={},
        )
        await conn.commit()
    assert '"reason":"session_revoked"' in (await asyncio.wait_for(task, 8)).text


# --- Worker: cancel and lease loss ------------------------------------------------------------


async def _start_holding_worker(env: Env, *, heartbeat: float) -> tuple[RunWorker, asyncio.Event]:
    stopped = asyncio.Event()

    async def hold(_: RunExecutionContext) -> None:
        try:
            await asyncio.sleep(3600)
        finally:
            stopped.set()

    worker = RunWorker(
        pool=env.pool,
        db_url=env.db_url,
        settings=env.settings,
        executor=hold,
        worker_id="w1",
        poll_interval_seconds=0.1,
        heartbeat_interval_seconds=heartbeat,
        heartbeat_file=None,
    )
    worker.start()

    async def busy() -> bool:
        return worker.active_run_count == 1

    await _until(busy, "worker to pick up the run")
    await asyncio.sleep(0.3)  # let the executor start and LISTEN connect
    return worker, stopped


async def test_cancel_stops_a_running_run_at_once(env: Env) -> None:
    ctx, hdr = await env.user("cancel")
    run = await env.run(ctx, admit_as=None)
    # Heartbeat far away: only the cancel message can stop the run in time.
    worker, stopped = await _start_holding_worker(env, heartbeat=60)
    try:
        resp = await env.client.post(f"/v1/runs/{run}/cancel", headers=hdr)
        assert resp.status_code == 202
        await asyncio.wait_for(stopped.wait(), 5)

        async def cancelled() -> bool:
            return await env.status(run) == "cancelled"

        await _until(cancelled, "run to be marked cancelled")
        row = await env.one("SELECT end_reason FROM runs WHERE id = %s", run)
        assert row["end_reason"] == "user_cancelled"
    finally:
        await worker.drain(timeout_seconds=0.1)


async def test_cancel_still_works_when_the_message_is_lost(env: Env) -> None:
    ctx, _ = await env.user("cancel2")
    run = await env.run(ctx, admit_as=None)
    worker, stopped = await _start_holding_worker(env, heartbeat=0.2)
    try:
        await env.execute("UPDATE runs SET cancel_requested_at = now() WHERE id = %s", run)
        await asyncio.wait_for(stopped.wait(), 5)

        async def cancelled() -> bool:
            return await env.status(run) == "cancelled"

        await _until(cancelled, "run to be marked cancelled")
    finally:
        await worker.drain(timeout_seconds=0.1)


async def test_worker_that_lost_its_lease_stops_and_cannot_finish_the_run(env: Env) -> None:
    ctx, _ = await env.user("lease")
    run = await env.run(ctx, admit_as=None)
    worker, stopped = await _start_holding_worker(env, heartbeat=0.2)
    try:
        await env.execute("UPDATE runs SET lease_owner = 'w2' WHERE id = %s", run)
        await asyncio.wait_for(stopped.wait(), 5)
        assert await env.complete(run, worker_id="w1") is False
        row = await env.one("SELECT status, lease_owner FROM runs WHERE id = %s", run)
        assert row == {"status": "running", "lease_owner": "w2"}
        assert await env.complete(run, worker_id="w2") is True
    finally:
        await worker.drain(timeout_seconds=0.1)


# --- Maintenance leader and run-finished mail -------------------------------------------------


async def test_only_the_lock_holder_runs_maintenance(env: Env) -> None:
    ctx, _ = await env.user("leader")
    run = await env.run(ctx)
    await env.execute(
        "UPDATE runs SET lease_expires_at = now() - interval '5 seconds' WHERE id = %s", run
    )
    async with await psycopg.AsyncConnection.connect(env.db_url, autocommit=True) as other:
        await other.execute("SELECT pg_advisory_lock(%s)", (LEADER_LOCK_KEY,))
        standby = MaintenanceLeader(pool=env.pool, db_url=env.db_url, settings=env.settings)
        standby.start()
        await asyncio.sleep(1.0)
        assert standby.is_leader is False
        assert await env.status(run) == "running"
        await standby.stop()

    leader = MaintenanceLeader(pool=env.pool, db_url=env.db_url, settings=env.settings)
    leader.start()
    try:

        async def requeued() -> bool:
            return await env.status(run) == "queued"

        await _until(requeued, "leader to requeue the abandoned run", limit=10)
        assert leader.is_leader is True
    finally:
        await leader.stop()


@pytest.mark.parametrize(("verification_on", "mails"), [(True, 0), (False, 1)])
async def test_run_finished_mail_needs_a_verified_address(
    env: Env, verification_on: bool, mails: int
) -> None:
    ctx, _ = await env.user("unverified")
    await env.execute("UPDATE users SET email_verified_at = NULL WHERE id = %s", ctx.user_id)
    run = await env.run(ctx)
    assert await env.complete(run)
    await env.execute("UPDATE notifications SET browser_deadline_at = now() - interval '5 seconds'")
    settings = env.settings.model_copy(update={"EMAIL_VERIFICATION_ENABLED": verification_on})
    leader = MaintenanceLeader(pool=env.pool, db_url=env.db_url, settings=settings)
    async with env.pool.connection() as conn:
        await leader.run_5s_jobs(conn)
        await conn.commit()
    row = await env.one("SELECT count(*)::int AS n FROM outbound_emails")
    assert row["n"] == mails
