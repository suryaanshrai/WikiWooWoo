"""Shared setup: a run of the research graph with scripted model answers and Wikipedia pages."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from evals.fakes import (
    FakeGateway,
    FakeWikimedia,
    ScriptedModel,
    make_agent_settings,
    make_page,
    make_runner,
)

from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import run_queue, run_submission
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.worker.runner import RunExecutionContext


async def run_question(
    env: dict[str, Any],
    wiki: FakeWikimedia,
    script: ScriptedModel,
    *,
    question: str,
    mode: str,
    interactive: bool = False,
    chat_id: uuid.UUID | None = None,
    **settings: Any,
) -> dict[str, Any]:
    """Run one question to its end (or its clarification pause) and return the run detail."""
    runner = make_runner(
        env,
        wiki=wiki,
        gateway=FakeGateway(script),
        settings=make_agent_settings(**({"FAST_LIGHT_JUDGE_ENABLED": False} | settings)),
    )
    row = await submit_and_admit(
        env["app_pool"],
        env["ctx"],
        question=question,
        mode=mode,
        interactive=interactive,
        chat_id=chat_id,
    )
    await runner(execution_context(env, row))
    return await load_detail(env, row["id"])


async def load_detail(env: dict[str, Any], run_id: Any) -> dict[str, Any]:
    async with env["app_pool"].connection() as conn:
        detail: dict[str, Any] = await runs_repo.get_run_detail(conn, env["ctx"], run_id)
    return detail


async def load_events(env: dict[str, Any], run_id: Any) -> list[dict[str, Any]]:
    async with env["app_pool"].connection() as conn:
        cur = await conn.execute(
            "SELECT type AS event_type, visibility, headline, payload FROM run_events "
            "WHERE run_id = %s ORDER BY seq",
            (run_id,),
        )
        return [dict(r) for r in await cur.fetchall()]


async def submit_and_admit(
    app_pool: Any,
    ctx: UserContext,
    *,
    question: str,
    mode: str,
    interactive: bool = True,
    chat_id: uuid.UUID | None = None,
    worker_id: str = "w-test",
) -> dict[str, Any]:
    async with app_pool.connection() as conn:
        sub, _ = await run_submission.submit_run(
            conn,
            ctx,
            request_id=f"req-{uuid.uuid4().hex[:12]}",
            question=question,
            mode=mode,  # type: ignore[arg-type]
            interactive=interactive,
            chat_id=chat_id,
            preset_id=f"{mode}-p6-v1",
            models={},
            embedding_model="openai:text-embedding-3-small",
            cost_cap_usd=Decimal("0.50"),
            default_daily_quota=20,
            global_daily_cap_usd=Decimal("10.00"),
        )
        admitted = await run_queue.admit_next_run(
            conn, worker_id=worker_id, global_max_active_runs=10, per_user_max_active_runs=5
        )
        await conn.commit()
    assert admitted is not None
    assert admitted["id"] == sub["run_id"]
    return admitted


def execution_context(
    env: dict[str, Any], run_row: dict[str, Any], worker_id: str = "w-test"
) -> RunExecutionContext:
    import asyncio

    return RunExecutionContext(
        run_id=run_row["id"],
        worker_id=worker_id,
        run_row=run_row,
        pool=env["app_pool"],
        settings=make_agent_settings(),
        cancel_event=asyncio.Event(),
    )


COMPANY = make_page(1, "Apple Inc.", "Apple Inc. is a technology company founded in 1976.")
FRUIT = make_page(2, "Apple", "An apple is an edible fruit grown on trees.")


def apple_wiki() -> FakeWikimedia:
    # The search only finds the company; the fruit is known from the title lookup alone.
    return FakeWikimedia(
        search_candidates=[COMPANY[0]],
        lookup_entries=[COMPANY[1], FRUIT[1]],
        articles={1: COMPANY[2], 2: FRUIT[2]},
    )


GO = make_page(501, "Go", "Go is a programming language designed at Google in 2009.")


def go_wiki(**over: Any) -> FakeWikimedia:
    script: dict[str, Any] = {"search_candidates": [GO[0]], "articles": {501: GO[2]}}
    return FakeWikimedia(**(script | over))


WRITTEN = (("Go was designed at Google.", "E1"), ("Go is from 1995.", "E1"))
