"""User accounts, e-mail verification and password reset tokens, and the service flags."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from wikiwoowoo.core.errors import (
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
)
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext

DEFAULT_USER_SETTINGS: dict[str, Any] = {
    "default_mode": "detailed",
    "interactive_clarification": True,
    "desktop_notifications": "background_only",
    "theme": "system",
}


def merge_user_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Fill the settings a user never changed with the defaults."""
    raw = raw or {}
    return {key: raw.get(key, default) for key, default in DEFAULT_USER_SETTINGS.items()}


@dataclass(frozen=True, slots=True)
class ServiceFlags:
    spend_capped: bool = False
    admission_paused: bool = False
    registration_mode: str = "open"
    captcha_enabled: bool = True


async def get_service_flags(conn: AsyncConnection[Any]) -> ServiceFlags:
    cur = await conn.execute(
        """
        SELECT key, value
        FROM service_flags
        WHERE key IN ('spend_capped', 'admission_paused', 'registration_mode', 'captcha_enabled')
        """
    )
    flags = {row["key"]: row["value"] for row in await cur.fetchall()}
    return ServiceFlags(
        spend_capped=bool(flags.get("spend_capped", False)),
        admission_paused=bool(flags.get("admission_paused", False)),
        registration_mode=str(flags.get("registration_mode", "open")),
        captcha_enabled=bool(flags.get("captcha_enabled", True)),
    )


async def create_user_if_absent(
    conn: AsyncConnection[Any],
    *,
    email: str,
    password_hash: str,
    display_name: str | None = None,
    status: str = "unverified",
) -> dict[str, Any] | None:
    """Insert a user; returns row dict if created, None if email exists."""
    cur = await conn.execute(
        """
        INSERT INTO users (id, email, password_hash, status, display_name, settings)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (email) DO NOTHING
        RETURNING id, email, email_verified_at, status, display_name, settings,
                  daily_run_quota, created_at, last_login_at
        """,
        (new_uuid7(), email, password_hash, status, display_name, Jsonb(DEFAULT_USER_SETTINGS)),
    )
    return await cur.fetchone()


async def get_user_by_email(conn: AsyncConnection[Any], email: str) -> dict[str, Any] | None:
    """Look up a user by email (case-insensitive via ``citext``)."""
    cur = await conn.execute(
        """
        SELECT id, email, email_verified_at, password_hash, password_changed_at,
               status, display_name, settings, daily_run_quota, created_at, last_login_at
        FROM users
        WHERE email = %s
        """,
        (email,),
    )
    return await cur.fetchone()


async def get_user_by_id(conn: AsyncConnection[Any], user_id: uuid.UUID) -> dict[str, Any] | None:
    """Look up a user by primary key."""
    cur = await conn.execute(
        """
        SELECT id, email, email_verified_at, password_hash, password_changed_at,
               status, display_name, settings, daily_run_quota, created_at, last_login_at
        FROM users
        WHERE id = %s
        """,
        (user_id,),
    )
    return await cur.fetchone()


async def get_me(conn: AsyncConnection[Any], ctx: UserContext) -> dict[str, Any]:
    """Return the caller's own user record."""
    user = await get_user_by_id(conn, ctx.user_id)
    if user is None:
        raise UnauthorizedError("Account not found.", code="unauthenticated")
    return user


async def update_me(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    *,
    display_name_provided: bool,
    display_name: str | None,
    settings_patch: dict[str, Any],
) -> dict[str, Any]:
    """Change the caller's display name and settings; settings not given stay as they are."""
    user = await get_me(conn, ctx)
    if not display_name_provided:
        display_name = user["display_name"]
    settings = {**merge_user_settings(user["settings"]), **settings_patch}

    cur = await conn.execute(
        """
        UPDATE users
        SET display_name = %s, settings = %s
        WHERE id = %s
        RETURNING id, email, email_verified_at, status, display_name, settings,
                  daily_run_quota, created_at, last_login_at
        """,
        (display_name, Jsonb(settings), ctx.user_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError("User not found.")
    return dict(row)


async def update_password(
    conn: AsyncConnection[Any],
    user_id: uuid.UUID,
    password_hash: str,
) -> None:
    """Update a user's password hash and end every reset link still out there."""
    await conn.execute(
        "UPDATE password_resets SET used_at = now() WHERE user_id = %s AND used_at IS NULL",
        (user_id,),
    )
    await conn.execute(
        """
        UPDATE users
        SET password_hash = %s, password_changed_at = now()
        WHERE id = %s
        """,
        (password_hash, user_id),
    )


async def touch_last_login(conn: AsyncConnection[Any], user_id: uuid.UUID) -> None:
    """Record the user's most recent login timestamp."""
    await conn.execute("UPDATE users SET last_login_at = now() WHERE id = %s", (user_id,))


async def count_daily_runs_used(
    conn: AsyncConnection[Any],
    ctx: UserContext,
) -> int:
    """Count the runs the user started since midnight UTC."""
    day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    cur = await conn.execute(
        """
        SELECT count(*) AS cnt
        FROM runs
        WHERE user_id = %s AND created_at >= %s
        """,
        (ctx.user_id, day_start),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row["cnt"])


def daily_run_limit(user: dict[str, Any], default: int) -> int:
    """An operator can give a user a quota of their own."""
    quota: int | None = user["daily_run_quota"]
    return default if quota is None else quota


async def create_email_verification(
    conn: AsyncConnection[Any],
    *,
    user_id: uuid.UUID,
    email: str,
    token_hash: bytes,
    ttl_hours: int,
) -> None:
    """Persist a single-use SHA-256 hashed email verification token."""
    expires_at = datetime.now(UTC) + timedelta(hours=ttl_hours)
    await conn.execute(
        """
        INSERT INTO email_verifications (id, user_id, email, token_hash, expires_at)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (new_uuid7(), user_id, email, token_hash, expires_at),
    )


async def consume_email_verification(
    conn: AsyncConnection[Any],
    *,
    token_hash: bytes,
) -> dict[str, Any]:
    """Atomically consume a verification token and activate the user."""
    cur = await conn.execute(
        """
        UPDATE email_verifications
        SET used_at = now()
        WHERE token_hash = %s AND used_at IS NULL AND expires_at > now()
        RETURNING user_id
        """,
        (token_hash,),
    )
    verification = await cur.fetchone()
    if verification is None:
        raise BadRequestError("Invalid or expired verification token.", code="invalid_token")

    user_cur = await conn.execute(
        """
        UPDATE users
        SET email_verified_at = COALESCE(email_verified_at, now()),
            status = CASE WHEN status = 'unverified' THEN 'active' ELSE status END,
            last_login_at = now()
        WHERE id = %s
        RETURNING id, email, email_verified_at, status, display_name, settings,
                  daily_run_quota, created_at, last_login_at
        """,
        (verification["user_id"],),
    )
    user = await user_cur.fetchone()
    if user is None:
        raise BadRequestError("Invalid or expired verification token.", code="invalid_token")
    if user["status"] == "disabled":
        raise ForbiddenError("This account has been disabled.", code="account_disabled")
    return dict(user)


async def create_password_reset(
    conn: AsyncConnection[Any],
    *,
    user_id: uuid.UUID,
    token_hash: bytes,
    ttl_hours: int,
) -> None:
    """Persist a single-use SHA-256 hashed password reset token."""
    expires_at = datetime.now(UTC) + timedelta(hours=ttl_hours)
    await conn.execute(
        """
        INSERT INTO password_resets (id, user_id, token_hash, expires_at)
        VALUES (%s, %s, %s, %s)
        """,
        (new_uuid7(), user_id, token_hash, expires_at),
    )


async def consume_password_reset(
    conn: AsyncConnection[Any],
    *,
    token_hash: bytes,
) -> uuid.UUID:
    """Atomically consume a valid password reset token and return ``user_id``."""
    cur = await conn.execute(
        """
        UPDATE password_resets
        SET used_at = now()
        WHERE token_hash = %s AND used_at IS NULL AND expires_at > now()
        RETURNING user_id
        """,
        (token_hash,),
    )
    row = await cur.fetchone()
    if row is None:
        raise BadRequestError("Invalid or expired password reset token.", code="invalid_token")
    return row["user_id"]  # type: ignore[no-any-return]


