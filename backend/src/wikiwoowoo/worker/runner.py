"""Worker run admission, lease heartbeat, cancellation, and 30s SIGTERM drain (M4)."""

from __future__ import annotations

import asyncio
import os
import socket
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import structlog

from wikiwoowoo.core.config import Settings
from wikiwoowoo.db.repos import runs as runs_repo

logger = structlog.get_logger(__name__)


@dataclass(slots=True)
class RunExecutionContext:
    """Context handed to the pluggable ``RunExecutor`` (wired to LangGraph in M5)."""

    run_id: uuid.UUID
    worker_id: str
    run_row: dict[str, Any]
    pool: Any
    settings: Settings
    cancel_event: asyncio.Event


RunExecutor = Callable[[RunExecutionContext], Awaitable[None]]


async def unimplemented_executor(ctx: RunExecutionContext) -> None:
    """Placeholder executor used before M5 wires the LangGraph agent graphs."""
    async with ctx.pool.connection() as conn:
        await runs_repo.fail_run(
            conn,
            run_id=ctx.run_id,
            end_reason="internal_error",
            error_payload={
                "code": "agent_not_configured",
                "message": "Research agent runner is not wired in this build.",
            },
            worker_id=ctx.worker_id,
            browser_ack_seconds=ctx.settings.BROWSER_ACK_SECONDS,
        )
        await conn.commit()


def default_worker_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"


class RunWorker:
    """Admits queued runs under advisory lock 7001 and executes them with lease heartbeats."""

    def __init__(
        self,
        *,
        pool: Any,
        db_url: str,
        settings: Settings,
        executor: RunExecutor | None = None,
        worker_id: str | None = None,
        poll_interval_seconds: float = 2.0,
        heartbeat_interval_seconds: float | None = None,
        heartbeat_file: Path | None = Path("/tmp/heartbeat"),  # noqa: S108
        drain_timeout_seconds: float = 30.0,
    ) -> None:
        self._pool = pool
        self._db_url = db_url
        self._settings = settings
        self._executor: RunExecutor = executor or unimplemented_executor
        self.worker_id = worker_id or default_worker_id()
        self._poll_interval = poll_interval_seconds
        self._heartbeat_interval = (
            heartbeat_interval_seconds
            if heartbeat_interval_seconds is not None
            else float(settings.RUN_HEARTBEAT_SECONDS)
        )
        self._heartbeat_file = heartbeat_file
        self._drain_timeout = drain_timeout_seconds

        self._active_tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._cancel_events: dict[uuid.UUID, asyncio.Event] = {}
        self._wake_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._draining = False

        self._admit_task: asyncio.Task[None] | None = None
        self._listen_task: asyncio.Task[None] | None = None
        self._hb_task: asyncio.Task[None] | None = None

    @property
    def active_run_count(self) -> int:
        return len(self._active_tasks)

    def start(self) -> None:
        self._draining = False
        self._stop_event.clear()
        self._admit_task = asyncio.create_task(self._admission_loop(), name="wk-worker-admit")
        if self._db_url:
            self._listen_task = asyncio.create_task(self._listen_loop(), name="wk-worker-listen")
        self._hb_task = asyncio.create_task(self._worker_heartbeat_loop(), name="wk-worker-hb")

    async def admit_once(self) -> uuid.UUID | None:
        """Attempt to admit and launch a single eligible queued run."""
        if self._draining or len(self._active_tasks) >= self._settings.WORKER_MAX_RUNS:
            return None

        async with self._pool.connection() as conn:
            run_row = await runs_repo.admit_next_run(
                conn,
                worker_id=self.worker_id,
                global_max_active_runs=self._settings.GLOBAL_MAX_ACTIVE_RUNS,
                per_user_max_active_runs=self._settings.PER_USER_MAX_ACTIVE_RUNS,
                lease_seconds=self._settings.RUN_LEASE_SECONDS,
            )
            await conn.commit()

        if run_row is None:
            return None

        run_id: uuid.UUID = run_row["id"]
        # We lost this run (lease expired) and won it back: end our old attempt first.
        stale = self._active_tasks.get(run_id)
        if stale is not None:
            stale.cancel()
            await asyncio.wait({stale})
        cancel_ev = asyncio.Event()
        self._cancel_events[run_id] = cancel_ev
        task = asyncio.create_task(
            self._execute_run(run_id, run_row, cancel_ev),
            name=f"wk-run-{run_id}",
        )
        self._active_tasks[run_id] = task
        return run_id

    async def request_local_cancel(self, run_id: uuid.UUID) -> None:
        ev = self._cancel_events.get(run_id)
        if ev is not None:
            ev.set()
        task = self._active_tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()

    async def drain(self, timeout_seconds: float | None = None) -> int:
        """Gracefully stop admitting, wait up to ``timeout_seconds``, and requeue survivors."""
        timeout = self._drain_timeout if timeout_seconds is None else timeout_seconds
        self._draining = True
        self._stop_event.set()
        self._wake_event.set()

        if self._admit_task is not None:
            # Let a running admission finish: cancelled after its commit, the run would sit
            # without a worker until its lease expires.
            await asyncio.wait({self._admit_task}, timeout=5.0)
            self._admit_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._admit_task
            self._admit_task = None

        if self._listen_task is not None:
            self._listen_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._listen_task
            self._listen_task = None

        if self._hb_task is not None:
            self._hb_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._hb_task
            self._hb_task = None

        running = list(self._active_tasks.items())
        if not running:
            return 0

        tasks = [t for _, t in running]
        done, pending = await asyncio.wait(tasks, timeout=timeout)
        _ = done
        if not pending:
            return 0

        requeued = 0
        pending_ids = [rid for rid, t in running if t in pending]
        for rid in pending_ids:
            t = self._active_tasks.get(rid)
            if t is not None and not t.done():
                t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        async with self._pool.connection() as conn:
            for rid in pending_ids:
                moved = await runs_repo.requeue_run_on_drain(
                    conn, run_id=rid, worker_id=self.worker_id
                )
                if moved:
                    requeued += 1
            await conn.commit()
        return requeued

    async def stop(self) -> int:
        return await self.drain(self._drain_timeout)

    async def _execute_run(
        self,
        run_id: uuid.UUID,
        run_row: dict[str, Any],
        cancel_event: asyncio.Event,
    ) -> None:
        hb_task = asyncio.create_task(
            self._run_lease_heartbeat(run_id, cancel_event),
            name=f"wk-lease-{run_id}",
        )
        ctx = RunExecutionContext(
            run_id=run_id,
            worker_id=self.worker_id,
            run_row=run_row,
            pool=self._pool,
            settings=self._settings,
            cancel_event=cancel_event,
        )
        limit_s = (
            self._settings.RUN_MAX_ACTIVE_SECONDS_FAST
            if run_row["mode"] == "fast"
            else self._settings.RUN_MAX_ACTIVE_SECONDS_DETAILED
        )
        # REL-5: stop here, not only in the leader sweep, so the slot is free when we say so.
        timer = asyncio.timeout(max(0.0, limit_s - int(run_row["active_ms"]) / 1000))
        try:
            async with timer:
                await self._executor(ctx)
        except asyncio.CancelledError:
            if cancel_event.is_set():
                async with self._pool.connection() as conn:
                    await runs_repo.finalize_run_cancelled(
                        conn,
                        run_id=run_id,
                        end_reason="user_cancelled",
                        worker_id=self.worker_id,
                        browser_ack_seconds=self._settings.BROWSER_ACK_SECONDS,
                    )
                    await conn.commit()
            raise
        except Exception as exc:
            timed_out = timer.expired()
            if not timed_out:
                logger.exception(
                    "run_execution_failed", run_id=str(run_id), error=type(exc).__name__
                )
            async with self._pool.connection() as conn:
                await runs_repo.fail_run(
                    conn,
                    run_id=run_id,
                    end_reason="timeout" if timed_out else "internal_error",
                    error_payload=runs_repo.timeout_error(limit_s)
                    if timed_out
                    else {
                        "code": "internal_error",
                        "message": "An unexpected error occurred while running research.",
                    },
                    worker_id=self.worker_id,
                    browser_ack_seconds=self._settings.BROWSER_ACK_SECONDS,
                )
                await conn.commit()
        finally:
            hb_task.cancel()
            with suppress(asyncio.CancelledError):
                await hb_task
            self._active_tasks.pop(run_id, None)
            self._cancel_events.pop(run_id, None)
            if not self._draining:
                self._wake_event.set()

    async def _run_lease_heartbeat(
        self,
        run_id: uuid.UUID,
        cancel_event: asyncio.Event,
    ) -> None:
        clock = asyncio.get_running_loop().time
        lease_until = clock() + self._settings.RUN_LEASE_SECONDS
        while True:
            await asyncio.sleep(self._heartbeat_interval)
            asked_at = clock()
            try:
                async with asyncio.timeout_at(lease_until), self._pool.connection() as conn:
                    still_owned, cancel_requested = await runs_repo.renew_run_lease(
                        conn,
                        run_id=run_id,
                        worker_id=self.worker_id,
                        lease_seconds=self._settings.RUN_LEASE_SECONDS,
                    )
                    await conn.commit()
                lease_until = asked_at + self._settings.RUN_LEASE_SECONDS
                if cancel_requested:
                    cancel_event.set()
                    task = self._active_tasks.get(run_id)
                    if task is not None and not task.done():
                        task.cancel()
                    return
                if not still_owned:
                    task = self._active_tasks.get(run_id)
                    if task is not None and not task.done():
                        task.cancel()
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("run_lease_heartbeat_error", run_id=str(run_id), error=str(exc))
                if clock() >= lease_until:
                    # The lease is over: another worker may start this run any moment now.
                    task = self._active_tasks.get(run_id)
                    if task is not None and not task.done():
                        task.cancel()
                    return

    async def _admission_loop(self) -> None:
        while not self._stop_event.is_set() and not self._draining:
            # Cleared before looking, so a wake-up during the look is not lost.
            self._wake_event.clear()
            try:
                while (
                    not self._draining
                    and len(self._active_tasks) < self._settings.WORKER_MAX_RUNS
                ):
                    admitted = await self.admit_once()
                    if admitted is None:
                        break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("worker_admission_error", error=str(exc))

            with suppress(TimeoutError):
                await asyncio.wait_for(self._wake_event.wait(), timeout=self._poll_interval)

    async def _listen_loop(self) -> None:
        backoff = 0.5
        while not self._stop_event.is_set():
            try:
                async with await psycopg.AsyncConnection.connect(
                    self._db_url, autocommit=True
                ) as conn:
                    await conn.execute("LISTEN wk_queue")
                    await conn.execute("LISTEN wk_cancel")
                    backoff = 0.5
                    async for notify in conn.notifies():
                        if self._stop_event.is_set():
                            break
                        if notify.channel == "wk_queue":
                            self._wake_event.set()
                        elif notify.channel == "wk_cancel":
                            with suppress(ValueError):
                                await self.request_local_cancel(uuid.UUID(notify.payload))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("worker_listen_error", error=type(exc).__name__)
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                backoff = min(5.0, backoff * 2)

    async def _touch_heartbeat(self) -> None:
        if self._heartbeat_file is not None:
            with suppress(OSError):
                self._heartbeat_file.parent.mkdir(parents=True, exist_ok=True)
                self._heartbeat_file.touch()
        with suppress(Exception):
            async with self._pool.connection() as conn:
                await conn.execute(
                    """
                    INSERT INTO worker_heartbeats (
                        worker_id, host, version, started_at, last_seen_at, active_runs
                    )
                    VALUES (%s, %s, '0.1.0', now(), now(), %s)
                    ON CONFLICT (worker_id) DO UPDATE
                        SET last_seen_at = now(),
                            active_runs = EXCLUDED.active_runs
                    """,
                    (self.worker_id, socket.gethostname(), self.active_run_count),
                )
                await conn.commit()

    async def _worker_heartbeat_loop(self) -> None:
        await self._touch_heartbeat()
        while not self._stop_event.is_set():
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self._heartbeat_interval
                )
            if self._stop_event.is_set():
                break
            await self._touch_heartbeat()
