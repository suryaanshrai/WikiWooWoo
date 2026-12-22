"""Users, verification/reset tokens, auth sessions, personal tokens, and flags repository."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from wikiwoowoo.auth.tokens import REFRESH_ABSOLUTE_DAYS, REFRESH_IDLE_DAYS
from wikiwoowoo.core.errors import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
)
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext

MAX_ACTIVE_PERSONAL_TOKENS = 10

DEFAULT_USER_SETTINGS: dict[str, Any] = {
    "default_mode": "detailed",
    "interactive_clarification": True,
    "desktop_notifications": "background_only",
    "theme": "system",
}


def merge_user_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Merge persisted JSONB user settings over spec defaults."""
    merged = dict(DEFAULT_USER_SETTINGS)
    if raw:
        for key in DEFAULT_USER_SETTINGS:
            if key in raw:
                merged[key] = raw[key]
    return merged


@dataclass(frozen=True, slots=True)
class ServiceFlagsSnapshot:
    spend_capped: bool = False
    admission_paused: bool = False
    registration_mode: str = "open"
    captcha_enabled: bool = True


async def get_service_flags(conn: AsyncConnection[Any]) -> ServiceFlagsSnapshot:
    """Read operational flags from ``service_flags`` with safe defaults."""
    cur = await conn.execute(
        """
        SELECT key, value
        FROM service_flags
        WHERE key IN ('spend_capped', 'admission_paused', 'registration_mode', 'captcha_enabled')
        """
    )
    rows = await cur.fetchall()
    mapping = {str(r["key"]): r["value"] for r in rows}
    return ServiceFlagsSnapshot(
        spend_capped=bool(mapping.get("spend_capped", False)),
        admission_paused=bool(mapping.get("admission_paused", False)),
        registration_mode=str(mapping.get("registration_mode", "open")),
        captcha_enabled=bool(mapping.get("captcha_enabled", True)),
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
    user_id = new_uuid7()
    cur = await conn.execute(
        """
        INSERT INTO users (id, email, password_hash, status, display_name, settings)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (email) DO NOTHING
        RETURNING id, email, email_verified_at, status, display_name, settings,
                  daily_run_quota, created_at, last_login_at
        """,
        (user_id, email, password_hash, status, display_name, Jsonb(DEFAULT_USER_SETTINGS)),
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
    """Return the authenticated caller's user record (MU-1)."""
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
    settings_patch: dict[str, Any] | None,
) -> dict[str, Any]:
    """Update display_name and/or merged settings for the authenticated caller."""
    user = await get_me(conn, ctx)
    new_display = display_name if display_name_provided else user["display_name"]
    new_settings = merge_user_settings(user.get("settings"))
    if settings_patch:
        new_settings.update(settings_patch)

    cur = await conn.execute(
        """
        UPDATE users
        SET display_name = %s, settings = %s
        WHERE id = %s
        RETURNING id, email, email_verified_at, status, display_name, settings,
                  daily_run_quota, created_at, last_login_at
        """,
        (new_display, Jsonb(new_settings), ctx.user_id),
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
    *,
    now: datetime | None = None,
) -> int:
    """Count runs created by ``ctx.user_id`` since 00:00 UTC today."""
    ts = now if now is not None else datetime.now(UTC)
    day_start = ts.replace(hour=0, minute=0, second=0, microsecond=0)
    cur = await conn.execute(
        """
        SELECT count(*) AS cnt
        FROM runs
        WHERE user_id = %s AND created_at >= %s
        """,
        (ctx.user_id, day_start),
    )
    row = await cur.fetchone()
    return int(row["cnt"]) if row else 0


async def create_email_verification(
    conn: AsyncConnection[Any],
    *,
    user_id: uuid.UUID,
    email: str,
    token_hash: bytes,
    ttl_hours: int = 24,
) -> uuid.UUID:
    """Persist a single-use SHA-256 hashed email verification token."""
    vid = new_uuid7()
    expires_at = datetime.now(UTC) + timedelta(hours=ttl_hours)
    await conn.execute(
        """
        INSERT INTO email_verifications (id, user_id, email, token_hash, expires_at)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (vid, user_id, email, token_hash, expires_at),
    )
    return vid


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
        RETURNING id, user_id, email
        """,
        (token_hash,),
    )
    ev = await cur.fetchone()
    if ev is None:
        raise BadRequestError("Invalid or expired verification token.", code="invalid_token")

    user_id: uuid.UUID = ev["user_id"]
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
        (user_id,),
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
    ttl_hours: int = 1,
) -> uuid.UUID:
    """Persist a single-use SHA-256 hashed password reset token."""
    rid = new_uuid7()
    expires_at = datetime.now(UTC) + timedelta(hours=ttl_hours)
    await conn.execute(
        """
        INSERT INTO password_resets (id, user_id, token_hash, expires_at)
        VALUES (%s, %s, %s, %s)
        """,
        (rid, user_id, token_hash, expires_at),
    )
    return rid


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
    # The link was mailed to this address, so opening it proves the address like a verify link does.
    await conn.execute(
        """
        UPDATE users
        SET email_verified_at = COALESCE(email_verified_at, now()),
            status = CASE WHEN status = 'unverified' THEN 'active' ELSE status END
        WHERE id = %s
        """,
        (row["user_id"],),
    )
    return row["user_id"]  # type: ignore[no-any-return]


async def create_auth_session(
    conn: AsyncConnection[Any],
    *,
    user_id: uuid.UUID,
    refresh_hash: bytes,
    family_id: uuid.UUID | None = None,
    user_agent: str | None = None,
    ip_hash: bytes | None = None,
    expires_at: datetime | None = None,
) -> dict[str, Any]:
    """Insert a rotating browser session row in ``auth_sessions``."""
    now = datetime.now(UTC)
    sid = new_uuid7()
    fam = family_id if family_id is not None else new_uuid7()
    abs_exp = expires_at if expires_at is not None else now + timedelta(days=REFRESH_ABSOLUTE_DAYS)
    idle_exp = min(now + timedelta(days=REFRESH_IDLE_DAYS), abs_exp)
    cur = await conn.execute(
        """
        INSERT INTO auth_sessions (
            id, user_id, family_id, refresh_hash, idle_expires_at, expires_at,
            user_agent, ip_hash
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, user_id, family_id, idle_expires_at, expires_at
        """,
        (sid, user_id, fam, refresh_hash, idle_exp, abs_exp, user_agent, ip_hash),
    )
    row = await cur.fetchone()
    assert row is not None
    return dict(row)


@dataclass(frozen=True, slots=True)
class RotationResult:
    """Result of rotating a refresh cookie; reuse triggers committed family revocation."""

    user: dict[str, Any] | None = None
    session: dict[str, Any] | None = None
    reuse_detected_family_id: uuid.UUID | None = None
    error_code: str | None = None
    error_message: str | None = None
    account_disabled: bool = False


async def rotate_auth_session(
    conn: AsyncConnection[Any],
    *,
    old_refresh_hash: bytes,
    new_refresh_hash: bytes,
    user_agent: str | None = None,
    ip_hash: bytes | None = None,
) -> RotationResult:
    """Rotate a refresh token; detects reuse and revokes the entire session family."""
    cur = await conn.execute(
        """
        SELECT id, user_id, family_id, idle_expires_at, expires_at, rotated_at, revoked_at
        FROM auth_sessions
        WHERE refresh_hash = %s
        FOR UPDATE
        """,
        (old_refresh_hash,),
    )
    row = await cur.fetchone()
    if row is None:
        return RotationResult(error_code="token_expired", error_message="Invalid refresh token.")

    family_id: uuid.UUID = row["family_id"]
    if row["rotated_at"] is not None:
        # Token reuse: revoke the entire family (caller must commit before returning 401).
        await conn.execute(
            """
            UPDATE auth_sessions
            SET revoked_at = now(), revoke_reason = 'reuse_detected'
            WHERE family_id = %s AND revoked_at IS NULL
            """,
            (family_id,),
        )
        return RotationResult(
            reuse_detected_family_id=family_id,
            error_code="session_reuse_detected",
            error_message="Session reuse detected. Please sign in again.",
        )

    now = datetime.now(UTC)
    # Any revoked row ends the family: a revoke cannot see a row that a refresh running at the
    # same moment has not committed yet.
    fam_cur = await conn.execute(
        "SELECT 1 FROM auth_sessions WHERE family_id = %s AND revoked_at IS NOT NULL LIMIT 1",
        (family_id,),
    )
    if await fam_cur.fetchone() is not None:
        return RotationResult(error_code="token_revoked", error_message="Session has been revoked.")
    if row["idle_expires_at"] <= now or row["expires_at"] <= now:
        return RotationResult(error_code="token_expired", error_message="Session expired.")

    user = await get_user_by_id(conn, row["user_id"])
    if user is None:
        return RotationResult(error_code="unauthenticated", error_message="Account not found.")
    if user["status"] == "disabled":
        return RotationResult(
            account_disabled=True,
            error_code="account_disabled",
            error_message="This account has been disabled.",
        )

    await conn.execute(
        """
        UPDATE auth_sessions
        SET rotated_at = now(), last_used_at = now()
        WHERE id = %s
        """,
        (row["id"],),
    )
    new_session = await create_auth_session(
        conn,
        user_id=row["user_id"],
        refresh_hash=new_refresh_hash,
        family_id=family_id,
        user_agent=user_agent,
        ip_hash=ip_hash,
        expires_at=row["expires_at"],
    )
    return RotationResult(user=user, session=new_session)


async def revoke_session_by_refresh_hash(
    conn: AsyncConnection[Any],
    *,
    refresh_hash: bytes,
    all_sessions: bool = False,
    reason: str = "logout",
) -> list[uuid.UUID]:
    """Revoke one family (or all families for that user) matching ``refresh_hash``."""
    cur = await conn.execute(
        "SELECT user_id, family_id FROM auth_sessions WHERE refresh_hash = %s",
        (refresh_hash,),
    )
    row = await cur.fetchone()
    if row is None:
        return []
    if all_sessions:
        return await revoke_all_user_sessions(conn, row["user_id"], reason=reason)
    family_id: uuid.UUID = row["family_id"]
    await conn.execute(
        """
        UPDATE auth_sessions
        SET revoked_at = now(), revoke_reason = %s
        WHERE family_id = %s AND revoked_at IS NULL
        """,
        (reason, family_id),
    )
    return [family_id]


async def revoke_all_user_sessions(
    conn: AsyncConnection[Any],
    user_id: uuid.UUID,
    *,
    exclude_family_id: uuid.UUID | None = None,
    reason: str = "password_reset",
) -> list[uuid.UUID]:
    """Revoke all active session families for ``user_id`` (optionally excluding one)."""
    if exclude_family_id is not None:
        cur = await conn.execute(
            """
            UPDATE auth_sessions
            SET revoked_at = now(), revoke_reason = %s
            WHERE user_id = %s AND family_id <> %s AND revoked_at IS NULL
            RETURNING family_id
            """,
            (reason, user_id, exclude_family_id),
        )
    else:
        cur = await conn.execute(
            """
            UPDATE auth_sessions
            SET revoked_at = now(), revoke_reason = %s
            WHERE user_id = %s AND revoked_at IS NULL
            RETURNING family_id
            """,
            (reason, user_id),
        )
    rows = await cur.fetchall()
    return list({r["family_id"] for r in rows})


async def list_personal_tokens(
    conn: AsyncConnection[Any],
    ctx: UserContext,
) -> list[dict[str, Any]]:
    """List active (non-revoked, non-expired) personal tokens for ``ctx.user_id``."""
    cur = await conn.execute(
        """
        SELECT id, name, prefix, scopes, created_at, last_used_at, expires_at
        FROM personal_tokens
        WHERE user_id = %s
          AND revoked_at IS NULL
          AND (expires_at IS NULL OR expires_at > now())
        ORDER BY created_at DESC
        """,
        (ctx.user_id,),
    )
    return await cur.fetchall()


async def create_personal_token(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    *,
    name: str,
    prefix: str,
    secret_hash: bytes,
    scopes: Sequence[str],
    expires_in_days: int | None,
) -> dict[str, Any]:
    """Create a personal API token, enforcing the max 10 active tokens cap."""
    # Serialize concurrent token creations for the same user.
    await conn.execute("SELECT id FROM users WHERE id = %s FOR UPDATE", (ctx.user_id,))
    count_cur = await conn.execute(
        """
        SELECT count(*) AS cnt
        FROM personal_tokens
        WHERE user_id = %s
          AND revoked_at IS NULL
          AND (expires_at IS NULL OR expires_at > now())
        """,
        (ctx.user_id,),
    )
    count_row = await count_cur.fetchone()
    if count_row and int(count_row["cnt"]) >= MAX_ACTIVE_PERSONAL_TOKENS:
        raise ConflictError(
            f"Maximum of {MAX_ACTIVE_PERSONAL_TOKENS} active personal tokens reached.",
            code="token_limit_reached",
        )

    tid = new_uuid7()
    expires_at = (
        datetime.now(UTC) + timedelta(days=expires_in_days)
        if expires_in_days is not None
        else None
    )
    cur = await conn.execute(
        """
        INSERT INTO personal_tokens (id, user_id, prefix, secret_hash, name, scopes, expires_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id, name, prefix, scopes, created_at, last_used_at, expires_at
        """,
        (tid, ctx.user_id, prefix, secret_hash, name, scopes, expires_at),
    )
    row = await cur.fetchone()
    assert row is not None
    return dict(row)


async def get_personal_token_by_prefix(
    conn: AsyncConnection[Any],
    prefix: str,
) -> dict[str, Any] | None:
    """Look up a personal token and owning user status by its 8-char prefix."""
    cur = await conn.execute(
        """
        SELECT pt.id, pt.user_id, pt.prefix, pt.secret_hash, pt.scopes,
               pt.expires_at, pt.revoked_at, pt.last_used_at, u.status AS user_status
        FROM personal_tokens pt
        JOIN users u ON u.id = pt.user_id
        WHERE pt.prefix = %s
        """,
        (prefix,),
    )
    return await cur.fetchone()


async def is_personal_token_active(conn: AsyncConnection[Any], token_id: uuid.UUID) -> bool:
    cur = await conn.execute(
        """
        SELECT 1 FROM personal_tokens
        WHERE id = %s AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())
        """,
        (token_id,),
    )
    return await cur.fetchone() is not None


async def touch_personal_token_last_used(
    conn: AsyncConnection[Any],
    token_id: uuid.UUID,
) -> None:
    """Update ``last_used_at`` at most once per minute (SEC-1 §2.4)."""
    await conn.execute(
        """
        UPDATE personal_tokens
        SET last_used_at = now()
        WHERE id = %s
          AND (last_used_at IS NULL OR last_used_at < now() - interval '1 minute')
        """,
        (token_id,),
    )


async def revoke_personal_token(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    token_id: uuid.UUID,
) -> str:
    """Revoke a personal token owned by ``ctx.user_id``; returns its prefix (MU-1 404)."""
    cur = await conn.execute(
        """
        UPDATE personal_tokens
        SET revoked_at = now()
        WHERE id = %s AND user_id = %s AND revoked_at IS NULL
        RETURNING prefix
        """,
        (token_id, ctx.user_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise NotFoundError("Personal token not found.")
    return str(row["prefix"])


async def load_revocation_state(
    conn: AsyncConnection[Any],
) -> tuple[set[uuid.UUID], set[uuid.UUID], set[str]]:
    """Fetch revoked session families, disabled users, and revoked personal token prefixes.

    Families only from the last hour: access tokens issued before a revoke live ten minutes.
    """
    fam_cur = await conn.execute(
        "SELECT DISTINCT family_id FROM auth_sessions WHERE revoked_at > now() - interval '1 hour'"
    )
    revoked_families = {r["family_id"] for r in await fam_cur.fetchall()}

    user_cur = await conn.execute("SELECT id FROM users WHERE status = 'disabled'")
    disabled_users = {r["id"] for r in await user_cur.fetchall()}

    tok_cur = await conn.execute(
        "SELECT prefix FROM personal_tokens WHERE revoked_at IS NOT NULL"
    )
    revoked_prefixes = {str(r["prefix"]) for r in await tok_cur.fetchall()}

    return revoked_families, disabled_users, revoked_prefixes
