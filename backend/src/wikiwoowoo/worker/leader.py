"""Elected maintenance leader using session advisory lock (ADR-009, D-70)."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, date, datetime
from typing import Any

import psycopg
import structlog
from psycopg import AsyncConnection

from wikiwoowoo.core.config import Settings
from wikiwoowoo.core.metrics import (
    wk_daily_spend_usd,
    wk_maintenance_job_last_success_timestamp,
    wk_runs_active,
    wk_runs_awaiting_clarification,
    wk_runs_queued,
    wk_spend_capped,
)
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import ledger as ledger_repo
from wikiwoowoo.db.repos import notifications as notif_repo
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.db.repos import users as users_repo
from wikiwoowoo.indexing.purge import purge_expired_articles
from wikiwoowoo.worker.alerts import AlertNotifier, evaluate_alerts, ping_heartbeat
from wikiwoowoo.worker.emails import (
    SendEmailFn,
    send_direct_operator_alert,
    update_outbox_backlog_metrics,
)

logger = structlog.get_logger(__name__)

# Session-level advisory lock key (noted in docs/spec/PROGRESS.md; §20.10).
LEADER_LOCK_KEY = 7002
_PRUNE_BATCH = 200


class MaintenanceLeader:
    """Runs singleton periodic maintenance jobs while holding ``LEADER_LOCK_KEY``."""

    def __init__(
        self,
        *,
        pool: Any,
        db_url: str,
        settings: Settings,
        send_alert_fn: SendEmailFn | None = None,
    ) -> None:
        self._pool = pool
        self._db_url = db_url
        self._settings = settings
        self._send_alert_fn = send_alert_fn

        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._is_leader = False
        self._last_positions: dict[uuid.UUID, tuple[int | None, str | None]] = {}
        self._last_rollover_day: date | None = None
        self._last_daily_purge_day: date | None = None
        self._last_outbox_alert_ts: float = 0.0
        self._notifier = AlertNotifier(settings, send_alert_fn)

    @property
    def is_leader(self) -> bool:
        return self._is_leader

    def start(self) -> None:
        if self._task is None:
            self._stop_event.clear()
            self._task = asyncio.create_task(self._leader_loop(), name="wk-maintenance-leader")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._is_leader = False

    async def run_5s_jobs(self, conn: AsyncConnection[Any]) -> dict[str, int]:
        """Escalate due browser notifications and push changed ``queue.position`` signals."""
        escalated = await notif_repo.escalate_due_browser_notifications(
            conn,
            public_base_url=self._settings.PUBLIC_BASE_URL,
            require_verified_email=self._settings.EMAIL_VERIFICATION_ENABLED,
            include_answer_summary=self._settings.EMAIL_INCLUDE_ANSWER_SUMMARY,
        )
        flags = await users_repo.get_service_flags(conn)
        positions = await runs_repo.list_queue_positions(
            conn,
            per_user_max_active_runs=self._settings.PER_USER_MAX_ACTIVE_RUNS,
            spend_capped=flags.spend_capped,
        )
        pushed = 0
        current_ids: set[uuid.UUID] = set()
        for item in positions:
            rid: uuid.UUID = item["run_id"]
            current_ids.add(rid)
            sig = (item["queue_position"], item["queue_wait_reason"])
            if self._last_positions.get(rid) != sig:
                self._last_positions[rid] = sig
                await events_repo.notify_user_signal(
                    conn,
                    item["user_id"],
                    "queue.position",
                    {
                        "run_id": str(rid),
                        "queue_position": item["queue_position"],
                        "queue_wait_reason": item["queue_wait_reason"],
                    },
                )
                pushed += 1
        for stale_id in list(self._last_positions):
            if stale_id not in current_ids:
                del self._last_positions[stale_id]

        wk_maintenance_job_last_success_timestamp.labels(job="notif_escalate").set(time.time())
        return {"escalated": escalated, "queue_signals": pushed}

    async def run_10s_jobs(self, conn: AsyncConnection[Any]) -> dict[str, Any]:
        """Sweep expired run leases, REL-5 active-time timeouts, and orphaned LLM reserves."""
        lease_res = await runs_repo.sweep_expired_leases(
            conn,
            max_attempts=runs_repo.MAX_RUN_ATTEMPTS,
            browser_ack_seconds=self._settings.BROWSER_ACK_SECONDS,
        )
        await runs_repo.cancel_waiting_runs_of_disabled_users(conn)
        await conn.commit()  # freed slots must not depend on the sweeps below
        timed_out = await runs_repo.sweep_rel5_timeouts(
            conn,
            fast_max_seconds=self._settings.RUN_MAX_ACTIVE_SECONDS_FAST,
            detailed_max_seconds=self._settings.RUN_MAX_ACTIVE_SECONDS_DETAILED,
            browser_ack_seconds=self._settings.BROWSER_ACK_SECONDS,
        )
        await conn.commit()
        orphaned = await ledger_repo.sweep_orphaned_reservations(
            conn,
            older_than_seconds=120,
            global_daily_cap_usd=self._settings.GLOBAL_DAILY_SPEND_CAP_USD,
        )
        wk_maintenance_job_last_success_timestamp.labels(job="lease_sweep").set(time.time())
        return {"leases": lease_res, "timed_out": timed_out, "orphaned_llm": orphaned}

    async def run_15s_gauges(self, conn: AsyncConnection[Any]) -> None:
        """Refresh Postgres-backed Prometheus gauges."""
        active_cur = await conn.execute(
            "SELECT mode, count(*)::int AS cnt FROM runs WHERE status = 'running' GROUP BY mode"
        )
        active_map = {str(r["mode"]): int(r["cnt"]) for r in await active_cur.fetchall()}
        for m in ("fast", "detailed"):
            wk_runs_active.labels(mode=m).set(active_map.get(m, 0))

        q_cur = await conn.execute(
            """
            SELECT COALESCE(queued_reason, 'new') AS qr, count(*)::int AS cnt
            FROM runs WHERE status = 'queued' GROUP BY qr
            """
        )
        q_map = {str(r["qr"]): int(r["cnt"]) for r in await q_cur.fetchall()}
        for qr in ("new", "resume_clarification", "resume_crash", "resume_drain"):
            wk_runs_queued.labels(queued_reason=qr).set(q_map.get(qr, 0))

        aw_cur = await conn.execute(
            "SELECT count(*)::int AS cnt FROM runs WHERE status = 'awaiting_clarification'"
        )
        aw_row = await aw_cur.fetchone()
        wk_runs_awaiting_clarification.set(int(aw_row["cnt"]) if aw_row else 0)

        await update_outbox_backlog_metrics(conn)

        flags = await users_repo.get_service_flags(conn)
        wk_spend_capped.set(1 if flags.spend_capped else 0)

        today = datetime.now(UTC).date()
        sp_cur = await conn.execute(
            "SELECT spent_usd, reserved_usd FROM daily_spend WHERE day = %s",
            (today,),
        )
        sp_row = await sp_cur.fetchone()
        wk_daily_spend_usd.labels(kind="spent").set(float(sp_row["spent_usd"]) if sp_row else 0.0)
        wk_daily_spend_usd.labels(kind="reserved").set(
            float(sp_row["reserved_usd"]) if sp_row else 0.0
        )
        wk_maintenance_job_last_success_timestamp.labels(job="db_gauges").set(time.time())

    async def run_60s_jobs(self, conn: AsyncConnection[Any]) -> dict[str, int]:
        """Send 30m clarification reminders, expire 3h clarifications, and check outbox stall."""
        reminded = await runs_repo.sweep_clarification_reminders(
            conn,
            reminder_before=self._settings.CLARIFICATION_REMINDER_BEFORE,
        )
        expired = await runs_repo.sweep_expired_clarifications(
            conn,
            browser_ack_seconds=self._settings.BROWSER_ACK_SECONDS,
        )
        # Mail and webhooks below are slow: hold no locks or open transaction during them.
        await conn.commit()
        stalled = await self._check_outbox_stalled(conn)
        try:
            alerts = await evaluate_alerts(conn, self._settings)
            await conn.commit()
            await self._notifier.notify(alerts)
        except Exception as exc:  # alerting must never break maintenance
            logger.warning("alert_evaluator_failed", error=type(exc).__name__)
        await ping_heartbeat(self._settings.HEARTBEAT_URL)
        wk_maintenance_job_last_success_timestamp.labels(job="clarify_sweep").set(time.time())
        return {"reminded": reminded, "expired": expired, "outbox_stalled": int(stalled)}

    async def _check_outbox_stalled(self, conn: AsyncConnection[Any]) -> bool:
        cur = await conn.execute(
            """
            SELECT count(*)::int AS cnt
            FROM outbound_emails
            WHERE status IN ('queued', 'retry_wait')
              AND created_at < now() - interval '15 minutes'
            """
        )
        row = await cur.fetchone()
        await conn.commit()
        stalled_count = int(row["cnt"]) if row else 0
        if stalled_count <= 0:
            return False

        now = time.monotonic()
        if now - self._last_outbox_alert_ts >= 1800.0:
            self._last_outbox_alert_ts = now
            await send_direct_operator_alert(
                self._settings,
                alert_name="EmailOutboxStalled",
                summary=f"{stalled_count} outbound email(s) stuck older than 15 minutes.",
                details={"stalled_count": stalled_count},
                send_fn=self._send_alert_fn,
            )
        return True

    async def run_midnight_rollover(self, conn: AsyncConnection[Any]) -> bool:
        """Clear ``service_flags.spend_capped`` at 00:00 UTC and wake admission.

        Also runs when a new leader starts, so it must not lift a cap reached today.
        """
        today = datetime.now(UTC).date()
        if self._last_rollover_day == today:
            return False
        spend = await ledger_repo.check_daily_spend_cap(
            conn, global_daily_cap_usd=self._settings.GLOBAL_DAILY_SPEND_CAP_USD, day=today
        )
        if not spend.is_capped:
            await conn.execute(
                """
                INSERT INTO service_flags (key, value, updated_at)
                VALUES ('spend_capped', 'false'::jsonb, now())
                ON CONFLICT (key) DO UPDATE SET value = 'false'::jsonb, updated_at = now()
                """
            )
            wk_spend_capped.set(0)
            await conn.execute("SELECT pg_notify('wk_queue', 'midnight_rollover')")
        self._last_rollover_day = today
        wk_maintenance_job_last_success_timestamp.labels(job="midnight_rollover").set(time.time())
        return True

    async def run_daily_maintenance(self, conn: AsyncConnection[Any]) -> dict[str, int]:
        """Purge expired articles, old checkpoints and ledger results, and old auth rows."""
        purged_count = await purge_expired_articles(self._pool, batch_size=100)
        pruned = 0
        while True:
            # Only runs that still hold data, or the same pruned runs would fill every batch.
            old_cur = await conn.execute(
                """
                SELECT r.id FROM runs r
                WHERE r.status IN ('completed', 'completed_with_gaps', 'failed', 'cancelled')
                  AND r.finished_at < now() - make_interval(days => %s)
                  AND (
                      EXISTS (SELECT 1 FROM checkpoints c WHERE c.thread_id = r.id::text)
                      OR EXISTS (
                          SELECT 1 FROM budget_ledger b
                          WHERE b.run_id = r.id AND b.result IS NOT NULL
                      )
                  )
                LIMIT %s
                """,
                (self._settings.CHECKPOINT_RETENTION_DAYS, _PRUNE_BATCH),
            )
            old_rows = await old_cur.fetchall()
            for row in old_rows:
                await runs_repo.delete_checkpoint_thread(conn, row["id"])
                await conn.execute(
                    "UPDATE budget_ledger SET result = NULL"
                    " WHERE run_id = %s AND result IS NOT NULL",
                    (row["id"],),
                )
            await conn.commit()
            pruned += len(old_rows)
            if len(old_rows) < _PRUNE_BATCH:
                break
        for sql in (  # database-ops.md 4: auth and rate cleanup
            "DELETE FROM email_verifications WHERE created_at < now() - interval '7 days'",
            "DELETE FROM password_resets WHERE created_at < now() - interval '7 days'",
            "DELETE FROM auth_sessions WHERE expires_at < now() - interval '30 days'",
            "DELETE FROM rate_counters WHERE window_start < now() - interval '2 days'",
        ):
            await conn.execute(sql)
        wk_maintenance_job_last_success_timestamp.labels(job="daily_purge").set(time.time())
        return {"purged_articles": purged_count, "pruned_runs": pruned}

    async def _leader_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                async with await psycopg.AsyncConnection.connect(
                    self._db_url, autocommit=True
                ) as lock_conn:
                    cur = await lock_conn.execute(
                        "SELECT pg_try_advisory_lock(%s) AS acquired",
                        (LEADER_LOCK_KEY,),
                    )
                    row = await cur.fetchone()
                    acquired = bool(row[0]) if row else False
                    if not acquired:
                        self._is_leader = False
                        with suppress(TimeoutError):
                            await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
                        continue

                    self._is_leader = True
                    backoff = 1.0
                    logger.info("maintenance_leader_elected", lock_key=LEADER_LOCK_KEY)
                    await self._run_elected_schedule(lock_conn)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._is_leader = False
                logger.warning("maintenance_leader_error", error=type(exc).__name__)
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                backoff = min(10.0, backoff * 2)
            finally:
                self._is_leader = False

    async def _run_job(self, job: Callable[[AsyncConnection[Any]], Awaitable[Any]]) -> bool:
        """Run one job in its own transaction; a failing job must not stop the others."""
        try:
            async with self._pool.connection() as conn:
                await job(conn)
                await conn.commit()
        except Exception as exc:
            logger.exception(
                "maintenance_job_failed",
                job=getattr(job, "__name__", "job"),
                error=type(exc).__name__,
            )
            return False
        return True

    async def _run_elected_schedule(self, lock_conn: psycopg.AsyncConnection[Any]) -> None:
        t5 = t10 = t15 = t60 = 0.0
        while not self._stop_event.is_set():
            # The lock lives as long as this connection. If it is gone, so is our election.
            await lock_conn.execute("SELECT 1")
            now = time.monotonic()
            now_utc = datetime.now(UTC)

            if now - t5 >= 5.0:
                t5 = now
                await self._run_job(self.run_5s_jobs)

            if now - t10 >= 10.0:
                t10 = now
                await self._run_job(self.run_10s_jobs)

            if now - t15 >= 15.0:
                t15 = now
                await self._run_job(self.run_15s_gauges)

            if self._last_rollover_day != now_utc.date():
                await self._run_job(self.run_midnight_rollover)

            if now - t60 >= 60.0:
                t60 = now
                await self._run_job(self.run_60s_jobs)
                if (
                    now_utc.hour >= 3
                    and self._last_daily_purge_day != now_utc.date()
                    and await self._run_job(self.run_daily_maintenance)
                ):
                    self._last_daily_purge_day = now_utc.date()

            with suppress(TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=1.0)
