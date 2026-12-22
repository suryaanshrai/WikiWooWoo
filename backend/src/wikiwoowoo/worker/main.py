"""Starts the worker process: runs, emails, maintenance and metrics."""

from __future__ import annotations

import asyncio
import signal
from contextlib import suppress

import structlog

from wikiwoowoo.agent.runner import build_default_agent_runner
from wikiwoowoo.core.config import Settings, reveal
from wikiwoowoo.core.metrics import start_metrics_server
from wikiwoowoo.db.pools import (
    DatabasePools,
    configure_windows_event_loop,
    create_app_pool,
    create_checkpointer_pool,
)
from wikiwoowoo.llm import tracing
from wikiwoowoo.worker.emails import EmailDispatcher
from wikiwoowoo.worker.leader import MaintenanceLeader
from wikiwoowoo.worker.overviews import OverviewWriter
from wikiwoowoo.worker.runner import RunExecutor, RunWorker

logger = structlog.get_logger(__name__)

# The API uses 9090.
DEFAULT_WORKER_METRICS_PORT = 9091


async def run_worker_service(
    settings: Settings,
    *,
    executor: RunExecutor | None = None,
    metrics_port: int | None = None,
) -> None:
    """Run until SIGTERM or SIGINT, then finish the open work for up to 30 seconds."""
    db_url = reveal(settings.secrets.db_app_url)
    if metrics_port is not None:
        start_metrics_server(metrics_port)

    pool = create_app_pool(db_url, max_size=settings.DB_WORKER_APP_POOL_MAX, name="wk-worker-app")
    cp_pool = (
        create_checkpointer_pool(
            db_url, max_size=settings.DB_WORKER_CP_POOL_MAX, name="wk-worker-cp"
        )
        if executor is None
        else None
    )
    pools = DatabasePools(app_pool=pool, cp_pool=cp_pool)
    await pools.open()

    wikimedia_client = None
    overviews: OverviewWriter | None = None
    active_executor: RunExecutor | None = executor
    if active_executor is None:
        assert pools.cp_pool is not None
        tracing.start(settings)
        runner, wikimedia_client = build_default_agent_runner(
            app_pool=pools.app_pool,
            cp_pool=pools.cp_pool,
            db_url=db_url,
            settings=settings,
        )
        active_executor = runner
        overviews = OverviewWriter(
            pool=pools.app_pool,
            gateway=runner.gateway,
            global_daily_cap_usd=settings.GLOBAL_DAILY_SPEND_CAP_USD,
        )

    worker = RunWorker(
        pool=pools.app_pool, db_url=db_url, settings=settings, executor=active_executor
    )
    emails = EmailDispatcher(
        pool=pools.app_pool,
        settings=settings,
        worker_id=worker.worker_id,
    )
    leader = MaintenanceLeader(pool=pools.app_pool, db_url=db_url, settings=settings)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    worker.start()
    emails.start()
    leader.start()
    if overviews is not None:
        overviews.start()
    logger.info("worker_started", worker_id=worker.worker_id)

    try:
        await stop_event.wait()
    finally:
        logger.info("worker_draining", worker_id=worker.worker_id)
        await leader.stop()
        # Together, not one after the other: each may take 30 s and we are killed after 60 s.
        requeued, *_ = await asyncio.gather(
            worker.drain(timeout_seconds=30.0),
            emails.stop(),
            *([overviews.stop()] if overviews is not None else []),
        )
        await asyncio.to_thread(tracing.stop)
        if wikimedia_client is not None:
            await wikimedia_client.aclose()
        logger.info("worker_stopped", worker_id=worker.worker_id, requeued=requeued)
        await pools.close()


def main(settings: Settings) -> None:
    configure_windows_event_loop()
    port = DEFAULT_WORKER_METRICS_PORT if settings.METRICS_PORT == 9090 else settings.METRICS_PORT
    asyncio.run(run_worker_service(settings, metrics_port=port))
