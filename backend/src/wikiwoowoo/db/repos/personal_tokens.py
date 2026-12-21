"""Personal API tokens."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection

from wikiwoowoo.core.errors import ConflictError, NotFoundError
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext

MAX_ACTIVE_PERSONAL_TOKENS = 10


async def list_personal_tokens(
    conn: AsyncConnection[Any],
    ctx: UserContext,
) -> list[dict[str, Any]]:
    """List the user's tokens that still work."""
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
    """Create a personal API token unless the user already has the maximum."""
    # Two requests at the same time must not both take the last free slot.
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
    assert count_row is not None
    if count_row["cnt"] >= MAX_ACTIVE_PERSONAL_TOKENS:
        raise ConflictError(
            f"Maximum of {MAX_ACTIVE_PERSONAL_TOKENS} active personal tokens reached.",
            code="token_limit_reached",
        )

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
        (new_uuid7(), ctx.user_id, prefix, secret_hash, name, scopes, expires_at),
    )
    row: dict[str, Any] | None = await cur.fetchone()
    assert row is not None
    return row


async def get_personal_token_by_prefix(
    conn: AsyncConnection[Any],
    prefix: str,
) -> dict[str, Any] | None:
    """Return the token row together with the status of its user."""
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
    """Update ``last_used_at`` at most once per minute."""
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
    """Revoke one of the user's tokens and return its prefix."""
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
