"""Notifications repository for browser ACK and SMTP escalation (FR-6, FR-9, FR-10, D-70)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from psycopg import AsyncConnection

from wikiwoowoo.core.errors import NotFoundError
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos.events import plain_end_reason, sanitize_template_text

_TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "templates" / "emails"
_jinja_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATES_DIR)),
    autoescape=select_autoescape(("html.j2", "html", "xml")),
    trim_blocks=True,
    lstrip_blocks=True,
)


def format_notification_payload(
    *,
    notification_id: uuid.UUID,
    run_id: uuid.UUID,
    chat_id: uuid.UUID,
    status: str,
    end_reason: str | None,
    question: str,
) -> dict[str, Any]:
    """Build SEC-3 safe plain-text ``notification.due`` payload (notifications.md §3.3)."""
    q_preview = sanitize_template_text(question, max_len=120)
    if status == "completed":
        title = "Research finished"
        body = q_preview
    elif status == "completed_with_gaps":
        title = "Research finished with gaps"
        body = q_preview
    elif status == "failed":
        title = "Research run failed"
        body = sanitize_template_text(f"{plain_end_reason(end_reason)} - {q_preview}", max_len=120)
    elif status == "cancelled" and end_reason == "inactivity_timeout":
        title = "Research ended due to inactivity"
        body = sanitize_template_text(f"Clarification timed out - {q_preview}", max_len=120)
    else:
        title = "Research cancelled"
        body = q_preview

    return {
        "notification_id": str(notification_id),
        "run_id": str(run_id),
        "chat_id": str(chat_id),
        "status": status,
        "end_reason": end_reason,
        "title": title,
        "body": body,
        "tag": f"wk-notif-{notification_id}",
        "target_path": f"/chats/{chat_id}?run={run_id}",
    }


def render_run_finished_email(
    *,
    public_base_url: str,
    chat_id: uuid.UUID,
    run_id: uuid.UUID,
    question: str,
    run_status: str,
    end_reason: str | None,
    answer_summary: str | None,
    include_answer_summary: bool = True,
) -> tuple[str, str, str]:
    """Render ``(subject, body_text, body_html)`` for a run-finished notification email."""
    question_short = sanitize_template_text(question, max_len=80)
    question_preview = sanitize_template_text(question, max_len=140)
    target_url = f"{public_base_url.rstrip('/')}/chats/{chat_id}?run={run_id}"

    if run_status == "completed":
        subject = f"[WikiWooWoo] Research finished: {question_short}"
        headline = "Your research is finished"
    elif run_status == "completed_with_gaps":
        subject = f"[WikiWooWoo] Research finished with gaps: {question_short}"
        headline = "Your research finished with gaps"
    elif run_status == "failed":
        subject = f"[WikiWooWoo] Research failed: {question_short}"
        headline = f"Your research run failed ({plain_end_reason(end_reason)})"
    elif run_status == "cancelled" and end_reason == "inactivity_timeout":
        subject = f"[WikiWooWoo] Research ended due to inactivity: {question_short}"
        headline = "Your research run ended due to inactivity"
    else:
        subject = f"[WikiWooWoo] Research cancelled: {question_short}"
        headline = "Your research run was cancelled"

    summary_text = ""
    if (
        include_answer_summary
        and answer_summary
        and run_status in ("completed", "completed_with_gaps")
    ):
        summary_text = sanitize_template_text(answer_summary, max_len=500)

    context = {
        "headline": headline,
        "question_preview": question_preview,
        "summary_text": summary_text,
        "end_reason_plain": plain_end_reason(end_reason),
        "run_status": run_status,
        "target_url": target_url,
    }
    body_text = _jinja_env.get_template("run_finished.txt.j2").render(**context)
    body_html = _jinja_env.get_template("run_finished.html.j2").render(**context)
    return subject, body_text, body_html


def render_operator_alert_email(
    *,
    alert_name: str,
    summary: str,
    details: dict[str, Any] | None = None,
) -> tuple[str, str, str]:
    """Render ``(subject, body_text, body_html)`` for an operator alert email."""
    safe_name = sanitize_template_text(alert_name, max_len=80)
    context = {
        "alert_name": safe_name,
        "summary": sanitize_template_text(summary, max_len=400),
        "details": details or {},
    }
    subject = f"[WikiWooWoo ALERT] {safe_name}"
    body_text = _jinja_env.get_template("operator_alert.txt.j2").render(**context)
    body_html = _jinja_env.get_template("operator_alert.html.j2").render(**context)
    return subject, body_text, body_html


async def create_notification_for_terminal_run(
    conn: AsyncConnection[Any],
    *,
    run_id: uuid.UUID,
    user_id: uuid.UUID,
    run_status: str,
    end_reason: str | None,
    browser_ack_seconds: int = 30,
    now: datetime | None = None,
) -> tuple[uuid.UUID, str]:
    """Insert the single ``notifications`` row for a terminal run (Invariant I6).

    ``user_cancelled`` creates a ``skipped`` row per D-70; all other terminal outcomes
    start in ``pending_browser`` with ``browser_deadline_at = now + browser_ack_seconds``.
    """
    existing_cur = await conn.execute(
        "SELECT id, status FROM notifications WHERE run_id = %s",
        (run_id,),
    )
    existing = await existing_cur.fetchone()
    if existing is not None:
        return existing["id"], str(existing["status"])

    notif_id = new_uuid7()
    if run_status == "cancelled" and end_reason == "user_cancelled":
        status = "skipped"
        deadline = None
    else:
        status = "pending_browser"
        ts = now if now is not None else datetime.now(UTC)
        deadline = ts + timedelta(seconds=browser_ack_seconds)

    await conn.execute(
        """
        INSERT INTO notifications (id, run_id, user_id, status, browser_deadline_at)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (notif_id, run_id, user_id, status, deadline),
    )
    return notif_id, status


async def get_notification_for_run(
    conn: AsyncConnection[Any],
    run_id: uuid.UUID,
) -> dict[str, Any] | None:
    """Fetch notification summary for ``RunDetail``."""
    cur = await conn.execute(
        """
        SELECT id, run_id, status, attempts, delivered_at, last_error, acked_at
        FROM notifications
        WHERE run_id = %s
        """,
        (run_id,),
    )
    row = await cur.fetchone()
    return dict(row) if row is not None else None


async def list_pending_notifications(
    conn: AsyncConnection[Any],
    user_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """List ``pending_browser`` notifications for ``/v1/stream`` ``hello`` reconciliation."""
    cur = await conn.execute(
        """
        SELECT n.id, n.run_id, n.status, r.chat_id, r.end_reason, r.question
        FROM notifications n
        JOIN runs r ON r.id = n.run_id
        WHERE n.user_id = %s AND n.status = 'pending_browser'
        ORDER BY n.created_at ASC
        """,
        (user_id,),
    )
    rows = await cur.fetchall()
    return [
        {
            "notification_id": str(r["id"]),
            "run_id": str(r["run_id"]),
            "chat_id": str(r["chat_id"]),
            "status": str(r["status"]),
            "end_reason": r["end_reason"],
            "question_preview": sanitize_template_text(str(r["question"]), max_len=120),
        }
        for r in rows
    ]


async def ack_notification(
    conn: AsyncConnection[Any],
    ctx: UserContext,
    notification_id: uuid.UUID,
) -> dict[str, Any]:
    """Atomically acknowledge a notification owned by ``ctx.user_id`` (notifications.md §3.2).

    If status is ``pending_browser`` or ``pending_email`` (unsent), transitions to
    ``delivered_browser`` and supersedes any still-queued outbound email row.
    """
    prev_cur = await conn.execute(
        """
        SELECT id, run_id, status, email_id
        FROM notifications
        WHERE id = %s AND user_id = %s
        FOR UPDATE
        """,
        (notification_id, ctx.user_id),
    )
    prev = await prev_cur.fetchone()
    if prev is None:
        raise NotFoundError("Notification not found.")

    upd_cur = await conn.execute(
        """
        UPDATE notifications
        SET
            acked_at = COALESCE(acked_at, now()),
            delivered_at = CASE
                WHEN status IN ('pending_browser', 'pending_email') THEN now()
                ELSE delivered_at
            END,
            status = CASE
                WHEN status IN ('pending_browser', 'pending_email') THEN 'delivered_browser'
                ELSE status
            END
        WHERE id = %s AND user_id = %s
        RETURNING id, run_id, status, acked_at, delivered_at
        """,
        (notification_id, ctx.user_id),
    )
    updated = await upd_cur.fetchone()
    assert updated is not None

    if prev["status"] == "pending_email" and prev["email_id"] is not None:
        await conn.execute(
            """
            UPDATE outbound_emails
            SET status = 'sent',
                last_error = 'superseded_by_browser_ack',
                sent_at = COALESCE(sent_at, now())
            WHERE id = (
                -- Never wait here: the mail worker locks these two rows in the other order.
                SELECT id FROM outbound_emails
                WHERE id = %s AND status = 'queued'
                FOR UPDATE SKIP LOCKED
            )
            """,
            (prev["email_id"],),
        )

    return dict(updated)


async def escalate_due_browser_notifications(
    conn: AsyncConnection[Any],
    *,
    public_base_url: str,
    require_verified_email: bool,
    include_answer_summary: bool = True,
    batch_size: int = 50,
) -> int:
    """Escalate overdue ``pending_browser`` notifications into ``outbound_emails``."""
    due_cur = await conn.execute(
        """
        SELECT n.id, n.run_id, n.user_id, u.email, u.status AS user_status,
               u.email_verified_at, r.chat_id, r.question, r.status AS run_status,
               r.end_reason, a.summary AS answer_summary
        FROM notifications n
        JOIN users u ON u.id = n.user_id
        JOIN runs r ON r.id = n.run_id
        LEFT JOIN answers a ON a.run_id = r.id
        WHERE n.status = 'pending_browser'
          AND n.browser_deadline_at <= now()
        ORDER BY n.browser_deadline_at ASC
        LIMIT %s
        FOR UPDATE OF n SKIP LOCKED
        """,
        (batch_size,),
    )
    rows = await due_cur.fetchall()
    escalated = 0
    for row in rows:
        notif_id: uuid.UUID = row["id"]
        if row["user_status"] == "disabled" or (
            require_verified_email and row["email_verified_at"] is None
        ):
            await conn.execute(
                "UPDATE notifications SET status = 'skipped' WHERE id = %s",
                (notif_id,),
            )
            continue

        subject, body_text, body_html = render_run_finished_email(
            public_base_url=public_base_url,
            chat_id=row["chat_id"],
            run_id=row["run_id"],
            question=str(row["question"]),
            run_status=str(row["run_status"]),
            end_reason=row["end_reason"],
            answer_summary=row["answer_summary"],
            include_answer_summary=include_answer_summary,
        )
        email_id = new_uuid7()
        await conn.execute(
            """
            INSERT INTO outbound_emails (
                id, user_id, kind, to_address, subject, body_text, body_html, status
            )
            VALUES (%s, %s, 'run_finished', %s, %s, %s, %s, 'queued')
            """,
            (email_id, row["user_id"], str(row["email"]), subject, body_text, body_html),
        )
        await conn.execute(
            """
            UPDATE notifications
            SET status = 'pending_email', email_id = %s
            WHERE id = %s
            """,
            (email_id, notif_id),
        )
        escalated += 1
    return escalated
