"""Writes the requested overviews of research maps, one after the other and beside the runs."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import structlog

from wikiwoowoo.agent.overview import OverviewOutput, build_overview_messages, check_overview
from wikiwoowoo.core.errors import ServiceCapacityError
from wikiwoowoo.core.tasks import stop_task, wait_for_event
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import map_overviews
from wikiwoowoo.db.repos.research_map import get_research_map
from wikiwoowoo.llm.gateway import ModelGateway

logger = structlog.get_logger(__name__)


class OverviewWriter:
    def __init__(
        self,
        *,
        pool: Any,
        gateway: ModelGateway,
        global_daily_cap_usd: Decimal,
        poll_interval_seconds: float = 2.0,
    ) -> None:
        self._pool = pool
        self._gateway = gateway
        self._daily_cap = global_daily_cap_usd
        self._poll_interval = poll_interval_seconds
        # Three times, because a second try after a cut-off answer may be twice as long.
        self._reserve = 3 * gateway.worst_case_usd(stage="overview", mode="fast")
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run_loop(), name="wk-overview-writer")

    async def stop(self, timeout_seconds: float = 30.0) -> None:
        self._stop_event.set()
        await stop_task(self._task, grace_seconds=timeout_seconds)

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                if await self.run_once():
                    continue
            except Exception as exc:
                logger.warning("overview_loop_error", error=str(exc))
            await wait_for_event(self._stop_event, self._poll_interval)

    async def run_once(self) -> bool:
        """Write the next overview; false when none is waiting."""
        try:
            async with self._pool.connection() as conn:
                await map_overviews.fail_interrupted(conn, global_daily_cap_usd=self._daily_cap)
                job = await map_overviews.start_next(
                    conn, reserved_usd=self._reserve, global_daily_cap_usd=self._daily_cap
                )
        except ServiceCapacityError:
            async with self._pool.connection() as conn:
                await map_overviews.refuse_queued(conn)
            return False
        if job is None:
            return False

        content, model = None, None
        cost = self._reserve / 2  # A failed call may be billed, and no usage report says so.
        try:
            content, cost, model = await self._write(job)
        except Exception as exc:
            logger.warning("overview_failed", overview_id=str(job["id"]), error=str(exc))
        async with self._pool.connection() as conn:
            await map_overviews.finish(
                conn,
                job,
                content=content,
                cost_usd=cost,
                model=model,
                global_daily_cap_usd=self._daily_cap,
            )
        return True

    async def _write(self, job: dict[str, Any]) -> tuple[dict[str, Any] | None, Decimal, str]:
        async with self._pool.connection() as conn:
            research = await get_research_map(
                conn, UserContext(job["user_id"]), only=job["run_ids"]
            )
        # The oldest question is Q1.
        questions = {f"Q{n}": q for n, q in enumerate(reversed(research["questions"]), 1)}
        subjects = {run_id: g["label"] for g in research["groups"] for run_id in g["run_ids"]}
        messages = build_overview_messages(questions, subjects, job["kind"])
        result = await self._gateway.invoke_structured(
            stage="overview",
            schema=OverviewOutput,
            messages=messages,
            mode="fast",
        )
        run_ids = {label: q["run_id"] for label, q in questions.items()}
        # The result has the price of the last attempt only.
        cost = result.cost_usd * result.attempts
        content = check_overview(result.parsed, run_ids, str(messages[-1].content), job["kind"])
        return content, cost, result.model_spec
