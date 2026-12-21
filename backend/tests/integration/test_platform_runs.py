"""Run state machine, two-run cap, queue fairness and worker shutdown (M4, D-84)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest

from tests.integration.test_guards import (  # noqa: F401
    ANSWER,
    Env,
    _start_holding_worker,
    _until,
    env,
)
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import run_clarifications, run_endings, run_queue
from wikiwoowoo.worker.runner import RunExecutionContext, RunExecutor, RunWorker

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _worker(env: Env, executor: RunExecutor, **settings: Any) -> RunWorker:  # noqa: F811
    return RunWorker(
        pool=env.pool,
        db_url=env.db_url,
        settings=env.settings.model_copy(update=settings),
        executor=executor,
        worker_id="w1",
        poll_interval_seconds=0.05,
        heartbeat_interval_seconds=60,
        heartbeat_file=None,
    )


async def _admit(env: Env) -> uuid.UUID | None:  # noqa: F811
    async with env.pool.connection() as conn:
        row = await run_queue.admit_next_run(conn, worker_id="w1")
        await conn.commit()
    return row["id"] if row is not None else None


async def _assert_cancelled(env: Env, run: uuid.UUID) -> None:  # noqa: F811
    row = await env.one(
        """
        SELECT r.status, r.end_reason, r.lease_owner, n.status AS notification,
               (SELECT count(*)::int FROM run_events e
                WHERE e.run_id = r.id AND e.type = 'run.cancelled') AS events
        FROM runs r LEFT JOIN notifications n ON n.run_id = r.id WHERE r.id = %s
        """,
        run,
    )
    assert row == {
        "status": "cancelled",
        "end_reason": "user_cancelled",
        "lease_owner": None,
        "notification": "skipped",
        "events": 1,
    }


# --- Cancel requests must never be lost -------------------------------------------------------


async def test_cancel_requested_run_is_cancelled_by_drain_not_requeued(env: Env) -> None:  # noqa: F811
    ctx, _ = await env.user("drain-cancel")
    run = await env.run(ctx, admit_as=None)
    worker, _ = await _start_holding_worker(env, heartbeat=60)
    await env.execute("UPDATE runs SET cancel_requested_at = now() WHERE id = %s", run)
    assert await worker.drain(timeout_seconds=0.1) == 0
    await _assert_cancelled(env, run)


async def test_cancel_beats_a_clarification_pause(env: Env) -> None:  # noqa: F811
    ctx, hdr = await env.user("pause-cancel")
    run = await env.run(ctx)
    assert (await env.client.post(f"/v1/runs/{run}/cancel", headers=hdr)).status_code == 202
    async with env.pool.connection() as conn:
        paused = await run_clarifications.pause_for_clarification(
            conn, run_id=run, worker_id="w1", prompt="Which Mercury?", options=[]
        )
        await conn.commit()
    assert paused is False
    await _assert_cancelled(env, run)


# --- Queue order with a cap of two ------------------------------------------------------------


async def test_waiting_user_is_not_starved_by_an_earlier_backlog(env: Env) -> None:  # noqa: F811
    alice, _ = await env.user("alice")
    bob, bob_h = await env.user("bob")
    a = [await env.run(alice, admit_as=None) for _ in range(4)]
    assert [await _admit(env), await _admit(env)] == a[:2]  # alone, Alice may use both slots
    b1 = await env.run(bob, admit_as=None)

    async def position() -> Any:
        return (await env.client.get(f"/v1/runs/{b1}", headers=bob_h)).json()["queue_position"]

    assert await position() == 1
    assert await env.complete(a[0])
    async with env.pool.connection() as conn:
        rows = await run_queue.list_queue_positions(conn)
    assert [r["run_id"] for r in rows] == [b1, a[2], a[3]]
    assert [r["queue_position"] for r in rows] == [1, 2, 3]
    assert await position() == 1
    assert await _admit(env) == b1, "the freed slot goes to the user with fewer active runs"


# --- Cap of two holds even when a worker misbehaves -------------------------------------------


async def test_run_is_stopped_by_its_own_worker_at_the_time_limit(env: Env) -> None:  # noqa: F811
    ctx, _ = await env.user("limit")
    run = await env.run(ctx, admit_as=None)
    await env.execute("UPDATE runs SET active_ms = 299900 WHERE id = %s", run)
    stopped = asyncio.Event()

    async def hold(_: RunExecutionContext) -> None:
        try:
            await asyncio.sleep(3600)
        finally:
            stopped.set()

    worker = _worker(env, hold)
    try:
        assert await worker.admit_once() == run
        await asyncio.wait_for(stopped.wait(), 5)

        async def failed() -> bool:
            return await env.status(run) == "failed"

        await _until(failed, "run to fail with a timeout")
        row = await env.one("SELECT end_reason, error FROM runs WHERE id = %s", run)
        assert row["end_reason"] == "timeout"
        assert row["error"]["limit_seconds"] == 300
    finally:
        await worker.drain(timeout_seconds=0.1)


async def test_taking_back_a_lost_run_stops_the_old_attempt_first(env: Env) -> None:  # noqa: F811
    ctx, _ = await env.user("readmit")
    run = await env.run(ctx, admit_as=None)
    live = 0
    peak = 0
    starts = 0

    async def hold(_: RunExecutionContext) -> None:
        nonlocal live, peak, starts
        live += 1
        starts += 1
        peak = max(peak, live)
        try:
            await asyncio.sleep(3600)
        finally:
            live -= 1

    async def started(n: int) -> None:
        async def check() -> bool:
            return starts == n

        await _until(check, f"attempt {n}")

    worker = _worker(env, hold)
    try:
        assert await worker.admit_once() == run
        await started(1)
        # The machine slept past its lease: the leader gave the run back to the queue.
        await env.execute("UPDATE runs SET lease_expires_at = now() - interval '1 second'")
        async with env.pool.connection() as conn:
            await run_queue.sweep_expired_leases(conn)
            await conn.commit()
        assert await worker.admit_once() == run
        await started(2)
        assert peak == 1
        assert worker.active_run_count == 1
        assert await env.status(run) == "running"
    finally:
        await worker.drain(timeout_seconds=0.1)


async def test_worker_stops_a_run_it_cannot_renew(
    env: Env, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    ctx, _ = await env.user("norenew")
    await env.run(ctx, admit_as=None)

    async def db_down(*_: Any, **__: Any) -> tuple[bool, bool]:
        raise OSError("database unreachable")

    monkeypatch.setattr(run_queue, "renew_run_lease", db_down)
    env.settings = env.settings.model_copy(update={"RUN_LEASE_SECONDS": 1})
    worker, stopped = await _start_holding_worker(env, heartbeat=0.1)
    try:
        await asyncio.wait_for(stopped.wait(), 5)
    finally:
        await worker.drain(timeout_seconds=0.1)


async def test_run_admitted_while_shutdown_starts_is_given_back(
    env: Env, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    ctx, _ = await env.user("late")
    run = await env.run(ctx, admit_as=None)
    real = run_queue.admit_next_run
    committed, go_on = asyncio.Event(), asyncio.Event()

    async def slow(conn: Any, **kw: Any) -> Any:
        row = await real(conn, **kw)
        if row is not None:
            await conn.commit()
            committed.set()
            await go_on.wait()
        return row

    monkeypatch.setattr(run_queue, "admit_next_run", slow)

    async def hold(_: RunExecutionContext) -> None:
        await asyncio.sleep(3600)

    worker = _worker(env, hold)
    worker.start()
    await asyncio.wait_for(committed.wait(), 5)
    drain = asyncio.create_task(worker.drain(timeout_seconds=0.1))
    await asyncio.sleep(0)
    go_on.set()
    assert await asyncio.wait_for(drain, 10) == 1
    row = await env.one("SELECT status, queued_reason FROM runs WHERE id = %s", run)
    assert row == {"status": "queued", "queued_reason": "resume_drain"}


# --- Finished answers must be saved -----------------------------------------------------------


async def test_a_long_answer_is_saved_even_when_too_big_for_an_event(env: Env) -> None:  # noqa: F811
    ctx, hdr = await env.user("long")
    run = await env.run(ctx)
    text = "x" * (events_repo.MAX_EVENT_PAYLOAD_BYTES + 1)
    answer = {**ANSWER, "sections": [{"heading": "h", "claims": [{"text": text}]}]}
    async with env.pool.connection() as conn:
        assert await run_endings.complete_run(
            conn, run_id=run, end_reason="answered", answer_payload=answer, worker_id="w1"
        )
        await conn.commit()
    detail = (await env.client.get(f"/v1/runs/{run}", headers=hdr)).json()
    assert detail["status"] == "completed"
    assert detail["answer"]["sections"][0]["claims"][0]["text"] == text
    ready = next(e for e in detail["events"] if e["type"] == "answer.ready")
    assert ready["payload"] == {"summary": "Done.", "truncated": True}


async def test_request_id_rejects_a_trailing_newline(env: Env) -> None:  # noqa: F811
    _, hdr = await env.user("newline")
    body = {"request_id": "abc\n", "question": "What is Mars?"}
    resp = await env.client.post("/v1/runs", headers=hdr, json=body)
    assert resp.status_code == 422
    assert (await env.one("SELECT count(*) AS n FROM runs"))["n"] == 0
