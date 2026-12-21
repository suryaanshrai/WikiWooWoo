"""Minimal SMTP delivery helper for M1 auth outbox flows and Mailpit integration tests."""

from __future__ import annotations

import uuid
from email.message import EmailMessage
from typing import Any

import aiosmtplib
import structlog
from psycopg import AsyncConnection

from wikiwoowoo.core.config import Settings

logger = structlog.get_logger(__name__)


async def send_smtp_message(
    settings: Settings,
    *,
    to_address: str,
    subject: str,
    body_text: str,
    message_id_seed: uuid.UUID,
) -> None:
    """Send a plain-text email via SMTP (supports Mailpit with SMTP_TLS_MODE='none')."""
    msg = EmailMessage()
    msg["From"] = settings.SMTP_FROM
    msg["To"] = to_address
    msg["Subject"] = subject
    msg["Message-ID"] = f"<{message_id_seed}@wikiwoowoo>"
    msg.set_content(body_text)

    use_tls = settings.SMTP_TLS_MODE == "smtps"
    start_tls = settings.SMTP_TLS_MODE == "starttls"
    username = settings.SMTP_USERNAME or None
    password = (
        settings.secrets.smtp_password.get_secret_value()
        if settings.secrets.smtp_password is not None
        else None
    )

    await aiosmtplib.send(
        msg,
        hostname=settings.SMTP_HOST,
        port=settings.SMTP_PORT,
        username=username,
        password=password,
        use_tls=use_tls,
        start_tls=start_tls,
        timeout=10.0,
    )


async def flush_outbound_emails(
    conn: AsyncConnection[Any],
    settings: Settings,
    *,
    limit: int = 20,
) -> int:
    """Claim and deliver queued auth emails, scrubbing sensitive links post-send (spec §13)."""
    cur = await conn.execute(
        """
        SELECT id, kind, to_address, subject, body_text, attempts
        FROM outbound_emails
        WHERE status IN ('queued', 'retry_wait') AND next_attempt_at <= now()
        ORDER BY
            CASE kind
                WHEN 'verify_email' THEN 0
                WHEN 'password_reset' THEN 0
                WHEN 'operator_alert' THEN 1
                ELSE 2
            END,
            created_at ASC
        LIMIT %s
        FOR UPDATE SKIP LOCKED
        """,
        (limit,),
    )
    rows = await cur.fetchall()
    sent_count = 0
    for row in rows:
        email_id: uuid.UUID = row["id"]
        kind: str = row["kind"]
        try:
            await send_smtp_message(
                settings,
                to_address=str(row["to_address"]),
                subject=str(row["subject"]),
                body_text=str(row["body_text"]),
                message_id_seed=email_id,
            )
            scrubbed_body = (
                "[scrubbed after delivery]"
                if kind in ("verify_email", "password_reset")
                else str(row["body_text"])
            )
            await conn.execute(
                """
                UPDATE outbound_emails
                SET status = 'sent',
                    sent_at = now(),
                    attempts = attempts + 1,
                    body_text = %s,
                    body_html = NULL,
                    lease_owner = NULL,
                    lease_expires_at = NULL
                WHERE id = %s
                """,
                (scrubbed_body, email_id),
            )
            sent_count += 1
        except Exception as exc:
            logger.warning(
                "outbound_email_send_failed",
                email_id=str(email_id),
                error=type(exc).__name__,
            )
            await conn.execute(
                """
                UPDATE outbound_emails
                SET status = 'retry_wait',
                    attempts = attempts + 1,
                    last_error = %s,
                    next_attempt_at = now() + interval '1 minute'
                WHERE id = %s
                """,
                (type(exc).__name__, email_id),
            )
    await conn.commit()
    return sent_count
