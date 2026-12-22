"""Shared setup: users, runs, streams and a worker on the test database."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from psycopg import AsyncConnection

from wikiwoowoo.auth.passwords import hash_password
from wikiwoowoo.core.config import SecretsBundle, Settings
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import run_clarifications, run_endings, run_queue, run_submission
from wikiwoowoo.worker.runner import RunExecutionContext, RunWorker

MAILPIT_API_URL = os.environ.get("WK_TEST_MAILPIT_URL", "http://127.0.0.1:8025")
MAILPIT_SMTP_HOST = os.environ.get("WK_TEST_SMTP_HOST", "127.0.0.1")
MAILPIT_SMTP_PORT = int(os.environ.get("WK_TEST_SMTP_PORT", "1025"))


def make_settings(db_url: str, **overrides: Any) -> Settings:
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


async def reset_tables(pool: Any) -> None:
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


async def seed_verified_user(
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


def auth_headers(app: Any, ctx: UserContext) -> dict[str, str]:
    token = app.state.wk.jwt_manager.issue(
        user_id=ctx.user_id,
        session_family_id=ctx.session_id or new_uuid7(),
    )
    return {"Authorization": f"Bearer {token}"}


async def wait_for_mail(to_email: str, *, timeout_s: float = 5.0) -> dict[str, Any]:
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


ANSWER = {"sections": [], "citations": [], "gaps": [], "summary": "Done."}


class Env:
    def __init__(self, app: Any, client: httpx.AsyncClient, db_url: str, settings: Any) -> None:
        self.app, self.client, self.db_url, self.settings = app, client, db_url, settings
        self.pool = app.state.wk.pools.app_pool
        self.hub = app.state.wk.event_hub

    async def user(self, name: str) -> tuple[UserContext, dict[str, str]]:
        async with self.pool.connection() as conn:
            _, ctx = await seed_verified_user(conn, email=f"{name}@example.com")
            await conn.commit()
        return ctx, auth_headers(self.app, ctx)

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


async def wait_until(check: Callable[[], Awaitable[bool]], what: str, limit: float = 5.0) -> None:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if await check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


async def open_stream(env: Env, path: str, hdr: dict[str, str]) -> asyncio.Task[httpx.Response]:
    """Start a stream; the test transport returns the body once the server closes it."""
    before = env.hub._run_subs.copy(), env.hub._user_subs.copy()
    task = asyncio.create_task(env.client.get(path, headers=hdr))

    async def subscribed() -> bool:
        return (env.hub._run_subs, env.hub._user_subs) != before

    await wait_until(subscribed, "stream subscription")
    await asyncio.sleep(0.2)  # let it finish the first read and start waiting
    return task


async def start_holding_worker(env: Env, *, heartbeat: float) -> tuple[RunWorker, asyncio.Event]:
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

    await wait_until(busy, "worker to pick up the run")
    await asyncio.sleep(0.3)  # let the executor start and LISTEN connect
    return worker, stopped
