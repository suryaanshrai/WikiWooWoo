"""Helpers shared by the commands: who runs it, the database address and the audit log."""

from __future__ import annotations

import getpass
import json
import os
from typing import Annotated, Any

import psycopg
import typer
from psycopg.rows import dict_row

from wikiwoowoo.core.config import load_settings
from wikiwoowoo.core.errors import ConfigError
from wikiwoowoo.db.pools import plain_postgres_url

DbUrlOption = Annotated[str | None, typer.Option("--db-url", help="Override db_migrate_url.")]


def current_actor() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USERNAME") or os.environ.get("USER") or "unknown"


def get_migrate_db_url(db_url: str | None = None) -> str:
    """Take the address from the option, then WK_DB_MIGRATE_URL, then the secrets."""
    if db_url:
        return db_url
    env_url = os.environ.get("WK_DB_MIGRATE_URL") or os.environ.get("DATABASE_URL")
    if env_url:
        return env_url
    settings = load_settings()
    if settings.secrets.db_migrate_url is not None:
        return settings.secrets.db_migrate_url.get_secret_value()
    if settings.secrets.db_app_url is not None:
        return settings.secrets.db_app_url.get_secret_value()
    raise ConfigError(
        "Missing db_migrate_url (provide --db-url, WK_DB_MIGRATE_URL, "
        "or WK_SECRETS_DIR/db_migrate_url)"
    )


def connect(db_url: str | None) -> psycopg.Connection[dict[str, Any]]:
    return psycopg.connect(plain_postgres_url(get_migrate_db_url(db_url)), row_factory=dict_row)


def record_audit(
    conn: psycopg.Connection[dict[str, Any]],
    *,
    command: str,
    args: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO operator_audit (actor, command, args, result)
        VALUES (%s, %s, %s::jsonb, %s::jsonb)
        """,
        (
            current_actor(),
            command,
            json.dumps(args or {}, default=str),
            json.dumps(result or {}, default=str),
        ),
    )
