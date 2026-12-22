"""A worker process that the crash test kills.

Usage: python crash_worker.py <hold|finish> <ready_file>   (DB url in WK_TEST_DB_URL)

Graph (real AsyncPostgresSaver checkpoints): ``spend`` reserves+settles one search unit,
then ``finish`` either blocks forever (hold) or completes the run (finish).
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph

from wikiwoowoo.core.config import SecretsBundle, Settings
from wikiwoowoo.db.pools import configure_windows_event_loop, create_app_pool
from wikiwoowoo.db.repos import run_endings, tool_budget
from wikiwoowoo.worker.runner import RunExecutionContext, RunWorker


class S(TypedDict, total=False):
    spent: bool


async def main(mode: str, ready: Path) -> None:
    url = os.environ["WK_TEST_DB_URL"]
    settings = Settings(
        PUBLIC_BASE_URL="https://research.example.com",
        GLOBAL_DAILY_SPEND_CAP_USD=50,
        WIKIMEDIA_USER_AGENT_CONTACT="t@example.com",
        SMTP_HOST="127.0.0.1",
        SMTP_PORT=1025,
        SMTP_FROM="n@example.com",
        SMTP_TLS_MODE="none",
        CAPTCHA_ENABLED=False,
        LANGFUSE_ENABLED=False,
        RUN_HEARTBEAT_SECONDS=1,
        secrets=SecretsBundle(db_app_url=url),
    )

    async def executor(ctx: RunExecutionContext) -> None:
        async def spend(_: S) -> S:
            async with ctx.pool.connection() as conn:
                res = await tool_budget.reserve_search(conn, run_id=ctx.run_id, unit_key="q1")
                await tool_budget.settle_unit(
                    conn,
                    kind="search",
                    run_id=ctx.run_id,
                    unit_key="q1",
                    succeeded=True,
                    result={"n": 1},
                )
                await conn.commit()
            assert res.allowed
            return {"spent": True}

        async def finish(_: S) -> S:
            if mode == "hold":
                await asyncio.to_thread(ready.write_text, "ready")
                await asyncio.sleep(3600)
            async with ctx.pool.connection() as conn:
                await run_endings.complete_run(
                    conn,
                    run_id=ctx.run_id,
                    end_reason="answered",
                    answer_payload={"sections": [], "citations": [], "gaps": [], "summary": "ok"},
                    worker_id=ctx.worker_id,
                )
                await conn.commit()
            return {}

        g: Any = StateGraph(S)
        g.add_node("spend", spend)
        g.add_node("finish", finish)
        g.add_edge(START, "spend")
        g.add_edge("spend", "finish")
        g.add_edge("finish", END)
        async with AsyncPostgresSaver.from_conn_string(url) as saver:
            graph = g.compile(checkpointer=saver)
            cfg: Any = {"configurable": {"thread_id": str(ctx.run_id)}}
            state = await graph.aget_state(cfg)
            await graph.ainvoke(None if state.next else {}, cfg)

    pool = create_app_pool(url, max_size=4, name="crash-worker")
    await pool.open()
    worker = RunWorker(
        pool=pool,
        db_url=url,
        settings=settings,
        executor=executor,
        worker_id=f"crash-{mode}-{os.getpid()}",
        poll_interval_seconds=0.1,
        heartbeat_interval_seconds=0.5,
        heartbeat_file=None,
    )
    worker.start()
    await asyncio.sleep(3600)


if __name__ == "__main__":
    configure_windows_event_loop()
    asyncio.run(main(sys.argv[1], Path(sys.argv[2])))
