"""Operator admin CLI commands (users, spend-cap, report, flags, invites, outbox, alert, audit)."""

from __future__ import annotations

import asyncio
import json
import secrets
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated

import typer

from wikiwoowoo.cli.common import (
    connect_sync,
    current_actor,
    get_migrate_db_url,
    record_audit,
)
from wikiwoowoo.core.config import load_settings
from wikiwoowoo.worker.emails import send_direct_operator_alert

users_app = typer.Typer(help="Operator user moderation and quotas (D-79 C-6 plural).")
spend_cap_app = typer.Typer(help="Inspect and adjust global daily spend cap state.")
report_app = typer.Typer(help="Spend and billing reconciliation reports.")
flags_app = typer.Typer(help="Runtime kill switches stored in service_flags.")
invites_app = typer.Typer(help="Invite code management for invite_only registration.")
outbox_app = typer.Typer(help="Outbound email queue inspection and retries.")
alert_app = typer.Typer(help="Operator alerting diagnostics.")
audit_app = typer.Typer(help="Operator audit log entries.")


@users_app.command("list")
def users_list(
    status: Annotated[str | None, typer.Option("--status", help="Filter by user status.")] = None,
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """List users optionally filtered by status."""
    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        if status:
            rows = conn.execute(
                "SELECT id, email, status, daily_run_quota, created_at FROM users "
                "WHERE status = %s ORDER BY created_at DESC LIMIT 100",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, email, status, daily_run_quota, created_at FROM users "
                "ORDER BY created_at DESC LIMIT 100"
            ).fetchall()
    for r in rows:
        typer.echo(
            f"{r['id']}  {r['email']}  status={r['status']}  quota={r['daily_run_quota']}"
        )


@users_app.command("disable")
def users_disable(
    email: Annotated[str, typer.Argument(help="User email to disable.")],
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Disable a user and revoke active sessions and personal tokens."""
    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        with conn.transaction():
            user = conn.execute(
                "UPDATE users SET status = 'disabled' WHERE email = %s RETURNING id, email",
                (email,),
            ).fetchone()
            if user is None:
                typer.echo(f"User not found: {email}", err=True)
                raise typer.Exit(code=1)
            conn.execute(
                """
                UPDATE auth_sessions
                SET revoked_at = now(), revoke_reason = 'disabled'
                WHERE user_id = %s AND revoked_at IS NULL
                """,
                (user["id"],),
            )
            conn.execute(
                """
                UPDATE personal_tokens
                SET revoked_at = now()
                WHERE user_id = %s AND revoked_at IS NULL
                """,
                (user["id"],),
            )
            record_audit(
                conn,
                command="users disable",
                args={"email": email},
                result={"user_id": str(user["id"]), "status": "disabled"},
            )
    typer.echo(f"Disabled user {user['email']} ({user['id']}).")


@users_app.command("enable")
def users_enable(
    email: Annotated[str, typer.Argument(help="User email to re-enable.")],
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Re-enable a disabled user account."""
    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        with conn.transaction():
            user = conn.execute(
                """
                UPDATE users
                SET status = CASE
                    WHEN email_verified_at IS NOT NULL THEN 'active'
                    ELSE 'unverified'
                END
                WHERE email = %s
                RETURNING id, email, status
                """,
                (email,),
            ).fetchone()
            if user is None:
                typer.echo(f"User not found: {email}", err=True)
                raise typer.Exit(code=1)
            record_audit(
                conn,
                command="users enable",
                args={"email": email},
                result={"user_id": str(user["id"]), "status": user["status"]},
            )
    typer.echo(f"Enabled user {user['email']} -> status={user['status']}.")


@users_app.command("quota")
def users_quota(
    email: Annotated[str, typer.Argument(help="User email.")],
    daily_quota: Annotated[int, typer.Argument(min=0, help="Daily run quota override.")],
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Set a custom per-user daily run quota (D-55)."""
    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        with conn.transaction():
            user = conn.execute(
                "UPDATE users SET daily_run_quota = %s WHERE email = %s RETURNING id, email",
                (daily_quota, email),
            ).fetchone()
            if user is None:
                typer.echo(f"User not found: {email}", err=True)
                raise typer.Exit(code=1)
            record_audit(
                conn,
                command="users quota",
                args={"email": email, "daily_quota": daily_quota},
                result={"user_id": str(user["id"]), "daily_run_quota": daily_quota},
            )
    typer.echo(f"Set daily_run_quota={daily_quota} for {user['email']}.")


@spend_cap_app.command("status")
def spend_cap_status(
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Show today's daily_spend row and spend_capped service flag."""
    url = get_migrate_db_url(db_url)
    today = datetime.now(UTC).date()
    with connect_sync(url) as conn:
        spend = conn.execute(
            "SELECT day, spent_usd, reserved_usd, capped_at FROM daily_spend WHERE day = %s",
            (today,),
        ).fetchone()
        flag = conn.execute(
            "SELECT value, updated_at FROM service_flags WHERE key = 'spend_capped'"
        ).fetchone()
    if spend:
        typer.echo(
            f"day={spend['day']} spent_usd={spend['spent_usd']} "
            f"reserved_usd={spend['reserved_usd']} capped_at={spend['capped_at']}"
        )
    else:
        typer.echo(f"day={today} spent_usd=0.000000 reserved_usd=0.000000 capped_at=None")
    typer.echo(f"spend_capped flag: {flag['value'] if flag else False}")


@spend_cap_app.command("set")
def spend_cap_set(
    cap_usd: Annotated[str, typer.Argument(help="New daily cap override in USD.")],
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Set the spend cap for the rest of this UTC day and clear spend_capped (D-67)."""
    amount = Decimal(cap_usd)
    if amount <= 0:
        typer.echo("cap_usd must be > 0", err=True)
        raise typer.Exit(code=1)
    url = get_migrate_db_url(db_url)
    today = datetime.now(UTC).date()
    with connect_sync(url) as conn:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO service_flags (key, value, updated_at)
                VALUES ('spend_capped', 'false'::jsonb, now())
                ON CONFLICT (key) DO UPDATE SET value = 'false'::jsonb, updated_at = now()
                """
            )
            conn.execute(
                """
                INSERT INTO service_flags (key, value, updated_at)
                VALUES ('daily_spend_cap_override_usd', %s::jsonb, now())
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
                """,
                (json.dumps(str(amount)),),
            )
            conn.execute("UPDATE daily_spend SET capped_at = NULL WHERE day = %s", (today,))
            conn.execute("SELECT pg_notify('wk_queue', 'spend_cap_cleared')")
            record_audit(
                conn,
                command="spend-cap set",
                args={"cap_usd": str(amount)},
                result={"spend_capped": False, "override_usd": str(amount)},
            )
    typer.echo(f"Cleared spend_capped. Spend cap is {amount} USD until 00:00 UTC.")


@report_app.command("spend")
def report_spend(
    from_date: Annotated[str | None, typer.Option("--from", help="Start date YYYY-MM-DD.")] = None,
    to_date: Annotated[str | None, typer.Option("--to", help="End date YYYY-MM-DD.")] = None,
    today: Annotated[bool, typer.Option("--today", help="Report for current UTC day.")] = False,
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Aggregate llm_usage by (provider, model) over a UTC date range."""
    if today:
        start_d = end_d = datetime.now(UTC).date()
    else:
        start_d = date.fromisoformat(from_date) if from_date else datetime.now(UTC).date()
        end_d = date.fromisoformat(to_date) if to_date else start_d

    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        rows = conn.execute(
            """
            SELECT provider,
                   model,
                   count(*) FILTER (WHERE state = 'settled') AS settled_calls,
                   count(*) FILTER (WHERE state = 'abandoned') AS abandoned_calls,
                   coalesce(sum(cost_usd) FILTER (WHERE state = 'settled'), 0) AS settled_usd,
                   coalesce(
                       sum(reserved_usd) FILTER (WHERE state = 'abandoned'), 0
                   ) AS abandoned_reserved_usd
            FROM llm_usage
            WHERE created_at::date BETWEEN %s AND %s
            GROUP BY provider, model
            ORDER BY settled_usd DESC, provider, model
            """,
            (start_d, end_d),
        ).fetchall()

    typer.echo(f"Spend report ({start_d} .. {end_d} UTC):")
    if not rows:
        typer.echo("  (no llm_usage rows)")
        return
    for r in rows:
        typer.echo(
            f"  {r['provider']}/{r['model']}: settled_calls={r['settled_calls']} "
            f"settled_usd={r['settled_usd']} abandoned_calls={r['abandoned_calls']} "
            f"abandoned_reserved_usd={r['abandoned_reserved_usd']}"
        )


@flags_app.command("set")
def flags_set(
    key: Annotated[str, typer.Argument(help="Flag key in service_flags.")],
    value: Annotated[
        str, typer.Argument(help="JSON or plain string value (e.g. true, false, open).")
    ],
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Set a runtime kill-switch flag in service_flags and audit it (C-6)."""
    try:
        parsed_val = json.loads(value)
    except json.JSONDecodeError:
        parsed_val = value
    json_payload = json.dumps(parsed_val)

    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO service_flags (key, value, updated_at)
                VALUES (%s, %s::jsonb, now())
                ON CONFLICT (key) DO UPDATE
                    SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at
                """,
                (key, json_payload),
            )
            record_audit(
                conn,
                command="flags set",
                args={"key": key, "value": parsed_val},
                result={"key": key, "value": parsed_val},
            )
    typer.echo(f"Set service_flags[{key!r}] = {json_payload}")


@invites_app.command("create")
def invites_create(
    uses: Annotated[int, typer.Option("--uses", min=1, help="Maximum redemptions.")] = 1,
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Create an operator invite code for invite_only registration mode (C-6)."""
    code = f"wki_{secrets.token_urlsafe(12)}"
    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO invites (code, max_uses, uses, created_by)
                VALUES (%s, %s, 0, %s)
                """,
                (code, uses, current_actor()),
            )
            record_audit(
                conn,
                command="invites create",
                args={"uses": uses},
                result={"code_prefix": code[:8], "max_uses": uses},
            )
    typer.echo(f"Created invite code (max_uses={uses}): {code}")


@outbox_app.command("stats")
def outbox_stats(
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Print outbound_emails backlog counts grouped by status (C-6)."""
    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        rows = conn.execute(
            "SELECT status, count(*) AS cnt FROM outbound_emails GROUP BY status ORDER BY status"
        ).fetchall()
    if not rows:
        typer.echo("outbound_emails: empty")
        return
    for r in rows:
        typer.echo(f"  {r['status']}: {r['cnt']}")


@outbox_app.command("retry-failed")
def outbox_retry_failed(
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Requeue failed outbound_emails rows for immediate retry (C-6)."""
    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        with conn.transaction():
            rows = conn.execute(
                """
                UPDATE outbound_emails
                SET status = 'queued',
                    attempts = 0,
                    next_attempt_at = now(),
                    lease_owner = NULL,
                    lease_expires_at = NULL
                WHERE status = 'failed'
                RETURNING id
                """
            ).fetchall()
            conn.execute(
                "UPDATE notifications SET status = 'pending_retry'"
                " WHERE status = 'failed' AND email_id = ANY(%s)",
                ([r["id"] for r in rows],),
            )
            record_audit(
                conn,
                command="outbox retry-failed",
                args={},
                result={"requeued": len(rows)},
            )
    typer.echo(f"Requeued {len(rows)} failed outbound email(s).")


@alert_app.command("test")
def alert_test(
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Send a synthetic operator alert to configured webhook/outbox and audit it (C-6)."""
    settings = load_settings()
    sent = asyncio.run(
        send_direct_operator_alert(
            settings,
            alert_name="TestAlert",
            summary=f"Synthetic alert from `wikiwoowoo alert test` by {current_actor()}.",
        )
    )
    webhook_sent = sent["webhook_ok"]

    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        with conn.transaction():
            record_audit(
                conn,
                command="alert test",
                args={},
                result={
                    "webhook_sent": webhook_sent,
                    "email_sent": sent["smtp_ok"],
                    "ops_alert_email_configured": bool(settings.OPS_ALERT_EMAIL),
                },
            )
    typer.echo(
        f"Alert test complete (webhook_sent={webhook_sent}, email_sent={sent['smtp_ok']}, "
        f"ops_alert_email_configured={bool(settings.OPS_ALERT_EMAIL)})."
    )
    if (settings.OPS_WEBHOOK_URL and not webhook_sent) or (
        settings.OPS_ALERT_EMAIL and not sent["smtp_ok"]
    ):
        raise typer.Exit(code=1)


@audit_app.command("note")
def audit_note(
    message: Annotated[str, typer.Argument(help="Manual audit note to record.")],
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Append a manual operator note to operator_audit."""
    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        with conn.transaction():
            record_audit(
                conn,
                command="audit note",
                args={"message": message},
                result={"recorded": True},
            )
    typer.echo("Recorded audit note.")
