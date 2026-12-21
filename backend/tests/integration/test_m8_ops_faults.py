"""M8: SPA/config serving, alert evaluator, SMTP-down fault, cross-process kill -9 resume."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.integration.test_m4_runs_worker_sse_notif import (
    _make_settings,
    _reset_tables,
    _seed_verified_user,
)
from wikiwoowoo.api.app import create_app
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.pools import DatabasePools, create_app_pool
from wikiwoowoo.db.repos import run_queue, run_submission
from wikiwoowoo.worker.alerts import AlertNotifier, evaluate_alerts
from wikiwoowoo.worker.emails import dispatch_email_batch

pytestmark = pytest.mark.integration

CRASH_WORKER = Path(__file__).resolve().parents[1] / "fixtures" / "crash_worker.py"


@pytest.mark.asyncio
async def test_spa_fallback_and_public_config(
    test_db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>spa</html>")
    (tmp_path / "assets" / "a.js").write_text("console.log(1)")
    (tmp_path.parent / "secret.txt").write_text("nope")
    monkeypatch.setenv("WK_STATIC_DIR", str(tmp_path))
    settings = _make_settings(
        test_db_url, CAPTCHA_ENABLED=True, TURNSTILE_SITE_KEY="site-key-1", REGISTRATION_MODE="open"
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as c:
            assert "spa" in (await c.get("/chats/abc")).text
            assert (await c.get("/assets/a.js")).text == "console.log(1)"
            assert (await c.get("/healthz")).json()["status"] == "ok"
            assert (await c.get("/v1/nope")).status_code == 404
            assert "spa" in (await c.get("/%2e%2e/secret.txt")).text  # no traversal
            cfg = (await c.get("/v1/config")).json()
            assert cfg == {
                "turnstile_site_key": "site-key-1",
                "registration_mode": "open",
                "email_verification": True,
            }


@pytest.mark.asyncio
async def test_alert_evaluator_and_cooldown(test_db_url: str) -> None:
    settings = _make_settings(test_db_url, GLOBAL_DAILY_SPEND_CAP_USD=Decimal("10"))
    pool = create_app_pool(test_db_url, max_size=2, name="m8-alerts")
    pools = DatabasePools(app_pool=pool)
    await pools.open()
    try:
        await _reset_tables(pool)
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


@pytest.mark.asyncio
async def test_smtp_down_retries_then_recovers(test_db_url: str) -> None:
    settings = _make_settings(test_db_url)
    pool = create_app_pool(test_db_url, max_size=2, name="m8-smtp")
    pools = DatabasePools(app_pool=pool)
    await pools.open()
    try:
        await _reset_tables(pool)
        async with pool.connection() as conn:
            uid, _ = await _seed_verified_user(conn, email="smtp-m8@example.com")
            eid = new_uuid7()
            await conn.execute(
                "INSERT INTO outbound_emails (id, user_id, kind, to_address, subject, body_text,"
                " status) VALUES (%s, %s, 'operator_alert', 'x@example.com', 's', 'b', 'queued')",
                (eid, uid),
            )
            await conn.commit()

            async def down(*_a: Any, **_k: Any) -> None:
                raise ConnectionRefusedError("smtp down")

            st = await dispatch_email_batch(conn, settings, worker_id="w", send_fn=down)
            assert st["retry_wait"] == 1 and st["failed"] == 0
            row = await (
                await conn.execute(
                    "SELECT status, attempts, next_attempt_at > now() AS later "
                    "FROM outbound_emails WHERE id = %s",
                    (eid,),
                )
            ).fetchone()
            assert row is not None
            assert row["status"] == "retry_wait" and row["later"] and row["attempts"] == 1

            await conn.execute(
                "UPDATE outbound_emails SET next_attempt_at = now() - interval '1 second' "
                "WHERE id = %s",
                (eid,),
            )
            await conn.commit()

            async def ok(*_a: Any, **_k: Any) -> None:
                return None

            st = await dispatch_email_batch(conn, settings, worker_id="w", send_fn=ok)
            assert st["sent"] == 1
    finally:
        await pools.close()


def _spawn(mode: str, ready: Path, url: str) -> subprocess.Popen[bytes]:
    env = {**os.environ, "WK_TEST_DB_URL": url}
    return subprocess.Popen(  # noqa: S603
        [sys.executable, str(CRASH_WORKER), mode, str(ready)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


async def _until(pred: Any, limit: float, what: str) -> Any:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        val = await pred()
        if val:
            return val
        await asyncio.sleep(0.25)
    raise AssertionError(f"timeout waiting for {what}")


@pytest.mark.asyncio
async def test_kill9_worker_resumes_from_checkpoint_without_double_spend(
    test_db_url: str, tmp_path: Path
) -> None:
    pool = create_app_pool(test_db_url, max_size=3, name="m8-kill")
    pools = DatabasePools(app_pool=pool)
    await pools.open()
    procs: list[subprocess.Popen[bytes]] = []
    try:
        await _reset_tables(pool)
        async with pool.connection() as conn:
            _, ctx = await _seed_verified_user(conn, email="kill-m8@example.com")
            sub, _created = await run_submission.submit_run(
                conn,
                ctx,
                request_id="kill-1",
                question="What is Mars?",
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
            await conn.commit()
        run_id = uuid.UUID(str(sub["run_id"] if "run_id" in sub else sub["id"]))

        ready = tmp_path / "ready"
        p1 = _spawn("hold", ready, test_db_url)
        procs.append(p1)
        await _until(lambda: asyncio.sleep(0, ready.exists()), 60, "worker 1 past spend node")
        p1.kill()  # kill -9 equivalent (TerminateProcess on Windows)
        p1.wait(timeout=10)

        async with pool.connection() as conn:
            await conn.execute(
                "UPDATE runs SET lease_expires_at = now() - interval '1 second' WHERE id = %s",
                (run_id,),
            )
            res = await run_queue.sweep_expired_leases(conn)
            await conn.commit()
            assert res["requeued"] == 1

        p2 = _spawn("finish", tmp_path / "unused", test_db_url)
        procs.append(p2)

        async def done() -> Any:
            async with pool.connection() as conn:
                r = await (
                    await conn.execute(
                        "SELECT status, attempts FROM runs WHERE id = %s", (run_id,)
                    )
                ).fetchone()
                await conn.commit()
            return r if r and r["status"] == "completed" else None

        row = await _until(done, 60, "run completion on worker 2")
        assert row["attempts"] == 2
        async with pool.connection() as conn:
            led = await (
                await conn.execute(
                    "SELECT count(*)::int AS n, max(attempts)::int AS att FROM budget_ledger "
                    "WHERE run_id = %s AND kind = 'search'",
                    (run_id,),
                )
            ).fetchone()
            await conn.commit()
        assert led is not None
        # spend node ran once: one ledger row, settled once (not re-executed after resume)
        assert led["n"] == 1 and led["att"] == 1
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
        await pools.close()
