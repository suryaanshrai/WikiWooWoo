"""Outbound email outbox repository (ADR-007, spec §13)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from psycopg import AsyncConnection

from wikiwoowoo.core.ids import new_uuid7

EmailKind = Literal["verify_email", "password_reset", "run_finished", "operator_alert"]


async def enqueue_email(
    conn: AsyncConnection[Any],
    *,
    kind: EmailKind,
    to_address: str,
    subject: str,
    body_text: str,
    user_id: uuid.UUID | None = None,
    body_html: str | None = None,
) -> uuid.UUID:
    """Insert a queued outbound email inside the caller's transaction."""
    email_id = new_uuid7()
    await conn.execute(
        """
        INSERT INTO outbound_emails (
            id, user_id, kind, to_address, subject, body_text, body_html, status
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, 'queued')
        """,
        (email_id, user_id, kind, to_address, subject, body_text, body_html),
    )
    return email_id
