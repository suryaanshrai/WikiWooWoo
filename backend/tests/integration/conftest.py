"""Integration test fixtures backed by the dev Postgres 16 + pgvector container."""

from __future__ import annotations

import os
from collections.abc import Iterator
from urllib.parse import urlparse, urlunparse

import psycopg
import pytest
from psycopg.rows import dict_row

from wikiwoowoo.db.migrate import run_migrations
from wikiwoowoo.db.pools import configure_windows_event_loop

configure_windows_event_loop()

DEFAULT_DEV_URL = "postgresql://wk_dev:wk_dev_password@127.0.0.1:5432/wikiwoowoo"


def _swap_db_name(url: str, db_name: str) -> str:
    parsed = urlparse(url)
    return urlunparse(parsed._replace(path=f"/{db_name}"))


@pytest.fixture(scope="session")
def test_db_url() -> Iterator[str]:
    """Create a fresh isolated wikiwoowoo_test database for integration tests."""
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
    """Yield an autocommit sync psycopg connection to the migrated test database."""
    with psycopg.connect(test_db_url, autocommit=True, row_factory=dict_row) as conn:
        yield conn
