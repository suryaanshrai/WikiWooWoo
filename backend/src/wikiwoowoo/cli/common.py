"""Shared helpers for CLI commands: actor detection, config loading, and operator_audit."""

from __future__ import annotations

import getpass
import json
import os
from typing import Any

import psycopg
from psycopg.rows import dict_row

from wikiwoowoo.core.config import Settings, load_settings
from wikiwoowoo.core.errors import ConfigError


def current_actor() -> str:
    """Return the OS username for operator_audit records."""
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USERNAME") or os.environ.get("USER") or "unknown"


def get_migrate_db_url(db_url: str | None = None) -> str:
    """Resolve db_migrate_url from explicit arg, WK_DB_MIGRATE_URL, or Settings secrets."""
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


def try_load_settings() -> Settings:
    """Load Settings using standard environment and WK_SECRETS_DIR."""
    return load_settings()


def connect_sync(db_url: str) -> psycopg.Connection[dict[str, Any]]:
    """Open a sync psycopg connection with dict_row."""
    normalized = db_url
    if normalized.startswith("postgresql+psycopg://"):
        normalized = normalized.replace("postgresql+psycopg://", "postgresql://", 1)
    elif normalized.startswith("postgres+psycopg://"):
        normalized = normalized.replace("postgres+psycopg://", "postgresql://", 1)
    return psycopg.connect(normalized, row_factory=dict_row)


def record_audit(
    conn: psycopg.Connection[dict[str, Any]],
    *,
    command: str,
    args: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
    actor: str | None = None,
) -> None:
    """Insert an entry into operator_audit."""
    conn.execute(
        """
        INSERT INTO operator_audit (actor, command, args, result)
        VALUES (%s, %s, %s::jsonb, %s::jsonb)
        """,
        (
            actor or current_actor(),
            command,
            json.dumps(args or {}, default=str),
            json.dumps(result or {}, default=str),
        ),
    )
