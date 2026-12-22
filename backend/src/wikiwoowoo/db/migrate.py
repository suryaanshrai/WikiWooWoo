"""Brings the database up to date."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config
from langgraph.checkpoint.postgres import PostgresSaver

from wikiwoowoo.core.errors import ConfigError
from wikiwoowoo.db.pools import plain_postgres_url


@dataclass(frozen=True, slots=True)
class MigrateResult:
    alembic_head: str
    extensions_verified: tuple[str, ...]
    checkpointer_tables: tuple[str, ...]


def _resolve_alembic_ini() -> Path:
    # Check relative to package (src/wikiwoowoo/db/migrate.py -> backend/alembic.ini)
    candidate = Path(__file__).resolve().parents[3] / "alembic.ini"
    if candidate.exists():
        return candidate
    cwd_candidate = Path.cwd() / "alembic.ini"
    if cwd_candidate.exists():
        return cwd_candidate
    container_candidate = Path("/app/backend/alembic.ini")
    if container_candidate.exists():
        return container_candidate
    raise ConfigError("Unable to locate alembic.ini")


def run_migrations(db_migrate_url: str) -> MigrateResult:
    """Run the Alembic migrations, check the extensions and create the LangGraph tables."""
    ini_path = _resolve_alembic_ini()
    cfg = Config(str(ini_path))
    cfg.set_main_option("script_location", str(ini_path.parent / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_migrate_url)

    command.upgrade(cfg, "head")

    raw_conn_str = plain_postgres_url(db_migrate_url)

    with psycopg.connect(raw_conn_str, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT extname FROM pg_extension WHERE extname IN ('vector', 'citext') "
                "ORDER BY extname"
            )
            exts = tuple(row[0] for row in cur.fetchall())
            if set(exts) != {"citext", "vector"}:
                raise ConfigError(
                    "Required Postgres extensions missing; "
                    f"found={exts}, expected=('citext', 'vector')"
                )

    # LangGraph creates indexes concurrently, which needs autocommit.
    with PostgresSaver.from_conn_string(raw_conn_str) as checkpointer:
        checkpointer.setup()

    # Checkpoints are written and deleted all the time, so vacuum them more often.
    with psycopg.connect(raw_conn_str, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                ALTER TABLE checkpoints SET (
                    autovacuum_vacuum_scale_factor = 0.05,
                    autovacuum_vacuum_threshold = 50
                );
                ALTER TABLE checkpoint_writes SET (
                    autovacuum_vacuum_scale_factor = 0.05,
                    autovacuum_vacuum_threshold = 50
                );
                """
            )
            cur.execute(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename LIKE 'checkpoint%' "
                "ORDER BY tablename"
            )
            cp_tables = tuple(row[0] for row in cur.fetchall())
            cur.execute("SELECT version_num FROM alembic_version LIMIT 1")
            ver_row = cur.fetchone()
            head_ver = str(ver_row[0]) if ver_row else ""

    return MigrateResult(
        alembic_head=head_ver,
        extensions_verified=exts,
        checkpointer_tables=cp_tables,
    )
