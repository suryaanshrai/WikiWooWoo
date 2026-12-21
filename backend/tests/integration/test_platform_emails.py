"""Outbox and notification delivery: no duplicate mail, honest retry status (FR-6, FR-10)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import aiosmtplib
import psycopg
import pytest
from typer.testing import CliRunner

from tests.integration.test_guards import Env, _until, env  # noqa: F401
from wikiwoowoo.cli.main import app as cli_app
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import notifications as notif_repo
from wikiwoowoo.worker.emails import (
    EmailDispatcher,
    _is_permanent_smtp_error,
    dispatch_email_batch,
    reclaim_stale_email_leases,
)
from wikiwoowoo.worker.leader import MaintenanceLeader

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _finished_run_mail(env: Env, name: str) -> tuple[UserContext, uuid.UUID]:  # noqa: F811
    """A finished run whose browser deadline passed: its mail is queued."""
    ctx, _ = await env.user(name)
    run = await env.run(ctx)
    assert await env.complete(run)
    await env.execute("UPDATE notifications SET browser_deadline_at = now() - interval '1 second'")
    leader = MaintenanceLeader(pool=env.pool, db_url=env.db_url, settings=env.settings)
    async with env.pool.connection() as conn:
        assert (await leader.run_5s_jobs(conn))["escalated"] == 1
        await conn.commit()
    return ctx, run


async def _dispatch(env: Env, send_fn: Any, worker: str = "w1") -> dict[str, int]:  # noqa: F811
    async with env.pool.connection() as conn:
        res = await dispatch_email_batch(conn, env.settings, worker_id=worker, send_fn=send_fn)
        await conn.commit()
    return res


async def _notif(env: Env, run: uuid.UUID) -> dict[str, Any]:  # noqa: F811
    return await env.one(
        "SELECT status, attempts, acked_at IS NOT NULL AS acked FROM notifications"
        " WHERE run_id = %s",
        run,
    )


async def test_a_slow_batch_is_not_sent_twice(env: Env) -> None:  # noqa: F811
    async with env.pool.connection() as conn:
        for i in range(3):
            await conn.execute(
                "INSERT INTO outbound_emails (id, kind, to_address, subject, body_text, status)"
                " VALUES (%s, 'operator_alert', %s, 's', 'b', 'queued')",
                (uuid.uuid4(), f"m{i}@example.com"),
            )
        await conn.commit()
    sent: list[str] = []

    async def send_b(*_: Any, to_address: str, **__: Any) -> None:
        sent.append(to_address)

    async def send_a(*_: Any, to_address: str, **__: Any) -> None:
        sent.append(to_address)
        if len(sent) == 1:
            # This send took over a minute: every lease taken before it has run out,
            # except the one of the mail being sent now.
            await env.execute(
                "UPDATE outbound_emails SET lease_expires_at = now() - interval '1 second'"
                " WHERE status = 'sending' AND to_address <> %s",
                to_address,
            )
            await _dispatch(env, send_b, worker="w2")

    await _dispatch(env, send_a, worker="w1")
    assert sorted(sent) == ["m0@example.com", "m1@example.com", "m2@example.com"]


async def test_opening_the_tab_while_the_mail_is_sent(env: Env) -> None:  # noqa: F811
    ctx, run = await _finished_run_mail(env, "ack-sending")
    nid = (await env.one("SELECT id FROM notifications WHERE run_id = %s", run))["id"]
    during: list[str] = []

    async def ack_then_fail(*_: Any, **__: Any) -> None:
        async with env.pool.connection() as conn:
            during.append((await notif_repo.ack_notification(conn, ctx, nid))["status"])
            await conn.commit()
        raise aiosmtplib.SMTPResponseException(421, "try later")

    await _dispatch(env, ack_then_fail)
    # The mail is already on its way, so the outcome of that attempt decides the status.
    assert during == ["sending"]
    assert await _notif(env, run) == {"status": "pending_retry", "attempts": 1, "acked": True}


async def test_a_mail_cut_off_by_a_crash_shows_as_waiting_for_a_retry(env: Env) -> None:  # noqa: F811
    _, run = await _finished_run_mail(env, "crash-mail")

    async def crash(*_: Any, **__: Any) -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await _dispatch(env, crash)
    await env.execute("UPDATE outbound_emails SET lease_expires_at = now() - interval '1 second'")
    async with env.pool.connection() as conn:
        assert await reclaim_stale_email_leases(conn) == 1
        await conn.commit()
    assert (await _notif(env, run))["status"] == "pending_retry"


async def test_browser_ack_does_not_wait_for_the_mail_worker(env: Env) -> None:  # noqa: F811
    ctx, run = await _finished_run_mail(env, "ack-lock")
    nid = (await env.one("SELECT id FROM notifications WHERE run_id = %s", run))["id"]
    async with await psycopg.AsyncConnection.connect(env.db_url) as mailer:
        await mailer.execute("SELECT 1 FROM outbound_emails FOR UPDATE")  # claiming it right now
        async with env.pool.connection() as conn:
            async with asyncio.timeout(2):
                await notif_repo.ack_notification(conn, ctx, nid)
            await conn.commit()
        await mailer.rollback()
    assert (await _notif(env, run))["status"] == "delivered_browser"


async def test_stopping_waits_for_the_mail_being_sent(env: Env) -> None:  # noqa: F811
    _, run = await _finished_run_mail(env, "stop-mail")
    sending, accepted = asyncio.Event(), asyncio.Event()

    async def slow(*_: Any, **__: Any) -> None:
        sending.set()
        await accepted.wait()

    mailer = EmailDispatcher(
        pool=env.pool, settings=env.settings, worker_id="w1", send_fn=slow
    )
    mailer.start()
    await asyncio.wait_for(sending.wait(), 5)
    stop = asyncio.create_task(mailer.stop())
    await asyncio.sleep(0)
    accepted.set()
    await asyncio.wait_for(stop, 5)
    assert (await _notif(env, run))["status"] == "delivered_email"


async def test_dispatcher_clears_a_backlog_without_pausing(env: Env) -> None:  # noqa: F811
    async with env.pool.connection() as conn:
        for i in range(12):
            await conn.execute(
                "INSERT INTO outbound_emails (id, kind, to_address, subject, body_text, status)"
                " VALUES (%s, 'operator_alert', %s, 's', 'b', 'queued')",
                (uuid.uuid4(), f"b{i}@example.com"),
            )
        await conn.commit()

    async def ok(*_: Any, **__: Any) -> None:
        return None

    mailer = EmailDispatcher(
        pool=env.pool, settings=env.settings, worker_id="w1", send_fn=ok, poll_interval_seconds=60
    )
    mailer.start()
    try:

        async def all_sent() -> bool:
            row = await env.one(
                "SELECT count(*)::int AS n FROM outbound_emails WHERE status = 'sent'"
            )
            return bool(row["n"] == 12)

        await _until(all_sent, "the backlog")
    finally:
        await mailer.stop()


async def test_retry_failed_gives_a_full_new_set_of_attempts(env: Env) -> None:  # noqa: F811
    _, run = await _finished_run_mail(env, "retry-failed")

    async def reject(*_: Any, **__: Any) -> None:
        raise aiosmtplib.SMTPResponseException(550, "User unknown")

    async def busy(*_: Any, **__: Any) -> None:
        raise aiosmtplib.SMTPResponseException(421, "busy")

    async def ok(*_: Any, **__: Any) -> None:
        return None

    await _dispatch(env, reject)
    await env.execute("UPDATE outbound_emails SET attempts = 5")
    assert (await _notif(env, run))["status"] == "failed"

    res = await asyncio.to_thread(
        CliRunner().invoke, cli_app, ["outbox", "retry-failed", "--db-url", env.db_url]
    )
    assert res.exit_code == 0, res.output
    assert (await _notif(env, run))["status"] == "pending_retry"
    assert (await _dispatch(env, busy))["retry_wait"] == 1
    await env.execute("UPDATE outbound_emails SET next_attempt_at = now()")
    assert (await _dispatch(env, ok))["sent"] == 1
    assert (await _notif(env, run))["status"] == "delivered_email"


def _refused(code: int) -> aiosmtplib.SMTPRecipientsRefused:
    return aiosmtplib.SMTPRecipientsRefused(
        [aiosmtplib.SMTPRecipientRefused(code, "no", "a@example.com")]
    )


@pytest.mark.parametrize(
    ("exc", "permanent"),
    [
        (_refused(550), True),
        (_refused(451), False),
        (aiosmtplib.SMTPAuthenticationError(535, "bad credentials"), False),
        (aiosmtplib.SMTPDataError(554, "rejected"), True),
        (aiosmtplib.SMTPServerDisconnected("gone"), False),
    ],
)
async def test_only_a_refused_mail_is_given_up_at_once(exc: Exception, permanent: bool) -> None:
    assert _is_permanent_smtp_error(exc) is permanent
