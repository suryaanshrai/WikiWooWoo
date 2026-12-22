"""Progress of a run: its events, its current phase and what is left of its budget."""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from typing import Any

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos.tool_budget import (
    MAX_FAILED_FETCHES_PER_RUN,
    MAX_FETCHES_PER_RUN,
    MAX_SEARCHES_PER_RUN,
)

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RunBudget:
    searches_used: int
    fetches_used: int
    fetch_failures: int
    lookups_used: int
    cost_usd: float
    cost_cap_usd: float

    @property
    def searches_left(self) -> int:
        return max(0, MAX_SEARCHES_PER_RUN - self.searches_used)

    @property
    def fetches_left(self) -> int:
        return max(0, MAX_FETCHES_PER_RUN - self.fetches_used)

    @property
    def fetch_failures_left(self) -> int:
        return max(0, MAX_FAILED_FETCHES_PER_RUN - self.fetch_failures)

    @property
    def can_search(self) -> bool:
        return self.searches_left > 0

    @property
    def can_fetch(self) -> bool:
        return self.fetches_left > 0 and self.fetch_failures_left > 0

    def counters(self) -> dict[str, int]:
        """The counters that the graph state keeps a copy of."""
        return {
            "searches_used": self.searches_used,
            "fetches_used": self.fetches_used,
            "fetch_failures": self.fetch_failures,
            "lookups_used": self.lookups_used,
        }


async def read_budget(deps: AgentDeps, run_id: uuid.UUID) -> RunBudget:
    async with deps.pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT searches_used, fetches_used, fetch_failures, lookups_used,
                   cost_usd, cost_cap_usd
            FROM runs
            WHERE id = %s
            """,
            (run_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return RunBudget(0, 0, 0, 0, 0.0, float(deps.settings.RUN_COST_CAP_USD))
    return RunBudget(
        searches_used=row["searches_used"],
        fetches_used=row["fetches_used"],
        fetch_failures=row["fetch_failures"],
        lookups_used=row["lookups_used"],
        cost_usd=float(row["cost_usd"]),
        cost_cap_usd=float(row["cost_cap_usd"]),
    )


async def announce_budget(deps: AgentDeps, run_id: uuid.UUID, *, suffix: str) -> RunBudget:
    budget = await read_budget(deps, run_id)
    await emit_run_event(
        deps,
        run_id,
        event_key=f"budget:{suffix}",
        event_type="budget.updated",
        visibility="detail",
        phase=None,
        headline=None,
        payload=asdict(budget),
    )
    return budget


async def emit_run_event(
    deps: AgentDeps,
    run_id: uuid.UUID,
    *,
    event_key: str,
    event_type: str,
    visibility: events_repo.EventVisibility,
    phase: str | None,
    headline: str | None,
    payload: dict[str, Any],
) -> None:
    """Show progress to the user; a run goes on when that fails."""
    try:
        async with deps.pool.connection() as conn:
            await events_repo.append_event(
                conn,
                run_id,
                event_key=event_key,
                event_type=event_type,
                visibility=visibility,
                phase=phase,
                headline=headline,
                payload=payload,
            )
            await conn.commit()
    except Exception as exc:
        logger.warning(
            "agent_emit_event_failed",
            run_id=str(run_id),
            event_key=event_key,
            error_type=type(exc).__name__,
        )


async def set_run_phase(deps: AgentDeps, run_id: uuid.UUID, phase: str) -> None:
    """Show what the run is doing now; a run goes on when that fails."""
    try:
        async with deps.pool.connection() as conn:
            await conn.execute(
                "UPDATE runs SET phase = %s WHERE id = %s AND status = 'running'",
                (phase, run_id),
            )
            await conn.commit()
    except Exception as exc:
        logger.warning(
            "agent_set_phase_failed",
            run_id=str(run_id),
            phase=phase,
            error_type=type(exc).__name__,
        )
