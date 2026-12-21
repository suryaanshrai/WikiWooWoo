"""Maintenance leader: jobs must not block each other, hold locks, or run twice (ADR-009)."""

from __future__ import annotations

import uuid
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from tests.integration.test_guards import Env, _until, env  # noqa: F401
from wikiwoowoo.db.repos import notifications as notif_repo
from wikiwoowoo.worker import leader as leader_mod
from wikiwoowoo.worker.leader import LEADER_LOCK_KEY, MaintenanceLeader

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _leader(env: Env, **settings: Any) -> MaintenanceLeader:  # noqa: F811
    return MaintenanceLeader(
        pool=env.pool, db_url=env.db_url, settings=env.settings.model_copy(update=settings)
    )


async def test_one_failing_job_does_not_stop_the_lease_sweep(
    env: Env, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    ctx, _ = await env.user("poison")
    run = await env.run(ctx)
    await env.execute("UPDATE runs SET lease_expires_at = now() - interval '5 seconds'")

    async def boom(*_: Any, **__: Any) -> int:
        raise ValueError("a notification that cannot be rendered")

    monkeypatch.setattr(notif_repo, "escalate_due_browser_notifications", boom)
    leader = _leader(env)
    leader.start()
    try:

        async def requeued() -> bool:
            return await env.status(run) == "queued"

        await _until(requeued, "the abandoned run to be requeued")
        assert leader.is_leader is True
    finally:
        await leader.stop()


async def test_expired_clarification_is_saved_before_slow_alerts(
    env: Env, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    ctx, _ = await env.user("slow-alert")
    run = await env.run(ctx)
    await env.ask(run)
    await env.execute("UPDATE clarifications SET expires_at = now() - interval '1 second'")
    seen: list[str] = []

    async def slow_alert(*_: Any, **__: Any) -> bool:
        seen.append(await env.status(run))  # another connection sees only committed work
        return True

    monkeypatch.setattr(leader_mod, "ping_heartbeat", slow_alert)
    async with env.pool.connection() as conn:
        await _leader(env).run_60s_jobs(conn)
        await conn.commit()
    assert seen == ["cancelled"]


async def test_leader_steps_down_when_it_loses_the_lock(env: Env) -> None:  # noqa: F811
    leader = _leader(env)
    leader.start()
    async with await psycopg.AsyncConnection.connect(env.db_url, autocommit=True) as rival:
        try:

            async def elected() -> bool:
                return leader.is_leader

            await _until(elected, "leader election")
            await rival.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_locks l JOIN pg_database d "
                "ON d.oid = l.database WHERE l.locktype = 'advisory' AND l.objid = %s "
                "AND l.granted AND d.datname = current_database()",
                (LEADER_LOCK_KEY,),
            )
            await rival.execute("SELECT pg_advisory_lock(%s)", (LEADER_LOCK_KEY,))

            async def stepped_down() -> bool:
                return not leader.is_leader

            await _until(stepped_down, "the old leader to step down")
        finally:
            await leader.stop()


async def test_daily_job_reaches_every_old_run_and_clears_old_auth_rows(env: Env) -> None:  # noqa: F811
    ctx, _ = await env.user("old")
    done = await env.run(ctx)
    assert await env.complete(done)
    # Runs already pruned must not hide the ones that still hold data.
    async with env.pool.connection() as conn:
        for i in range(205):
            await conn.execute(
                """
                INSERT INTO runs (id, user_id, chat_id, chat_ordinal, request_id,
                    request_fingerprint, submitted_via, question, mode, preset_id, models,
                    embedding_model, interactive, flow_version, status, end_reason, queue_ts,
                    cost_cap_usd, finished_at)
                SELECT %s, user_id, chat_id, %s, %s, request_fingerprint, submitted_via, question,
                    mode, preset_id, models, embedding_model, interactive, flow_version,
                    'completed', 'answered', queue_ts, cost_cap_usd, now() - interval '99 days'
                FROM runs WHERE id = %s
                """,
                (uuid.uuid4(), i + 10, f"old-{i}", done),
            )
        await conn.execute(
            "UPDATE runs SET finished_at = now() - interval '90 days' WHERE id = %s", (done,)
        )
        await conn.execute(
            "INSERT INTO budget_ledger (run_id, kind, unit_key, state, result)"
            " VALUES (%s, 'search', 'k', 'succeeded', %s)",
            (done, Jsonb({"hits": 1})),
        )
        for age in ("3 days", "1 hour"):
            await conn.execute(
                "INSERT INTO rate_counters (subject, bucket, window_start, count)"
                " VALUES ('s', 'b', now() - %s::interval, 1)",
                (age,),
            )
        for table in ("email_verifications", "password_resets"):
            email = ", email" if table == "email_verifications" else ""
            for age in ("8 days", "1 day"):
                await conn.execute(
                    f"INSERT INTO {table} (id, user_id, token_hash, created_at, expires_at{email})"  # noqa: S608
                    f" VALUES (%s, %s, %s, now() - %s::interval, now(){', %s' if email else ''})",
                    (uuid.uuid4(), ctx.user_id, uuid.uuid4().bytes, age)
                    + (("old@example.com",) if email else ()),
                )
        for age in ("31 days", "1 day"):
            await conn.execute(
                "INSERT INTO auth_sessions (id, user_id, family_id, refresh_hash,"
                " idle_expires_at, expires_at)"
                " VALUES (%s, %s, %s, %s, now(), now() - %s::interval)",
                (uuid.uuid4(), ctx.user_id, uuid.uuid4(), uuid.uuid4().bytes, age),
            )
        await conn.commit()

    async with env.pool.connection() as conn:
        res = await _leader(env).run_daily_maintenance(conn)
        await conn.commit()
    assert res["pruned_runs"] == 1
    left = await env.one("SELECT result FROM budget_ledger WHERE run_id = %s", done)
    assert left["result"] is None
    for table in ("rate_counters", "email_verifications", "password_resets", "auth_sessions"):
        row = await env.one(f"SELECT count(*)::int AS n FROM {table}")  # noqa: S608
        assert row["n"] == 1, table


async def test_disabling_a_user_cancels_their_waiting_runs(env: Env) -> None:  # noqa: F811
    ctx, _ = await env.user("banned")
    other, _ = await env.user("fine")
    paused = await env.run(ctx)
    await env.ask(paused)
    queued = await env.run(ctx, admit_as=None)
    kept = await env.run(other, admit_as=None)
    await env.execute("UPDATE users SET status = 'disabled' WHERE id = %s", ctx.user_id)
    async with env.pool.connection() as conn:
        await _leader(env).run_10s_jobs(conn)
        await conn.commit()
    for run in (paused, queued):
        row = await env.one("SELECT status, end_reason FROM runs WHERE id = %s", run)
        assert row == {"status": "cancelled", "end_reason": "operator_cancelled"}
    clar = await env.one("SELECT status FROM clarifications WHERE run_id = %s", paused)
    assert clar["status"] == "cancelled"
    assert await env.status(kept) == "queued"


async def test_a_failed_job_is_reported_so_it_can_be_retried(env: Env) -> None:  # noqa: F811
    """The daily job marks its day as done only after a success."""
    leader = _leader(env)
    calls = 0

    async def flaky(_: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("db restart")

    assert await leader._run_job(flaky) is False
    assert await leader._run_job(flaky) is True
