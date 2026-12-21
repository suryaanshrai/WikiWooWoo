"""Lifespan-owned psycopg3 async connection pools (D-44, 07-deployment/database-ops.md)."""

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
    """Ensure psycopg3 async uses SelectorEventLoop on Windows."""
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


def ensure_keepalives(conninfo: str) -> str:
    """Ensure TCP keepalive parameters are present on a Postgres URI or libpq conninfo."""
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


async def _configure_app_connection(
    conn: AsyncConnection[Any],
    *,
    statement_timeout: str,
    idle_in_tx_timeout: str,
) -> None:
    """Configure session timeouts and register pgvector adapters on app connections."""
    await register_vector_async(conn)
    await conn.execute(f"SET statement_timeout = '{statement_timeout}'")
    await conn.execute(f"SET idle_in_transaction_session_timeout = '{idle_in_tx_timeout}'")
    await conn.commit()


async def _configure_cp_connection(conn: AsyncConnection[Any]) -> None:
    """Configure checkpointer connections (autocommit=True already set via kwargs)."""
    await register_vector_async(conn)


def create_app_pool(
    conninfo: str,
    *,
    max_size: int = 10,
    min_size: int = 1,
    statement_timeout: str = "5s",
    idle_in_tx_timeout: str = "30s",
    name: str = "wk-app",
) -> AsyncConnectionPool[AsyncConnection[Any]]:
    """Build an AsyncConnectionPool for application queries (not yet opened)."""

    async def configure(conn: AsyncConnection[Any]) -> None:
        await _configure_app_connection(
            conn,
            statement_timeout=statement_timeout,
            idle_in_tx_timeout=idle_in_tx_timeout,
        )

    return AsyncConnectionPool(
        conninfo=ensure_keepalives(conninfo),
        min_size=min_size,
        max_size=max_size,
        open=False,
        name=name,
        configure=configure,
        kwargs={"autocommit": False, "row_factory": dict_row},
    )


def create_checkpointer_pool(
    conninfo: str,
    *,
    max_size: int = 15,
    min_size: int = 1,
    name: str = "wk-cp",
) -> AsyncConnectionPool[AsyncConnection[Any]]:
    """Build an autocommit AsyncConnectionPool dedicated to LangGraph checkpoints."""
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
    """Lifespan container managing app and optional checkpointer pools."""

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

    async def ping(self) -> bool:
        """Return True if the app pool can execute a trivial query."""
        async with self.app_pool.connection() as conn:
            cur = await conn.execute("SELECT 1 AS ok")
            row = await cur.fetchone()
            return bool(row and row.get("ok") == 1)
