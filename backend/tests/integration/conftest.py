"""Fixtures on a fresh database in the local Postgres."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx
import psycopg
import pytest
import pytest_asyncio
from psycopg.rows import dict_row

from tests.integration.helpers import Env, make_settings, reset_tables
from wikiwoowoo.api.app import create_app
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.migrate import run_migrations
from wikiwoowoo.db.pools import (
    configure_windows_event_loop,
    create_app_pool,
    create_checkpointer_pool,
)

configure_windows_event_loop()

DEFAULT_DEV_URL = "postgresql://wk_dev:wk_dev_password@127.0.0.1:5432/wikiwoowoo"


def _swap_db_name(url: str, db_name: str) -> str:
    parsed = urlparse(url)
    return urlunparse(parsed._replace(path=f"/{db_name}"))


@pytest.fixture(scope="session")
def test_db_url() -> Iterator[str]:
    admin_url = os.environ.get("WK_TEST_ADMIN_URL", DEFAULT_DEV_URL)
    target_db = os.environ.get("WK_TEST_DB", "wikiwoowoo_test")
    target_url = _swap_db_name(admin_url, target_db)

    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(
            """
            SELECT pg_terminate_backend(pid)
            FROM pg_stat_activity
            WHERE datname = %s AND pid <> pg_backend_pid()
            """,
            (target_db,),
        )
        conn.execute(f"DROP DATABASE IF EXISTS {target_db}")
        conn.execute(f"CREATE DATABASE {target_db} ENCODING 'UTF8' TEMPLATE template0")

    run_migrations(target_url)
    yield target_url


@pytest.fixture()
def db_conn(test_db_url: str) -> Iterator[psycopg.Connection[dict[str, object]]]:
    with psycopg.connect(test_db_url, autocommit=True, row_factory=dict_row) as conn:
        yield conn


@pytest_asyncio.fixture
async def env(test_db_url: str) -> AsyncIterator[Env]:
    settings = make_settings(test_db_url)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        await reset_tables(app.state.wk.pools.app_pool)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            yield Env(app, client, test_db_url, settings)


@pytest_asyncio.fixture
async def agent_env(test_db_url: str) -> AsyncIterator[dict[str, Any]]:
    app_pool = create_app_pool(test_db_url, max_size=8, min_size=1)
    cp_pool = create_checkpointer_pool(test_db_url, max_size=8, min_size=1)
    await app_pool.open(wait=True)
    await cp_pool.open(wait=True)
    try:
        async with app_pool.connection() as conn:
            await conn.execute(
                """
                TRUNCATE TABLE
                    run_topics, topics, citations, answer_claims, answers,
                    run_evidence, run_articles, sub_questions, clarifications,
                    run_events, budget_ledger, llm_usage, outbound_emails,
                    notifications, runs, chats, personal_tokens, auth_sessions,
                    email_verifications, password_resets, users,
                    chunks, sections, article_sources, articles,
                    rate_counters, daily_spend, checkpoint_writes,
                    checkpoint_blobs, checkpoints
                CASCADE
                """
            )
            await conn.commit()

        user_id = new_uuid7()
        async with app_pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO users (id, email, password_hash, status, email_verified_at)
                VALUES (%s, %s, 'hash', 'active', now())
                """,
                (user_id, f"u-{user_id}@example.com"),
            )
            await conn.commit()

        ctx = UserContext(
            user_id=user_id,
            auth_via="session",
            scopes=frozenset({"runs:read", "runs:write", "chats:read", "chats:write"}),
        )
        yield {"app_pool": app_pool, "cp_pool": cp_pool, "db_url": test_db_url, "ctx": ctx}
    finally:
        await cp_pool.close()
        await app_pool.close()
