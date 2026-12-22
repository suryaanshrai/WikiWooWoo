"""Connection pools for queries and for LangGraph checkpoints."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


def configure_windows_event_loop() -> None:
    """psycopg cannot use the default event loop on Windows."""
    if sys.platform == "win32":
        policy = asyncio.get_event_loop_policy()
        selector_cls = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
        if selector_cls is not None and not isinstance(policy, selector_cls):
            asyncio.set_event_loop_policy(selector_cls())

_KEEPALIVE_DEFAULTS = {
    "keepalives": "1",
    "keepalives_idle": "30",
    "keepalives_interval": "10",
    "keepalives_count": "3",
}


def plain_postgres_url(url: str) -> str:
    """Drop the driver name that SQLAlchemy puts in the URL; psycopg does not know it."""
    if url.startswith("postgresql+psycopg://"):
        return url.replace("postgresql+psycopg://", "postgresql://", 1)
    if url.startswith("postgres+psycopg://"):
        return url.replace("postgres+psycopg://", "postgresql://", 1)
    return url


def ensure_keepalives(conninfo: str) -> str:
    """Add TCP keepalive settings, so a dead connection is noticed."""
    stripped = conninfo.strip()
    if stripped.startswith(("postgres://", "postgresql://")):
        parsed = urlparse(stripped)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        for k, v in _KEEPALIVE_DEFAULTS.items():
            query.setdefault(k, v)
        return urlunparse(parsed._replace(query=urlencode(query)))

    parts = stripped.split()
    existing = {p.split("=", 1)[0] for p in parts if "=" in p}
    for k, v in _KEEPALIVE_DEFAULTS.items():
        if k not in existing:
            parts.append(f"{k}={v}")
    return " ".join(parts)


async def _configure_app_connection(conn: AsyncConnection[Any]) -> None:
    await register_vector_async(conn)
    await conn.execute("SET statement_timeout = '5s'")
    await conn.execute("SET idle_in_transaction_session_timeout = '30s'")
    await conn.commit()


async def _configure_cp_connection(conn: AsyncConnection[Any]) -> None:
    await register_vector_async(conn)


def create_app_pool(
    conninfo: str,
    *,
    max_size: int = 10,
    min_size: int = 1,
    name: str = "wk-app",
) -> AsyncConnectionPool[AsyncConnection[Any]]:
    return AsyncConnectionPool(
        conninfo=ensure_keepalives(conninfo),
        min_size=min_size,
        max_size=max_size,
        open=False,
        name=name,
        configure=_configure_app_connection,
        kwargs={"autocommit": False, "row_factory": dict_row},
    )


def create_checkpointer_pool(
    conninfo: str,
    *,
    max_size: int = 15,
    min_size: int = 1,
    name: str = "wk-cp",
) -> AsyncConnectionPool[AsyncConnection[Any]]:
    """LangGraph needs autocommit, so checkpoints have their own pool."""
    return AsyncConnectionPool(
        conninfo=ensure_keepalives(conninfo),
        min_size=min_size,
        max_size=max_size,
        open=False,
        name=name,
        configure=_configure_cp_connection,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
    )


@dataclass(slots=True)
class DatabasePools:
    app_pool: AsyncConnectionPool[AsyncConnection[Any]]
    cp_pool: AsyncConnectionPool[AsyncConnection[Any]] | None = None

    async def open(self) -> None:
        await self.app_pool.open(wait=True)
        if self.cp_pool is not None:
            await self.cp_pool.open(wait=True)

    async def close(self) -> None:
        if self.cp_pool is not None:
            await self.cp_pool.close()
        await self.app_pool.close()

