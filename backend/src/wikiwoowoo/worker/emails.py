"""Outbound email dispatcher with 5-attempt D-78 backoff and direct alert bypass (REL-3/4)."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlparse

import aiosmtplib
import httpx
import structlog
from psycopg import AsyncConnection

from wikiwoowoo.core.config import Settings
from wikiwoowoo.core.metrics import (
    wk_email_outbox_backlog,
    wk_notification_delivery_seconds,
    wk_notifications_total,
)
from wikiwoowoo.db.repos.notifications import render_operator_alert_email

logger = structlog.get_logger(__name__)

# Attempt 1 is immediate; retries after failures 1..4 wait 1m, 5m, 30m, 6h (D-78).
MAX_EMAIL_ATTEMPTS = 5
RETRY_BACKOFF: tuple[timedelta, ...] = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=6),
)
EMAIL_LEASE_SECONDS = 60
SMTP_CONNECT_TIMEOUT_SECONDS = 10.0
SMTP_OPERATION_TIMEOUT_SECONDS = 30.0

SendEmailFn = Callable[..., Awaitable[None]]


def _is_permanent_smtp_error(exc: Exception) -> bool:
    """Return True for hard SMTP 5xx permanent rejections (no retry)."""
    if isinstance(exc, aiosmtplib.SMTPAuthenticationError):
        return False  # our login is wrong, not the mail: an operator can still fix it
    if isinstance(exc, aiosmtplib.SMTPRecipientsRefused):
        return all(500 <= int(r.code) < 600 for r in exc.recipients)
    if isinstance(exc, aiosmtplib.SMTPResponseException):
        return 500 <= int(exc.code) < 600
    return False


def _message_id_domain(settings: Settings) -> str:
    parsed = urlparse(settings.PUBLIC_BASE_URL)
    return parsed.hostname or "wikiwoowoo.local"


def _build_email_message(
    settings: Settings,
    *,
    email_id: uuid.UUID,
    to_address: str,
    subject: str,
    body_text: str,
    body_html: str | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = settings.SMTP_FROM
    msg["To"] = to_address
    msg["Subject"] = subject
    msg["Message-ID"] = f"<email-{email_id}@{_message_id_domain(settings)}>"
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content(body_text)
    if body_html:
        msg.add_alternative(body_html, subtype="html")
    return msg


async def default_send_smtp(
    settings: Settings,
    *,
    email_id: uuid.UUID,
    to_address: str,
    subject: str,
    body_text: str,
    body_html: str | None = None,
) -> None:
    """Send an email via ``aiosmtplib`` respecting TLS mode and timeouts."""
    msg = _build_email_message(
        settings,
        email_id=email_id,
        to_address=to_address,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
    )
    use_tls = settings.SMTP_TLS_MODE == "smtps"
    start_tls = settings.SMTP_TLS_MODE == "starttls"
    username = settings.SMTP_USERNAME or None
    password = (
        settings.secrets.smtp_password.get_secret_value()
        if settings.secrets.smtp_password is not None
        else None
    )
    async with asyncio.timeout(SMTP_OPERATION_TIMEOUT_SECONDS):
        await aiosmtplib.send(
            msg,
            hostname=settings.SMTP_HOST,
            port=settings.SMTP_PORT,
            username=username,
            password=password,
            use_tls=use_tls,
            start_tls=start_tls,
            timeout=SMTP_CONNECT_TIMEOUT_SECONDS,
        )


def compute_retry_delay(attempt_number: int) -> timedelta:
    """Return backoff wait after ``attempt_number`` failed (1-indexed: 1..4)."""
    idx = min(max(0, attempt_number - 1), len(RETRY_BACKOFF) - 1)
    return RETRY_BACKOFF[idx]


def _safe_error_text(exc: Exception) -> str:
    if isinstance(exc, aiosmtplib.SMTPResponseException):
        msg = f"SMTP {exc.code}: {exc.message}"
    else:
        msg = f"{type(exc).__name__}: {exc}"
    return msg[:500]


async def reclaim_stale_email_leases(conn: AsyncConnection[Any]) -> int:
    """Move stale ``sending`` leases back to ``retry_wait`` or ``failed``."""
    cur = await conn.execute(
        """
        UPDATE outbound_emails
        SET status = CASE WHEN attempts >= %s THEN 'failed' ELSE 'retry_wait' END,
            next_attempt_at = now(),
            lease_owner = NULL,
            lease_expires_at = NULL,
            last_error = COALESCE(last_error, 'sending_lease_expired')
        WHERE status = 'sending' AND lease_expires_at < now()
        RETURNING id, status
        """,
        (MAX_EMAIL_ATTEMPTS,),
    )
    rows = await cur.fetchall()
    for row in rows:
        await conn.execute(
            """
            UPDATE notifications
            SET status = %s, last_error = COALESCE(last_error, 'sending_lease_expired')
            WHERE email_id = %s AND status IN ('pending_email', 'sending', 'pending_retry')
            """,
            ("failed" if row["status"] == "failed" else "pending_retry", row["id"]),
        )
    return len(rows)


async def claim_due_emails(
    conn: AsyncConnection[Any],
    *,
    worker_id: str,
    batch_size: int = 10,
    lease_seconds: int = EMAIL_LEASE_SECONDS,
) -> list[dict[str, Any]]:
    """Claim up to ``batch_size`` due emails ordered by priority (auth > alert > run)."""
    cur = await conn.execute(
        """
        UPDATE outbound_emails
        SET status = 'sending',
            lease_owner = %s,
            lease_expires_at = now() + make_interval(secs => %s),
            attempts = attempts + 1
        WHERE id IN (
            SELECT id
            FROM outbound_emails
            WHERE status IN ('queued', 'retry_wait')
              AND next_attempt_at <= now()
            ORDER BY
                CASE kind
                    WHEN 'verify_email' THEN 0
                    WHEN 'password_reset' THEN 0
                    WHEN 'operator_alert' THEN 1
                    ELSE 2
                END,
                next_attempt_at ASC
            LIMIT %s
            FOR UPDATE SKIP LOCKED
        )
        RETURNING id, user_id, kind, to_address, subject, body_text, body_html,
                  attempts, created_at
        """,
        (worker_id, lease_seconds, batch_size),
    )
    rows = await cur.fetchall()
    await conn.execute(
        """
        UPDATE notifications SET status = 'sending'
        WHERE email_id = ANY(%s) AND status IN ('pending_email', 'pending_retry')
        """,
        ([r["id"] for r in rows],),
    )
    return [dict(r) for r in rows]


async def dispatch_email_batch(
    conn: AsyncConnection[Any],
    settings: Settings,
    *,
    worker_id: str,
    batch_size: int = 10,
    send_fn: SendEmailFn | None = None,
) -> dict[str, int]:
    """Reclaim stale leases, then claim, send and settle up to ``batch_size`` due emails.

    One at a time: a lease is 60 s and one send may take 30 s, so a claimed batch could run out
    of its leases and be sent again by another worker.
    """
    sender = send_fn or default_send_smtp
    reclaimed = await reclaim_stale_email_leases(conn)
    stats = {"reclaimed": reclaimed, "sent": 0, "retry_wait": 0, "failed": 0}
    for _ in range(batch_size):
        claimed = await claim_due_emails(conn, worker_id=worker_id, batch_size=1)
        await conn.commit()
        if not claimed:
            break
        row = claimed[0]
        email_id: uuid.UUID = row["id"]
        kind = str(row["kind"])
        attempts = int(row["attempts"])
        start = time.monotonic()

        try:
            await sender(
                settings,
                email_id=email_id,
                to_address=str(row["to_address"]),
                subject=str(row["subject"]),
                body_text=str(row["body_text"]),
                body_html=row.get("body_html"),
            )
        except Exception as exc:
            err_text = _safe_error_text(exc)
            permanent = _is_permanent_smtp_error(exc) or attempts >= MAX_EMAIL_ATTEMPTS
            smtp_code = (
                int(exc.code) if isinstance(exc, aiosmtplib.SMTPResponseException) else None
            )
            logger.warning(
                "email_send_failed",
                email_id=str(email_id),
                kind=kind,
                attempt=attempts,
                smtp_code=smtp_code,
                permanent=permanent,
                latency_ms=round((time.monotonic() - start) * 1000, 1),
            )
            if permanent:
                await conn.execute(
                    """
                    UPDATE outbound_emails
                    SET status = 'failed',
                        last_error = %s,
                        lease_owner = NULL,
                        lease_expires_at = NULL
                    WHERE id = %s
                    """,
                    (err_text, email_id),
                )
                if kind == "run_finished":
                    await conn.execute(
                        """
                        UPDATE notifications
                        SET status = 'failed', attempts = %s, last_error = %s
                        WHERE email_id = %s
                          AND status IN ('pending_email', 'sending', 'pending_retry')
                        """,
                        (attempts, err_text, email_id),
                    )
                    wk_notifications_total.labels(outcome="failed").inc()
                stats["failed"] += 1
            else:
                backoff = compute_retry_delay(attempts)
                await conn.execute(
                    """
                    UPDATE outbound_emails
                    SET status = 'retry_wait',
                        next_attempt_at = now() + make_interval(secs => %s),
                        last_error = %s,
                        lease_owner = NULL,
                        lease_expires_at = NULL
                    WHERE id = %s
                    """,
                    (backoff.total_seconds(), err_text, email_id),
                )
                if kind == "run_finished":
                    await conn.execute(
                        """
                        UPDATE notifications
                        SET status = 'pending_retry', attempts = %s, last_error = %s
                        WHERE email_id = %s
                          AND status IN ('pending_email', 'sending', 'pending_retry')
                        """,
                        (attempts, err_text, email_id),
                    )
                stats["retry_wait"] += 1
            await conn.commit()
            continue

        # Success: scrub auth secrets post-send (notifications.md §5.2).
        scrubbed_body = (
            "[scrubbed]" if kind in ("verify_email", "password_reset") else str(row["body_text"])
        )
        scrubbed_html = None if kind in ("verify_email", "password_reset") else row.get("body_html")
        await conn.execute(
            """
            UPDATE outbound_emails
            SET status = 'sent',
                sent_at = now(),
                body_text = %s,
                body_html = %s,
                lease_owner = NULL,
                lease_expires_at = NULL
            WHERE id = %s
            """,
            (scrubbed_body, scrubbed_html, email_id),
        )
        if kind == "run_finished":
            await conn.execute(
                """
                UPDATE notifications
                SET status = CASE
                        WHEN status IN ('pending_email', 'sending', 'pending_retry')
                        THEN 'delivered_email'
                        ELSE status
                    END,
                    delivered_at = COALESCE(delivered_at, now()),
                    attempts = %s
                WHERE email_id = %s
                """,
                (attempts, email_id),
            )
            wk_notifications_total.labels(outcome="delivered_email").inc()
            wk_notification_delivery_seconds.labels(channel="email").observe(
                time.monotonic() - start
            )
        await conn.commit()
        logger.info(
            "email_sent",
            email_id=str(email_id),
            kind=kind,
            attempt=attempts,
            latency_ms=round((time.monotonic() - start) * 1000, 1),
        )
        stats["sent"] += 1

    return stats


async def update_outbox_backlog_metrics(conn: AsyncConnection[Any]) -> dict[str, int]:
    """Update D-79 C-5 ``wk_email_outbox_backlog{status}`` gauges."""
    cur = await conn.execute(
        "SELECT status, count(*)::int AS cnt FROM outbound_emails GROUP BY status"
    )
    counts = {str(r["status"]): int(r["cnt"]) for r in await cur.fetchall()}
    for st in ("queued", "sending", "retry_wait", "failed"):
        wk_email_outbox_backlog.labels(status=st).set(counts.get(st, 0))
    return counts


async def send_direct_operator_alert(
    settings: Settings,
    *,
    alert_name: str,
    summary: str,
    details: dict[str, Any] | None = None,
    send_fn: SendEmailFn | None = None,
) -> dict[str, bool]:
    """Bypass ``outbound_emails`` for ``EmailOutboxStalled`` / critical alerts."""
    webhook_ok = False
    smtp_ok = False

    if settings.OPS_WEBHOOK_URL:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    settings.OPS_WEBHOOK_URL,
                    json={"alert": alert_name, "summary": summary, "details": details or {}},
                )
                resp.raise_for_status()
            webhook_ok = True
        except Exception as exc:
            logger.warning("operator_alert_webhook_failed", alert=alert_name, error=str(exc))

    if settings.OPS_ALERT_EMAIL:
        sender = send_fn or default_send_smtp
        subject, body_text, body_html = render_operator_alert_email(
            alert_name=alert_name,
            summary=summary,
            details=details,
        )
        try:
            await sender(
                settings,
                email_id=uuid.uuid4(),
                to_address=settings.OPS_ALERT_EMAIL,
                subject=subject,
                body_text=body_text,
                body_html=body_html,
            )
            smtp_ok = True
        except Exception as exc:
            logger.warning("operator_alert_smtp_failed", alert=alert_name, error=str(exc))

    return {"webhook_ok": webhook_ok, "smtp_ok": smtp_ok}


class EmailDispatcher:
    """Periodic worker coroutine polling ``outbound_emails`` every 5 seconds."""

    def __init__(
        self,
        *,
        pool: Any,
        settings: Settings,
        worker_id: str,
        poll_interval_seconds: float = 5.0,
        send_fn: SendEmailFn | None = None,
    ) -> None:
        self._pool = pool
        self._settings = settings
        self._worker_id = worker_id
        self._poll_interval = poll_interval_seconds
        self._send_fn = send_fn
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run_loop(), name="wk-email-dispatcher")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            # A mail the server already accepted would be sent again if we cut it off here.
            await asyncio.wait({self._task}, timeout=SMTP_OPERATION_TIMEOUT_SECONDS)
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def run_once(self) -> dict[str, int]:
        async with self._pool.connection() as conn:
            return await dispatch_email_batch(
                conn,
                self._settings,
                worker_id=self._worker_id,
                batch_size=1,
                send_fn=self._send_fn,
            )

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                stats = await self.run_once()
                if stats["sent"] + stats["retry_wait"] + stats["failed"] > 0:
                    continue  # more may be waiting
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("email_dispatcher_loop_error", error=str(exc))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._poll_interval)
            except TimeoutError:
                continue
