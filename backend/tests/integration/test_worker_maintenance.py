"""Maintenance jobs: timeouts, clean-up, alerts, and only one leader."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from tests.integration.helpers import (
    Env,
    make_settings,
    reset_tables,
    seed_verified_user,
    wait_until,
)
from wikiwoowoo.db.pools import DatabasePools, create_app_pool
from wikiwoowoo.db.repos import notifications as notif_repo
from wikiwoowoo.db.repos import run_clarifications, run_queue, run_submission
from wikiwoowoo.worker import leader as leader_mod
from wikiwoowoo.worker.alerts import AlertNotifier, evaluate_alerts
from wikiwoowoo.worker.leader import LEADER_LOCK_KEY, MaintenanceLeader

pytestmark = pytest.mark.integration


async def test_unanswered_overlong_and_crashing_runs_are_ended(test_db_url: str) -> None:
    settings = make_settings(
        test_db_url,
        RUN_MAX_ACTIVE_SECONDS_FAST=300,
        RUN_MAX_ACTIVE_SECONDS_DETAILED=900,
    )
    pool = create_app_pool(test_db_url, max_size=10, name="wk-m4-leader")
    pools = DatabasePools(app_pool=pool)
    await pools.open()
    try:
        await reset_tables(pool)
        leader = MaintenanceLeader(pool=pool, db_url=test_db_url, settings=settings)

        async with pool.connection() as conn:
            _, ctx = await seed_verified_user(conn, email="lead@example.com")
            # First run: nobody answers the clarification.
            s1, _ = await run_submission.submit_run(
                conn,
                ctx,
                request_id="clar-exp-1",
                question="Tell me about Mercury?",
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
            r1_id: uuid.UUID = s1["run_id"]
            await run_queue.admit_next_run(conn, worker_id="w-l")
            paused = await run_clarifications.pause_for_clarification(
                conn,
                run_id=r1_id,
                worker_id="w-l",
                prompt="Which Mercury?",
                options=[
                    {"option_id": "o1", "label": "Planet"},
                    {"option_id": "o2", "label": "Element"},
                ],
                ttl=timedelta(hours=3),
            )
            assert paused is True
            await conn.execute(
                """
                UPDATE clarifications SET expires_at = now() + interval '20 minutes'
                WHERE run_id = %s
                """,
                (r1_id,),
            )
            res_rem = await leader.run_60s_jobs(conn)
            assert res_rem["reminded"] == 1
            assert res_rem["expired"] == 0
            # The reminder is shown in the browser only.
            assert (
                await (
                    await conn.execute("SELECT 1 FROM notifications WHERE run_id = %s", (r1_id,))
                ).fetchone()
                is None
            )

            await conn.execute(
                """
                UPDATE clarifications SET expires_at = now() - interval '1 minute'
                WHERE run_id = %s
                """,
                (r1_id,),
            )
            # A checkpoint row, to see that it is deleted.
            await conn.execute(
                """
                INSERT INTO checkpoints (
                    thread_id, checkpoint_ns, checkpoint_id, checkpoint, metadata
                )
                VALUES (%s, '', 'cp-1', '{}'::jsonb, '{}'::jsonb)
                """,
                (str(r1_id),),
            )
            res_exp = await leader.run_60s_jobs(conn)
            assert res_exp["expired"] == 1

            r1_row = await (
                await conn.execute("SELECT status, end_reason FROM runs WHERE id = %s", (r1_id,))
            ).fetchone()
            assert r1_row is not None
            assert r1_row["status"] == "cancelled"
            assert r1_row["end_reason"] == "inactivity_timeout"
            assert (
                await (
                    await conn.execute(
                        "SELECT 1 FROM checkpoints WHERE thread_id = %s", (str(r1_id),)
                    )
                ).fetchone()
                is None
            )
            assert (
                await (
                    await conn.execute(
                        "SELECT status FROM notifications WHERE run_id = %s", (r1_id,)
                    )
                ).fetchone()
            )["status"] == "pending_browser"  # type: ignore[index]

            # Second run: active for longer than the limit of fast mode.
            s2, _ = await run_submission.submit_run(
                conn,
                ctx,
                request_id="rel5-1",
                question="Long fast run?",
                mode="fast",
                interactive=False,
                chat_id=None,
                preset_id="fast-p6-v1",
                models={},
                embedding_model="openai:text-embedding-3-small",
                cost_cap_usd=Decimal("0.50"),
                default_daily_quota=20,
                global_daily_cap_usd=Decimal("50.00"),
            )
            r2_id: uuid.UUID = s2["run_id"]
            await run_queue.admit_next_run(conn, worker_id="w-l")
            await conn.execute("UPDATE runs SET active_ms = 310000 WHERE id = %s", (r2_id,))
            # Third run: its worker has crashed three times.
            s3, _ = await run_submission.submit_run(
                conn,
                ctx,
                request_id="crash-3",
                question="Crash looping run?",
                mode="fast",
                interactive=False,
                chat_id=None,
                preset_id="fast-p6-v1",
                models={},
                embedding_model="openai:text-embedding-3-small",
                cost_cap_usd=Decimal("0.50"),
                default_daily_quota=20,
                global_daily_cap_usd=Decimal("50.00"),
            )
            r3_id: uuid.UUID = s3["run_id"]
            await run_queue.admit_next_run(conn, worker_id="w-l")
            await conn.execute(
                """
                UPDATE runs
                SET attempts = 3, lease_expires_at = now() - interval '10 seconds'
                WHERE id = %s
                """,
                (r3_id,),
            )
            res_10 = await leader.run_10s_jobs(conn)
            await conn.commit()

            assert res_10["timed_out"] == 1
            assert res_10["leases"]["crash_loop"] == 1

            r2_st = await (
                await conn.execute("SELECT status, end_reason FROM runs WHERE id = %s", (r2_id,))
            ).fetchone()
            assert r2_st["status"] == "failed" and r2_st["end_reason"] == "timeout"  # type: ignore[index]

            r3_st = await (
                await conn.execute("SELECT status, end_reason FROM runs WHERE id = %s", (r3_id,))
            ).fetchone()
            assert r3_st["status"] == "failed" and r3_st["end_reason"] == "crash_loop"  # type: ignore[index]
    finally:
        await pools.close()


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

        await wait_until(requeued, "leader to requeue the abandoned run", limit=10)
        assert leader.is_leader is True
    finally:
        await leader.stop()


async def test_an_alert_is_sent_once_per_cooldown(test_db_url: str) -> None:
    settings = make_settings(test_db_url, GLOBAL_DAILY_SPEND_CAP_USD=Decimal("10"))
    pool = create_app_pool(test_db_url, max_size=2, name="m8-alerts")
    pools = DatabasePools(app_pool=pool)
    await pools.open()
    try:
        await reset_tables(pool)
        async with pool.connection() as conn:
            assert await evaluate_alerts(conn, settings) == []
            await conn.execute(
                "INSERT INTO daily_spend (day, spent_usd, reserved_usd) "
                "VALUES (current_date, 8.5, 0) ON CONFLICT (day) DO UPDATE SET spent_usd = 8.5"
            )
            await conn.execute(
                "INSERT INTO worker_heartbeats (worker_id, last_seen_at, active_runs) "
                "VALUES ('dead', now() - interval '10 minutes', 0)"
            )
            await conn.commit()
            names = {a.name for a in await evaluate_alerts(conn, settings)}
            assert names == {"GlobalSpendCapApproaching", "WorkerHeartbeatMissed"}
            await conn.execute(
                "UPDATE service_flags SET value = 'true'::jsonb WHERE key = 'spend_capped'"
            )
            await conn.commit()
            alerts = await evaluate_alerts(conn, settings)
            assert "GlobalSpendCapHit" in {a.name for a in alerts}

        sent: list[str] = []

        async def fake_send(*_a: Any, subject: str, **_k: Any) -> None:
            sent.append(subject)

        notifier = AlertNotifier(
            settings.model_copy(update={"OPS_ALERT_EMAIL": "ops@example.com"}), fake_send
        )
        assert len(await notifier.notify(alerts)) == len(alerts)
        assert await notifier.notify(alerts) == []  # cooldown
        assert len(sent) == len(alerts)
    finally:
        await pools.close()


def _leader(env: Env, **settings: Any) -> MaintenanceLeader:
    return MaintenanceLeader(
        pool=env.pool, db_url=env.db_url, settings=env.settings.model_copy(update=settings)
    )


async def test_one_failing_job_does_not_stop_the_lease_sweep(
    env: Env, monkeypatch: pytest.MonkeyPatch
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

        await wait_until(requeued, "the abandoned run to be requeued")
        assert leader.is_leader is True
    finally:
        await leader.stop()


async def test_expired_clarification_is_saved_before_slow_alerts(
    env: Env, monkeypatch: pytest.MonkeyPatch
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


async def test_leader_steps_down_when_it_loses_the_lock(env: Env) -> None:
    leader = _leader(env)
    leader.start()
    async with await psycopg.AsyncConnection.connect(env.db_url, autocommit=True) as rival:
        try:

            async def elected() -> bool:
                return leader.is_leader

            await wait_until(elected, "leader election")
            await rival.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_locks l JOIN pg_database d "
                "ON d.oid = l.database WHERE l.locktype = 'advisory' AND l.objid = %s "
                "AND l.granted AND d.datname = current_database()",
                (LEADER_LOCK_KEY,),
            )
            await rival.execute("SELECT pg_advisory_lock(%s)", (LEADER_LOCK_KEY,))

            async def stepped_down() -> bool:
                return not leader.is_leader

            await wait_until(stepped_down, "the old leader to step down")
        finally:
            await leader.stop()


async def test_daily_job_reaches_every_old_run_and_clears_old_auth_rows(env: Env) -> None:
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


async def test_disabling_a_user_cancels_their_waiting_runs(env: Env) -> None:
    ctx, _ = await env.user("banned")
    other, _ = await env.user("fine")
    paused = await env.run(ctx)
    await env.ask(paused)
    queued = await env.run(ctx, admit_as=None)
    kept = await env.run(other, admit_as=None)
    await env.execute("UPDATE users SET status = 'disabled' WHERE id = %s", ctx.user_id)
    async with env.pool.connection() as conn:
        await _leader(env, BROWSER_ACK_SECONDS=300).run_10s_jobs(conn)
        await conn.commit()
    for run in (paused, queued):
        row = await env.one("SELECT status, end_reason FROM runs WHERE id = %s", run)
        assert row == {"status": "cancelled", "end_reason": "operator_cancelled"}
        ack = await env.one(
            "SELECT browser_deadline_at > now() + interval '200 seconds' AS late"
            " FROM notifications WHERE run_id = %s",
            run,
        )
        assert ack["late"]
    clar = await env.one("SELECT status FROM clarifications WHERE run_id = %s", paused)
    assert clar["status"] == "cancelled"
    assert await env.status(kept) == "queued"


async def test_a_failed_job_is_reported_so_it_can_be_retried(env: Env) -> None:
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
