"""Notifications and mail: when a mail is sent, retried or given up."""

from __future__ import annotations

import asyncio
import re
import uuid
from typing import Any

import aiosmtplib
import httpx
import psycopg
import pytest
from typer.testing import CliRunner

from tests.integration.helpers import (
    Env,
    auth_headers,
    make_settings,
    reset_tables,
    seed_verified_user,
    wait_for_mail,
    wait_until,
)
from wikiwoowoo.api.app import create_app
from wikiwoowoo.cli.main import app as cli_app
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.pools import DatabasePools, create_app_pool
from wikiwoowoo.db.repos import notifications as notif_repo
from wikiwoowoo.db.repos import run_endings, run_queue
from wikiwoowoo.worker.emails import (
    EmailDispatcher,
    _is_permanent_smtp_error,
    dispatch_email_batch,
    reclaim_stale_email_leases,
)
from wikiwoowoo.worker.leader import MaintenanceLeader

pytestmark = pytest.mark.integration


async def test_mail_goes_out_only_without_a_browser_ack_and_is_retried_five_times(
    test_db_url: str,
) -> None:
    mail_to = f"notif-m4-{new_uuid7()}@example.com"  # unique: the inbox outlives test runs
    settings = make_settings(test_db_url, BROWSER_ACK_SECONDS=30)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        pool = app.state.wk.pools.app_pool
        await reset_tables(pool)
        leader = MaintenanceLeader(pool=pool, db_url=test_db_url, settings=settings)

        async with pool.connection() as conn:
            uid, ctx = await seed_verified_user(conn, email=mail_to)
            await conn.commit()

        hdr = auth_headers(app, ctx)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Cancel queued run -> 200 + skipped notification (D-70)
            r_q = await client.post(
                "/v1/runs",
                headers=hdr,
                json={"request_id": "cancel-q", "question": "Cancel while queued?"},
            )
            q_run_id = uuid.UUID(r_q.json()["run_id"])
            r_cq = await client.post(f"/v1/runs/{q_run_id}/cancel", headers=hdr)
            assert r_cq.status_code == 200
            assert r_cq.json()["end_reason"] == "user_cancelled"
            async with pool.connection() as conn:
                n_cur = await conn.execute(
                    "SELECT status FROM notifications WHERE run_id = %s", (q_run_id,)
                )
                n_row = await n_cur.fetchone()
                assert n_row is not None and n_row["status"] == "skipped"

            # 2. Browser ACK inside 30s -> delivered_browser
            r_ack_run = await client.post(
                "/v1/runs",
                headers=hdr,
                json={"request_id": "ack-1", "question": "Browser ACK test?"},
            )
            ack_run_id = uuid.UUID(r_ack_run.json()["run_id"])
            async with pool.connection() as conn:
                await run_queue.admit_next_run(conn, worker_id="w-n")
                await run_endings.complete_run(
                    conn,
                    run_id=ack_run_id,
                    end_reason="answered",
                    answer_payload={
                        "sections": [],
                        "citations": [],
                        "gaps": [],
                        "summary": "Done.",
                    },
                    worker_id="w-n",
                )
                n_cur = await conn.execute(
                    "SELECT id FROM notifications WHERE run_id = %s", (ack_run_id,)
                )
                ack_nid = (await n_cur.fetchone())["id"]
                await conn.commit()

            r_ack = await client.post(f"/v1/notifications/{ack_nid}/ack", headers=hdr)
            assert r_ack.status_code == 200
            assert r_ack.json()["status"] == "delivered_browser"

            # 3. No ACK past 30s -> Mailpit delivery + Message-ID
            r_mail = await client.post(
                "/v1/runs",
                headers=hdr,
                json={"request_id": "mail-1", "question": "Mailpit fallback test?"},
            )
            mail_run_id = uuid.UUID(r_mail.json()["run_id"])
            async with pool.connection() as conn:
                await run_queue.admit_next_run(conn, worker_id="w-n")
                await run_endings.complete_run(
                    conn,
                    run_id=mail_run_id,
                    end_reason="answered",
                    answer_payload={
                        "sections": [],
                        "citations": [],
                        "gaps": [],
                        "summary": "Saved answer summary.",
                    },
                    worker_id="w-n",
                )
                await conn.execute(
                    """
                    UPDATE notifications
                    SET browser_deadline_at = now() - interval '5 seconds'
                    WHERE run_id = %s
                    """,
                    (mail_run_id,),
                )
                await conn.commit()

            async with pool.connection() as conn:
                esc = await leader.run_5s_jobs(conn)
                await conn.commit()
                assert esc["escalated"] == 1

            async with pool.connection() as conn:
                res = await dispatch_email_batch(conn, settings, worker_id="w-mail")
                assert res["sent"] == 1

            msg = await wait_for_mail(mail_to)
            assert "Mailpit fallback test" in msg["Subject"]
            msg_id = str(msg.get("MessageID", ""))
            assert re.search(r"email-[0-9a-f-]+@research\.example\.com", msg_id)

            async with pool.connection() as conn:
                n_cur = await conn.execute(
                    "SELECT status, attempts FROM notifications WHERE run_id = %s",
                    (mail_run_id,),
                )
                n_row = await n_cur.fetchone()
                assert n_row is not None
                assert n_row["status"] == "delivered_email"
                assert n_row["attempts"] == 1

            # 4. 5-try transient backoff -> failed while answer stays intact
            r_fail = await client.post(
                "/v1/runs",
                headers=hdr,
                json={"request_id": "mail-5try", "question": "Five tries test?"},
            )
            fail_run_id = uuid.UUID(r_fail.json()["run_id"])
            async with pool.connection() as conn:
                await run_queue.admit_next_run(conn, worker_id="w-n")
                await run_endings.complete_run(
                    conn,
                    run_id=fail_run_id,
                    end_reason="answered",
                    answer_payload={
                        "sections": [],
                        "citations": [],
                        "gaps": [],
                        "summary": "Answer survives email failure.",
                    },
                    worker_id="w-n",
                )
                await conn.execute(
                    """
                    UPDATE notifications
                    SET browser_deadline_at = now() - interval '5 seconds'
                    WHERE run_id = %s
                    """,
                    (fail_run_id,),
                )
                await conn.commit()
                await leader.run_5s_jobs(conn)
                await conn.commit()

            async def failing_smtp(*_a: Any, **_kw: Any) -> None:
                raise aiosmtplib.SMTPResponseException(421, "Temporary outage")

            for attempt in range(1, 6):
                async with pool.connection() as conn:
                    await conn.execute(
                        """
                        UPDATE outbound_emails SET next_attempt_at = now() - interval '1 second'
                        WHERE status IN ('queued', 'retry_wait')
                        """
                    )
                    await conn.commit()
                    st = await dispatch_email_batch(
                        conn, settings, worker_id="w-mail", send_fn=failing_smtp
                    )
                if attempt < 5:
                    assert st["retry_wait"] == 1
                else:
                    assert st["failed"] == 1

            async with pool.connection() as conn:
                n_cur = await conn.execute(
                    "SELECT status, attempts FROM notifications WHERE run_id = %s",
                    (fail_run_id,),
                )
                n_row = await n_cur.fetchone()
                assert n_row is not None
                assert n_row["status"] == "failed"
                assert n_row["attempts"] == 5
                # Answer row intact (FR-6)
                a_cur = await conn.execute(
                    "SELECT summary FROM answers WHERE run_id = %s", (fail_run_id,)
                )
                assert (await a_cur.fetchone())["summary"] == "Answer survives email failure."

            # 5. Permanent 550 fails immediately + verify_email scrubbed after send
            async with pool.connection() as conn:
                perm_id = new_uuid7()
                verify_id = new_uuid7()
                await conn.execute(
                    """
                    INSERT INTO outbound_emails (
                        id, user_id, kind, to_address, subject, body_text, status
                    )
                    VALUES
                        (%s, %s, 'operator_alert', 'bad@example.com', 's', 'b', 'queued'),
                        (
                            %s, %s, 'verify_email', %s,
                            'Verify', 'SECRET_TOKEN', 'queued'
                        )
                    """,
                    (perm_id, uid, verify_id, uid, mail_to),
                )
                await conn.commit()

            async def smtp_550(*_a: Any, to_address: str, **_kw: Any) -> None:
                if to_address == "bad@example.com":
                    raise aiosmtplib.SMTPResponseException(550, "User unknown")

            async with pool.connection() as conn:
                st = await dispatch_email_batch(
                    conn, settings, worker_id="w-mail", send_fn=smtp_550
                )
                assert st["failed"] == 1
                assert st["sent"] == 1
                v_cur = await conn.execute(
                    "SELECT body_text FROM outbound_emails WHERE id = %s", (verify_id,)
                )
                assert (await v_cur.fetchone())["body_text"] == "[scrubbed]"


@pytest.mark.parametrize(("verification_on", "mails"), [(True, 0), (False, 1)])
async def test_run_finished_mail_needs_a_verified_address(
    env: Env, verification_on: bool, mails: int
) -> None:
    ctx, _ = await env.user("unverified")
    await env.execute("UPDATE users SET email_verified_at = NULL WHERE id = %s", ctx.user_id)
    run = await env.run(ctx)
    assert await env.complete(run)
    await env.execute("UPDATE notifications SET browser_deadline_at = now() - interval '5 seconds'")
    settings = env.settings.model_copy(update={"EMAIL_VERIFICATION_ENABLED": verification_on})
    leader = MaintenanceLeader(pool=env.pool, db_url=env.db_url, settings=settings)
    async with env.pool.connection() as conn:
        await leader.run_5s_jobs(conn)
        await conn.commit()
    row = await env.one("SELECT count(*)::int AS n FROM outbound_emails")
    assert row["n"] == mails


async def test_smtp_down_retries_then_recovers(test_db_url: str) -> None:
    settings = make_settings(test_db_url)
    pool = create_app_pool(test_db_url, max_size=2, name="m8-smtp")
    pools = DatabasePools(app_pool=pool)
    await pools.open()
    try:
        await reset_tables(pool)
        async with pool.connection() as conn:
            uid, _ = await seed_verified_user(conn, email="smtp-m8@example.com")
            eid = new_uuid7()
            await conn.execute(
                "INSERT INTO outbound_emails (id, user_id, kind, to_address, subject, body_text,"
                " status) VALUES (%s, %s, 'operator_alert', 'x@example.com', 's', 'b', 'queued')",
                (eid, uid),
            )
            await conn.commit()

            async def down(*_a: Any, **_k: Any) -> None:
                raise ConnectionRefusedError("smtp down")

            st = await dispatch_email_batch(conn, settings, worker_id="w", send_fn=down)
            assert st["retry_wait"] == 1 and st["failed"] == 0
            row = await (
                await conn.execute(
                    "SELECT status, attempts, next_attempt_at > now() AS later "
                    "FROM outbound_emails WHERE id = %s",
                    (eid,),
                )
            ).fetchone()
            assert row is not None
            assert row["status"] == "retry_wait" and row["later"] and row["attempts"] == 1

            await conn.execute(
                "UPDATE outbound_emails SET next_attempt_at = now() - interval '1 second' "
                "WHERE id = %s",
                (eid,),
            )
            await conn.commit()

            async def ok(*_a: Any, **_k: Any) -> None:
                return None

            st = await dispatch_email_batch(conn, settings, worker_id="w", send_fn=ok)
            assert st["sent"] == 1
    finally:
        await pools.close()


async def _finished_run_mail(env: Env, name: str) -> tuple[UserContext, uuid.UUID]:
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


async def _dispatch(env: Env, send_fn: Any, worker: str = "w1") -> dict[str, int]:
    async with env.pool.connection() as conn:
        res = await dispatch_email_batch(conn, env.settings, worker_id=worker, send_fn=send_fn)
        await conn.commit()
    return res


async def _notif(env: Env, run: uuid.UUID) -> dict[str, Any]:
    return await env.one(
        "SELECT status, attempts, acked_at IS NOT NULL AS acked FROM notifications"
        " WHERE run_id = %s",
        run,
    )


async def test_a_slow_batch_is_not_sent_twice(env: Env) -> None:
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


async def test_opening_the_tab_while_the_mail_is_sent(env: Env) -> None:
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


async def test_a_mail_cut_off_by_a_crash_shows_as_waiting_for_a_retry(env: Env) -> None:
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


async def test_browser_ack_does_not_wait_for_the_mail_worker(env: Env) -> None:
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


async def test_stopping_waits_for_the_mail_being_sent(env: Env) -> None:
    _, run = await _finished_run_mail(env, "stop-mail")
    sending, accepted = asyncio.Event(), asyncio.Event()

    async def slow(*_: Any, **__: Any) -> None:
        sending.set()
        await accepted.wait()

    mailer = EmailDispatcher(pool=env.pool, settings=env.settings, worker_id="w1", send_fn=slow)
    mailer.start()
    await asyncio.wait_for(sending.wait(), 5)
    stop = asyncio.create_task(mailer.stop())
    await asyncio.sleep(0)
    accepted.set()
    await asyncio.wait_for(stop, 5)
    assert (await _notif(env, run))["status"] == "delivered_email"


async def test_dispatcher_clears_a_backlog_without_pausing(env: Env) -> None:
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

        await wait_until(all_sent, "the backlog")
    finally:
        await mailer.stop()


async def test_retry_failed_gives_a_full_new_set_of_attempts(env: Env) -> None:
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
