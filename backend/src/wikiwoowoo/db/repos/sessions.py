"""Browser sessions: refresh token rotation, reuse detection and revocation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection

from wikiwoowoo.auth.tokens import REFRESH_ABSOLUTE_DAYS, REFRESH_IDLE_DAYS
from wikiwoowoo.core.errors import AppError, ForbiddenError, UnauthorizedError
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.repos import users as users_repo

# A reload or a restart can lose the reply with the new token, so the old one works a bit longer.
ROTATION_GRACE = timedelta(seconds=30)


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
    """Start a session, or continue ``family_id`` with a new refresh token."""
    now = datetime.now(UTC)
    if expires_at is None:
        expires_at = now + timedelta(days=REFRESH_ABSOLUTE_DAYS)
    idle_expires_at = min(now + timedelta(days=REFRESH_IDLE_DAYS), expires_at)
    cur = await conn.execute(
        """
        INSERT INTO auth_sessions (
            id, user_id, family_id, refresh_hash, idle_expires_at, expires_at,
            user_agent, ip_hash
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, user_id, family_id, idle_expires_at, expires_at
        """,
        (
            new_uuid7(),
            user_id,
            family_id or new_uuid7(),
            refresh_hash,
            idle_expires_at,
            expires_at,
            user_agent,
            ip_hash,
        ),
    )
    row: dict[str, Any] | None = await cur.fetchone()
    assert row is not None
    return row


@dataclass(frozen=True, slots=True)
class RotationResult:
    """Errors are returned, not raised: the caller must first commit a detected reuse."""

    user: dict[str, Any] | None = None
    session: dict[str, Any] | None = None
    reused_family_id: uuid.UUID | None = None
    error: AppError | None = None


def _refused(message: str, code: str) -> RotationResult:
    return RotationResult(error=UnauthorizedError(message, code=code))


async def rotate_auth_session(
    conn: AsyncConnection[Any],
    *,
    old_refresh_hash: bytes,
    new_refresh_hash: bytes,
    user_agent: str | None = None,
    ip_hash: bytes | None = None,
) -> RotationResult:
    """Swap a refresh token for a new one; an old token used again ends the session family."""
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
        return _refused("Invalid refresh token.", "token_expired")

    family_id: uuid.UUID = row["family_id"]
    now = datetime.now(UTC)
    if row["rotated_at"] is not None and now - row["rotated_at"] > ROTATION_GRACE:
        await _revoke_family(conn, family_id, reason="reuse_detected")
        return RotationResult(
            reused_family_id=family_id,
            error=UnauthorizedError(
                "Session reuse detected. Please sign in again.", code="session_reuse_detected"
            ),
        )

    # Any revoked row ends the family: a revoke cannot see a row that a refresh running at the
    # same moment has not committed yet.
    revoked_cur = await conn.execute(
        "SELECT 1 FROM auth_sessions WHERE family_id = %s AND revoked_at IS NOT NULL LIMIT 1",
        (family_id,),
    )
    if await revoked_cur.fetchone() is not None:
        return _refused("Session has been revoked.", "token_revoked")
    if row["idle_expires_at"] <= now or row["expires_at"] <= now:
        return _refused("Session expired.", "token_expired")

    user = await users_repo.get_user_by_id(conn, row["user_id"])
    if user is None:
        return _refused("Account not found.", "unauthenticated")
    if user["status"] == "disabled":
        return RotationResult(
            error=ForbiddenError("This account has been disabled.", code="account_disabled")
        )

    await conn.execute(
        """
        UPDATE auth_sessions
        SET rotated_at = COALESCE(rotated_at, now()), last_used_at = now()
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


async def _revoke_family(conn: AsyncConnection[Any], family_id: uuid.UUID, *, reason: str) -> None:
    await conn.execute(
        """
        UPDATE auth_sessions
        SET revoked_at = now(), revoke_reason = %s
        WHERE family_id = %s AND revoked_at IS NULL
        """,
        (reason, family_id),
    )


async def revoke_session_by_refresh_hash(
    conn: AsyncConnection[Any],
    *,
    refresh_hash: bytes,
    all_sessions: bool = False,
) -> list[uuid.UUID]:
    """End the session with this refresh token, or all sessions of its user."""
    cur = await conn.execute(
        "SELECT user_id, family_id FROM auth_sessions WHERE refresh_hash = %s",
        (refresh_hash,),
    )
    row = await cur.fetchone()
    if row is None:
        return []
    if all_sessions:
        return await revoke_all_user_sessions(conn, row["user_id"], reason="logout")
    family_id: uuid.UUID = row["family_id"]
    await _revoke_family(conn, family_id, reason="logout")
    return [family_id]


async def revoke_all_user_sessions(
    conn: AsyncConnection[Any],
    user_id: uuid.UUID,
    *,
    reason: str,
    exclude_family_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """End all sessions of a user except ``exclude_family_id``; returns the ended families."""
    cur = await conn.execute(
        """
        UPDATE auth_sessions
        SET revoked_at = now(), revoke_reason = %s
        WHERE user_id = %s AND family_id IS DISTINCT FROM %s AND revoked_at IS NULL
        RETURNING family_id
        """,
        (reason, user_id, exclude_family_id),
    )
    return list({row["family_id"] for row in await cur.fetchall()})


async def load_revocation_state(
    conn: AsyncConnection[Any],
) -> tuple[set[uuid.UUID], set[uuid.UUID], set[str]]:
    """Return revoked session families, disabled users and revoked personal token prefixes.

    Families only from the last hour: access tokens issued before a revoke live ten minutes.
    """
    families_cur = await conn.execute(
        "SELECT DISTINCT family_id FROM auth_sessions WHERE revoked_at > now() - interval '1 hour'"
    )
    revoked_families = {r["family_id"] for r in await families_cur.fetchall()}

    users_cur = await conn.execute("SELECT id FROM users WHERE status = 'disabled'")
    disabled_users = {r["id"] for r in await users_cur.fetchall()}

    tokens_cur = await conn.execute(
        "SELECT prefix FROM personal_tokens WHERE revoked_at IS NOT NULL"
    )
    revoked_prefixes = {str(r["prefix"]) for r in await tokens_cur.fetchall()}

    return revoked_families, disabled_users, revoked_prefixes
