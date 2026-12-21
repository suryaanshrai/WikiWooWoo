"""Integration tests for M4 against Postgres 16 + pgvector and Mailpit."""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import aiosmtplib
import httpx
import pytest
import schemathesis
from psycopg import AsyncConnection

from wikiwoowoo.api.app import create_app
from wikiwoowoo.api.selftest import sign_selftest_header
from wikiwoowoo.auth.passwords import hash_password
from wikiwoowoo.core.config import SecretsBundle, Settings
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.pools import DatabasePools, create_app_pool
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import run_clarifications, run_endings, run_queue, run_submission
from wikiwoowoo.worker.emails import dispatch_email_batch
from wikiwoowoo.worker.leader import MaintenanceLeader
from wikiwoowoo.worker.runner import RunExecutionContext, RunWorker

pytestmark = pytest.mark.integration

MAILPIT_API_URL = os.environ.get("WK_TEST_MAILPIT_URL", "http://127.0.0.1:8025")
MAILPIT_SMTP_HOST = os.environ.get("WK_TEST_SMTP_HOST", "127.0.0.1")
MAILPIT_SMTP_PORT = int(os.environ.get("WK_TEST_SMTP_PORT", "1025"))


def _make_settings(db_url: str, **overrides: Any) -> Settings:
    secrets = SecretsBundle(
        db_app_url=db_url,
        jwt_signing_key="m4-test-jwt-signing-key-32-bytes-ok!",
        token_pepper="m4-test-token-pepper-32-bytes-ok!",
        selftest_key="m4-test-selftest-key-32-bytes-ok!",
    )
    defaults: dict[str, Any] = {
        "PUBLIC_BASE_URL": "https://research.example.com",
        "GLOBAL_DAILY_SPEND_CAP_USD": Decimal("50.00"),
        "WIKIMEDIA_USER_AGENT_CONTACT": "test@example.com",
        "SMTP_HOST": MAILPIT_SMTP_HOST,
        "SMTP_PORT": MAILPIT_SMTP_PORT,
        "SMTP_FROM": "noreply@example.com",
        "SMTP_TLS_MODE": "none",
        "CAPTCHA_ENABLED": False,
        "EMAIL_VERIFICATION_ENABLED": True,
        "LANGFUSE_ENABLED": False,
        "TAVILY_FALLBACK_ENABLED": False,
        "BROWSER_ACK_SECONDS": 30,
        "SUBMIT_PER_MIN": 100,
        "USER_DAILY_RUN_QUOTA": 20,
        "GLOBAL_MAX_ACTIVE_RUNS": 2,
        "PER_USER_MAX_ACTIVE_RUNS": 2,
        "RUN_LEASE_SECONDS": 60,
        "RUN_HEARTBEAT_SECONDS": 1,
        "secrets": secrets,
    }
    defaults.update(overrides)
    return Settings(**defaults)


async def _reset_tables(pool: Any) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            """
            TRUNCATE notifications, outbound_emails, answer_claims, citations, answers,
                     run_events, clarifications, sub_questions, run_articles, run_evidence,
                     run_topics, topics, budget_ledger, llm_usage, daily_spend, runs, chats,
                     rate_counters, auth_sessions, personal_tokens, email_verifications,
                     password_resets, users, worker_heartbeats, checkpoint_writes,
                     checkpoint_blobs, checkpoints
            CASCADE
            """
        )
        await conn.execute(
            """
            INSERT INTO service_flags (key, value, updated_at)
            VALUES ('spend_capped', 'false'::jsonb, now()),
                   ('admission_paused', 'false'::jsonb, now())
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
            """
        )
        await conn.commit()


async def _seed_verified_user(
    conn: AsyncConnection[Any],
    *,
    email: str,
    status: str = "active",
    daily_quota: int = 20,
) -> tuple[uuid.UUID, UserContext]:
    uid = new_uuid7()
    verified_at = datetime.now(UTC) if status == "active" else None
    await conn.execute(
        """
        INSERT INTO users (id, email, email_verified_at, password_hash, status, daily_run_quota)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (uid, email, verified_at, hash_password("SecurePassphrase123!"), status, daily_quota),
    )
    ctx = UserContext(
        user_id=uid,
        auth_via="session",
        scopes=frozenset({"runs:write", "runs:read", "stream"}),
        session_id=new_uuid7(),
    )
    return uid, ctx


def _auth_headers(app: Any, ctx: UserContext) -> dict[str, str]:
    token = app.state.wk.jwt_manager.issue(
        user_id=ctx.user_id,
        session_family_id=ctx.session_id or new_uuid7(),
    )
    return {"Authorization": f"Bearer {token}"}


async def _wait_for_mailpit(to_email: str, *, timeout_s: float = 5.0) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout_s
    async with httpx.AsyncClient(timeout=5.0) as client:
        while asyncio.get_running_loop().time() < deadline:
            resp = await client.get(
                f"{MAILPIT_API_URL}/api/v1/search", params={"query": f'to:"{to_email}"'}
            )
            resp.raise_for_status()
            for msg in resp.json().get("messages", []):
                if any(r.get("Address", "").lower() == to_email.lower() for r in msg.get("To", [])):
                    detail = await client.get(f"{MAILPIT_API_URL}/api/v1/message/{msg['ID']}")
                    detail.raise_for_status()
                    data: dict[str, Any] = detail.json()
                    return data
            await asyncio.sleep(0.1)
    raise AssertionError(f"Email to {to_email} did not arrive in Mailpit within {timeout_s}s")


@pytest.mark.asyncio
async def test_20x_dup_request_id_and_submit_guards(test_db_url: str) -> None:
    settings = _make_settings(test_db_url, SUBMIT_PER_MIN=100, USER_DAILY_RUN_QUOTA=2)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        pool = app.state.wk.pools.app_pool
        await _reset_tables(pool)
        async with pool.connection() as conn:
            _, ctx_a = await _seed_verified_user(conn, email="a-m4@example.com", daily_quota=2)
            _, ctx_b = await _seed_verified_user(conn, email="b-m4@example.com")
            _, ctx_u = await _seed_verified_user(
                conn, email="unv-m4@example.com", status="unverified"
            )
            await conn.commit()

        hdr_a = _auth_headers(app, ctx_a)
        hdr_b = _auth_headers(app, ctx_b)
        hdr_u = _auth_headers(app, ctx_u)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Unverified -> 403
            r_unv = await client.post(
                "/v1/runs",
                headers=hdr_u,
                json={"request_id": "req-unv", "question": "What is Mars?"},
            )
            assert r_unv.status_code == 403
            assert r_unv.json()["error"]["code"] == "email_unverified"

            # 20x concurrent identical request_id -> strictly 1x 201 and 19x 200
            body = {
                "request_id": "req-dup-20x",
                "question": "Compare Apple Inc. and Microsoft founding dates.",
                "mode": "fast",
                "interactive": True,
            }
            responses = await asyncio.gather(
                *[client.post("/v1/runs", headers=hdr_a, json=body) for _ in range(20)]
            )
            statuses = [r.status_code for r in responses]
            assert statuses.count(201) == 1
            assert statuses.count(200) == 19
            run_ids = {r.json()["run_id"] for r in responses}
            assert len(run_ids) == 1
            run_id = next(iter(run_ids))
            chat_id = responses[0].json()["chat_id"]

            # Different fingerprint with same request_id -> 409 request_id_conflict
            r_conf = await client.post(
                "/v1/runs",
                headers=hdr_a,
                json={**body, "question": "Different question text entirely."},
            )
            assert r_conf.status_code == 409
            assert r_conf.json()["error"]["code"] == "request_id_conflict"

            # Foreign user -> 404 (MU-1)
            r_foreign = await client.get(f"/v1/runs/{run_id}", headers=hdr_b)
            assert r_foreign.status_code == 404

            # Second distinct run consumes quota (2/2), third hits 429 daily_quota_exceeded
            r2 = await client.post(
                "/v1/runs",
                headers=hdr_a,
                json={"request_id": "req-2", "question": "What is Jupiter?", "chat_id": chat_id},
            )
            assert r2.status_code == 201
            r3 = await client.post(
                "/v1/runs",
                headers=hdr_a,
                json={"request_id": "req-3", "question": "What is Saturn?"},
            )
            assert r3.status_code == 429
            assert r3.json()["error"]["code"] == "daily_quota_exceeded"
            assert int(r3.headers["Retry-After"]) >= 1

            # Archive chat -> 409 chat_archived
            r_arch = await client.patch(
                f"/v1/chats/{chat_id}", headers=hdr_a, json={"status": "archived"}
            )
            assert r_arch.status_code == 200
            r_on_arch = await client.post(
                "/v1/runs",
                headers=hdr_b,
                json={"request_id": "req-arch", "question": "Check archived.", "chat_id": chat_id},
            )
            assert r_on_arch.status_code == 404  # B doesn't own A's chat

            async with pool.connection() as conn:
                await conn.execute(
                    "UPDATE users SET daily_run_quota = 10 WHERE id = %s", (ctx_a.user_id,)
                )
                await conn.commit()
            r_a_arch = await client.post(
                "/v1/runs",
                headers=hdr_a,
                json={"request_id": "req-a-arch", "question": "On archived.", "chat_id": chat_id},
            )
            assert r_a_arch.status_code == 409
            assert r_a_arch.json()["error"]["code"] == "chat_archived"

            # Global spend_capped -> 503 service_capacity_reached
            async with pool.connection() as conn:
                await conn.execute(
                    """
                    UPDATE service_flags SET value = 'true'::jsonb, updated_at = now()
                    WHERE key = 'spend_capped'
                    """
                )
                await conn.commit()
            r_cap = await client.post(
                "/v1/runs",
                headers=hdr_b,
                json={"request_id": "req-cap", "question": "Should get 503."},
            )
            assert r_cap.status_code == 503
            assert r_cap.json()["error"]["code"] == "service_capacity_reached"


@pytest.mark.asyncio
async def test_two_worker_caps_and_drain(test_db_url: str, tmp_path: Path) -> None:
    settings = _make_settings(
        test_db_url,
        GLOBAL_MAX_ACTIVE_RUNS=2,
        PER_USER_MAX_ACTIVE_RUNS=1,  # below the global cap, so each cap is seen on its own
        RUN_HEARTBEAT_SECONDS=1,
    )
    pool = create_app_pool(test_db_url, max_size=15, name="wk-m4-caps")
    pools = DatabasePools(app_pool=pool)
    await pools.open()
    try:
        await _reset_tables(pool)
        async with pool.connection() as conn:
            _, ctx_a = await _seed_verified_user(conn, email="cap-a@example.com")
            _, ctx_b = await _seed_verified_user(conn, email="cap-b@example.com")
            _, ctx_c = await _seed_verified_user(conn, email="cap-c@example.com")
            for i in range(5):
                await run_submission.submit_run(
                    conn,
                    ctx_a,
                    request_id=f"cap-a-{i}",
                    question=f"Question A {i}?",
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
            for i, ctx in enumerate((ctx_b, ctx_c)):
                await run_submission.submit_run(
                    conn,
                    ctx,
                    request_id=f"cap-b-{i}",
                    question=f"Question B {i}?",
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

        release = asyncio.Event()
        full = asyncio.Event()
        max_global_seen = 0
        max_per_user_seen: dict[uuid.UUID, int] = {}
        active_now: dict[uuid.UUID, uuid.UUID] = {}
        lock = asyncio.Lock()

        async def hold_executor(ctx: RunExecutionContext) -> None:
            nonlocal max_global_seen
            uid: uuid.UUID = ctx.run_row["user_id"]
            async with lock:
                active_now[ctx.run_id] = uid
                max_global_seen = max(max_global_seen, len(active_now))
                if len(active_now) == 2:
                    full.set()
                u_cnt = sum(1 for v in active_now.values() if v == uid)
                max_per_user_seen[uid] = max(max_per_user_seen.get(uid, 0), u_cnt)
            try:
                await release.wait()
            finally:
                async with lock:
                    active_now.pop(ctx.run_id, None)

        w1 = RunWorker(
            pool=pool,
            db_url=test_db_url,
            settings=settings,
            executor=hold_executor,
            worker_id="w1",
            poll_interval_seconds=0.1,
            heartbeat_interval_seconds=0.5,
            heartbeat_file=tmp_path / "hb1",
        )
        w2 = RunWorker(
            pool=pool,
            db_url=test_db_url,
            settings=settings,
            executor=hold_executor,
            worker_id="w2",
            poll_interval_seconds=0.1,
            heartbeat_interval_seconds=0.5,
            heartbeat_file=tmp_path / "hb2",
        )
        w1.start()
        w2.start()
        await asyncio.wait_for(full.wait(), 10)
        await asyncio.sleep(0.5)  # several more admission polls: a third run must not start

        assert max_global_seen == 2
        assert max_per_user_seen == {ctx_a.user_id: 1, ctx_b.user_id: 1}
        assert (tmp_path / "hb1").exists()

        # Drain with short timeout requeues active runs as resume_drain (T5b)
        requeued = await asyncio.gather(
            w1.drain(timeout_seconds=0.2), w2.drain(timeout_seconds=0.2)
        )  # together, or the second worker picks up what the first one put back
        assert sum(requeued) == 2

        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT count(*)::int AS cnt FROM runs WHERE queued_reason = 'resume_drain'"
            )
            row = await cur.fetchone()
            assert row is not None and row["cnt"] == 2
            ev_cur = await conn.execute(
                "SELECT count(*)::int AS cnt FROM run_events WHERE type = 'run.interrupted'"
            )
            ev_row = await ev_cur.fetchone()
            assert ev_row is not None and ev_row["cnt"] == 2
    finally:
        await pools.close()


@pytest.mark.asyncio
async def test_sse_replay_user_hello_6_stream_cap_and_selftest(test_db_url: str) -> None:
    settings = _make_settings(test_db_url)
    app = create_app(settings)
    app.state.selftest_tick_seconds = 0.05

    async with app.router.lifespan_context(app):
        pool = app.state.wk.pools.app_pool
        await _reset_tables(pool)
        async with pool.connection() as conn:
            _, ctx = await _seed_verified_user(conn, email="sse@example.com")
            sub, _ = await run_submission.submit_run(
                conn,
                ctx,
                request_id="sse-1",
                question="What is Earth?",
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
            run_id: uuid.UUID = sub["run_id"]
            await run_queue.admit_next_run(
                conn, worker_id="w-sse", global_max_active_runs=10, per_user_max_active_runs=2
            )
            await events_repo.append_event(
                conn,
                run_id,
                event_key="stage:searching:1",
                event_type="stage.started",
                visibility="headline",
                phase="searching",
                headline="Searching Wikipedia",
                payload={"phase": "searching"},
            )
            await run_endings.complete_run(
                conn,
                run_id=run_id,
                end_reason="answered",
                answer_payload={
                    "sections": [],
                    "citations": [],
                    "gaps": [],
                    "summary": "Earth is a planet.",
                },
                worker_id="w-sse",
            )
            await conn.commit()

        hdr = _auth_headers(app, ctx)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Invalid Last-Event-ID -> 400
            r_bad = await client.get(
                f"/v1/runs/{run_id}/events",
                headers={**hdr, "Last-Event-ID": "not-an-int"},
            )
            assert r_bad.status_code == 400

            # Replay with Last-Event-ID: 2 closes cleanly after terminal run.finished
            r_sse = await client.get(
                f"/v1/runs/{run_id}/events",
                headers={**hdr, "Last-Event-ID": "2"},
            )
            assert r_sse.status_code == 200
            assert "text/event-stream" in r_sse.headers["content-type"]
            assert r_sse.headers["cache-control"] == "no-cache, no-transform"
            assert r_sse.headers["x-accel-buffering"] == "no"
            body = r_sse.text
            assert body.startswith("retry: 3000\n\n")
            assert "event: stage.started" in body
            assert "event: answer.ready" in body
            assert "event: run.finished" in body
            assert "event: run.queued" not in body

            # 6-stream cap -> 7th gets 429 too_many_streams
            hub = app.state.wk.event_hub
            for _ in range(6):
                hub.acquire_stream(ctx.user_id, stream_type="run")
            try:
                r_cap = await client.get("/v1/stream", headers=hdr)
                assert r_cap.status_code == 429
                assert r_cap.json()["error"]["code"] == "too_many_streams"
            finally:
                for _ in range(6):
                    hub.release_stream(ctx.user_id, stream_type="run")

            # Selftest rejects missing/invalid HMAC with 404
            assert (await client.get("/v1/_selftest/stream")).status_code == 404
            assert (
                await client.get(
                    "/v1/_selftest/stream",
                    headers={"X-WK-Selftest": "1.bad.sig"},
                )
            ).status_code == 404

            # Valid HMAC emits 3 ticks
            sig = sign_selftest_header(settings.secrets.selftest_key.get_secret_value())  # type: ignore[union-attr]
            r_st = await client.get("/v1/_selftest/stream", headers={"X-WK-Selftest": sig})
            assert r_st.status_code == 200
            assert r_st.text.count("event: selftest.tick") == 3


@pytest.mark.asyncio
async def test_cancel_ack_mailpit_escalation_and_5_try_backoff(test_db_url: str) -> None:
    mail_to = f"notif-m4-{new_uuid7()}@example.com"  # unique: the inbox outlives test runs
    settings = _make_settings(test_db_url, BROWSER_ACK_SECONDS=30)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        pool = app.state.wk.pools.app_pool
        await _reset_tables(pool)
        leader = MaintenanceLeader(pool=pool, db_url=test_db_url, settings=settings)

        async with pool.connection() as conn:
            uid, ctx = await _seed_verified_user(conn, email=mail_to)
            await conn.commit()

        hdr = _auth_headers(app, ctx)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Cancel queued run -> 200 + skipped notification (D-70)
            r_q = await client.post(
                "/v1/runs",
                headers=hdr,
                json={"request_id": "cancel-q", "question": "Cancel while queued?"},
            )
            q_run_id = uuid.UUID(r_q.json()["run_id"])
            r_cq = await client.post(f"/v1/runs/{q_run_id}/cancel", headers=hdr)
            assert r_cq.status_code == 200
            assert r_cq.json()["end_reason"] == "user_cancelled"
            async with pool.connection() as conn:
                n_cur = await conn.execute(
                    "SELECT status FROM notifications WHERE run_id = %s", (q_run_id,)
                )
                n_row = await n_cur.fetchone()
                assert n_row is not None and n_row["status"] == "skipped"

            # 2. Browser ACK inside 30s -> delivered_browser
            r_ack_run = await client.post(
                "/v1/runs",
                headers=hdr,
                json={"request_id": "ack-1", "question": "Browser ACK test?"},
            )
            ack_run_id = uuid.UUID(r_ack_run.json()["run_id"])
            async with pool.connection() as conn:
                await run_queue.admit_next_run(conn, worker_id="w-n")
                await run_endings.complete_run(
                    conn,
                    run_id=ack_run_id,
                    end_reason="answered",
                    answer_payload={
                        "sections": [],
                        "citations": [],
                        "gaps": [],
                        "summary": "Done.",
                    },
                    worker_id="w-n",
                )
                n_cur = await conn.execute(
                    "SELECT id FROM notifications WHERE run_id = %s", (ack_run_id,)
                )
                ack_nid = (await n_cur.fetchone())["id"]
                await conn.commit()

            r_ack = await client.post(f"/v1/notifications/{ack_nid}/ack", headers=hdr)
            assert r_ack.status_code == 200
            assert r_ack.json()["status"] == "delivered_browser"

            # 3. No ACK past 30s -> Mailpit delivery + Message-ID
            r_mail = await client.post(
                "/v1/runs",
                headers=hdr,
                json={"request_id": "mail-1", "question": "Mailpit fallback test?"},
            )
            mail_run_id = uuid.UUID(r_mail.json()["run_id"])
            async with pool.connection() as conn:
                await run_queue.admit_next_run(conn, worker_id="w-n")
                await run_endings.complete_run(
                    conn,
                    run_id=mail_run_id,
                    end_reason="answered",
                    answer_payload={
                        "sections": [],
                        "citations": [],
                        "gaps": [],
                        "summary": "Saved answer summary.",
                    },
                    worker_id="w-n",
                )
                await conn.execute(
                    """
                    UPDATE notifications
                    SET browser_deadline_at = now() - interval '5 seconds'
                    WHERE run_id = %s
                    """,
                    (mail_run_id,),
                )
                await conn.commit()

            async with pool.connection() as conn:
                esc = await leader.run_5s_jobs(conn)
                await conn.commit()
                assert esc["escalated"] == 1

            async with pool.connection() as conn:
                res = await dispatch_email_batch(conn, settings, worker_id="w-mail")
                assert res["sent"] == 1

            msg = await _wait_for_mailpit(mail_to)
            assert "Mailpit fallback test" in msg["Subject"]
            msg_id = str(msg.get("MessageID", ""))
            assert re.search(
                r"email-[0-9a-f-]+@research\.example\.com", msg_id
            )

            async with pool.connection() as conn:
                n_cur = await conn.execute(
                    "SELECT status, attempts FROM notifications WHERE run_id = %s",
                    (mail_run_id,),
                )
                n_row = await n_cur.fetchone()
                assert n_row is not None
                assert n_row["status"] == "delivered_email"
                assert n_row["attempts"] == 1

            # 4. 5-try transient backoff -> failed while answer stays intact
            r_fail = await client.post(
                "/v1/runs",
                headers=hdr,
                json={"request_id": "mail-5try", "question": "Five tries test?"},
            )
            fail_run_id = uuid.UUID(r_fail.json()["run_id"])
            async with pool.connection() as conn:
                await run_queue.admit_next_run(conn, worker_id="w-n")
                await run_endings.complete_run(
                    conn,
                    run_id=fail_run_id,
                    end_reason="answered",
                    answer_payload={
                        "sections": [],
                        "citations": [],
                        "gaps": [],
                        "summary": "Answer survives email failure.",
                    },
                    worker_id="w-n",
                )
                await conn.execute(
                    """
                    UPDATE notifications
                    SET browser_deadline_at = now() - interval '5 seconds'
                    WHERE run_id = %s
                    """,
                    (fail_run_id,),
                )
                await conn.commit()
                await leader.run_5s_jobs(conn)
                await conn.commit()

            async def failing_smtp(*_a: Any, **_kw: Any) -> None:
                raise aiosmtplib.SMTPResponseException(421, "Temporary outage")

            for attempt in range(1, 6):
                async with pool.connection() as conn:
                    await conn.execute(
                        """
                        UPDATE outbound_emails SET next_attempt_at = now() - interval '1 second'
                        WHERE status IN ('queued', 'retry_wait')
                        """
                    )
                    await conn.commit()
                    st = await dispatch_email_batch(
                        conn, settings, worker_id="w-mail", send_fn=failing_smtp
                    )
                if attempt < 5:
                    assert st["retry_wait"] == 1
                else:
                    assert st["failed"] == 1

            async with pool.connection() as conn:
                n_cur = await conn.execute(
                    "SELECT status, attempts FROM notifications WHERE run_id = %s",
                    (fail_run_id,),
                )
                n_row = await n_cur.fetchone()
                assert n_row is not None
                assert n_row["status"] == "failed"
                assert n_row["attempts"] == 5
                # Answer row intact (FR-6)
                a_cur = await conn.execute(
                    "SELECT summary FROM answers WHERE run_id = %s", (fail_run_id,)
                )
                assert (await a_cur.fetchone())["summary"] == "Answer survives email failure."

            # 5. Permanent 550 fails immediately + verify_email scrubbed after send
            async with pool.connection() as conn:
                perm_id = new_uuid7()
                verify_id = new_uuid7()
                await conn.execute(
                    """
                    INSERT INTO outbound_emails (
                        id, user_id, kind, to_address, subject, body_text, status
                    )
                    VALUES
                        (%s, %s, 'operator_alert', 'bad@example.com', 's', 'b', 'queued'),
                        (
                            %s, %s, 'verify_email', %s,
                            'Verify', 'SECRET_TOKEN', 'queued'
                        )
                    """,
                    (perm_id, uid, verify_id, uid, mail_to),
                )
                await conn.commit()

            async def smtp_550(*_a: Any, to_address: str, **_kw: Any) -> None:
                if to_address == "bad@example.com":
                    raise aiosmtplib.SMTPResponseException(550, "User unknown")

            async with pool.connection() as conn:
                st = await dispatch_email_batch(
                    conn, settings, worker_id="w-mail", send_fn=smtp_550
                )
                assert st["failed"] == 1
                assert st["sent"] == 1
                v_cur = await conn.execute(
                    "SELECT body_text FROM outbound_emails WHERE id = %s", (verify_id,)
                )
                assert (await v_cur.fetchone())["body_text"] == "[scrubbed]"


@pytest.mark.asyncio
async def test_clarification_3h_expiry_reminder_rel5_and_crash_loop(test_db_url: str) -> None:
    settings = _make_settings(
        test_db_url,
        RUN_MAX_ACTIVE_SECONDS_FAST=300,
        RUN_MAX_ACTIVE_SECONDS_DETAILED=900,
    )
    pool = create_app_pool(test_db_url, max_size=10, name="wk-m4-leader")
    pools = DatabasePools(app_pool=pool)
    await pools.open()
    try:
        await _reset_tables(pool)
        leader = MaintenanceLeader(pool=pool, db_url=test_db_url, settings=settings)

        async with pool.connection() as conn:
            _, ctx = await _seed_verified_user(conn, email="lead@example.com")
            # Run 1: clarification reminder + 3h expiry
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
            # Move expires_at inside 30m reminder window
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
            # No notification row created for browser-only reminder (D-66)
            assert (
                await (
                    await conn.execute("SELECT 1 FROM notifications WHERE run_id = %s", (r1_id,))
                ).fetchone()
                is None
            )

            # Move past expiry -> T10b inactivity_timeout + notification + run.expired
            await conn.execute(
                """
                UPDATE clarifications SET expires_at = now() - interval '1 minute'
                WHERE run_id = %s
                """,
                (r1_id,),
            )
            # Also seed a dummy checkpoint row to verify deletion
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

            # Run 2: REL-5 active-time timeout (fast > 300s)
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
            # Run 3: crash_loop after 3 attempts with expired lease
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


@pytest.mark.asyncio
async def test_schemathesis_openapi_conformance(test_db_url: str) -> None:
    settings = _make_settings(test_db_url)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        pool = app.state.wk.pools.app_pool
        await _reset_tables(pool)
        async with pool.connection() as conn:
            _, ctx = await _seed_verified_user(conn, email="schema@example.com")
            await conn.commit()

        hdr = _auth_headers(app, ctx)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            schema_resp = await client.get("/openapi.json")
            assert schema_resp.status_code == 200
            raw_schema = schema_resp.json()
            assert "/v1/runs" in raw_schema["paths"]
            assert "/v1/runs/{run_id}/events" in raw_schema["paths"]
            assert "/v1/stream" in raw_schema["paths"]
            assert "/v1/notifications/{notification_id}/ack" in raw_schema["paths"]
            assert "/v1/_selftest/stream" in raw_schema["paths"]

            # Validate live responses against OpenAPI contract using schemathesis
            api_schema = (
                schemathesis.from_dict(raw_schema)
                if hasattr(schemathesis, "from_dict")
                else schemathesis.openapi.from_dict(raw_schema)
            )
            # Check /healthz, /readyz, and GET /v1/runs response conformance
            for path, method in (
                ("/healthz", "GET"),
                ("/readyz", "GET"),
                ("/v1/runs", "GET"),
            ):
                op = api_schema[path][method]
                resp = await client.request(method, path, headers=hdr)
                assert resp.status_code == 200
                op.validate_response(resp)

            # Verify POST /v1/runs 201 response validates against OpenAPI schema
            post_op = api_schema["/v1/runs"]["POST"]
            post_resp = await client.post(
                "/v1/runs",
                headers=hdr,
                json={"request_id": "st-1", "question": "Schemathesis check question?"},
            )
            assert post_resp.status_code == 201
            post_op.validate_response(post_resp)
            # Ensure serialized JSON has expected schema keys
            parsed = json.loads(post_resp.text)
            assert parsed["stream_url"].endswith("/events")
