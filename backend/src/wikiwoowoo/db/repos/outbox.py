"""Queue of emails to send."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from psycopg import AsyncConnection

from wikiwoowoo.core.email_templates import render_email
from wikiwoowoo.core.ids import new_uuid7

EmailKind = Literal["verify_email", "password_reset", "run_finished", "operator_alert"]


async def enqueue_email(
    conn: AsyncConnection[Any],
    *,
    kind: EmailKind,
    to_address: str,
    subject: str,
    template: str,
    context: dict[str, Any],
    user_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Queue an email in the caller's transaction, so it is sent only if that commits."""
    body_text, body_html = render_email(template, **context)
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
