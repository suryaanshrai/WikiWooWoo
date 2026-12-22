"""A worker process that is killed in the middle of a run."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.integration.helpers import reset_tables, seed_verified_user
from wikiwoowoo.db.pools import DatabasePools, create_app_pool
from wikiwoowoo.db.repos import run_queue, run_submission

pytestmark = pytest.mark.integration

CRASH_WORKER = Path(__file__).resolve().parents[1] / "fixtures" / "crash_worker.py"


def _spawn(mode: str, ready: Path, url: str) -> subprocess.Popen[bytes]:
    env = {**os.environ, "WK_TEST_DB_URL": url}
    return subprocess.Popen(  # noqa: S603
        [sys.executable, str(CRASH_WORKER), mode, str(ready)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


async def wait_until(pred: Any, limit: float, what: str) -> Any:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        val = await pred()
        if val:
            return val
        await asyncio.sleep(0.25)
    raise AssertionError(f"timeout waiting for {what}")


async def test_killed_worker_is_resumed_without_spending_twice(
    test_db_url: str, tmp_path: Path
) -> None:
    pool = create_app_pool(test_db_url, max_size=3, name="m8-kill")
    pools = DatabasePools(app_pool=pool)
    await pools.open()
    procs: list[subprocess.Popen[bytes]] = []
    try:
        await reset_tables(pool)
        async with pool.connection() as conn:
            _, ctx = await seed_verified_user(conn, email="kill-m8@example.com")
            sub, _created = await run_submission.submit_run(
                conn,
                ctx,
                request_id="kill-1",
                question="What is Mars?",
                mode="fast",
                interactive=False,
                chat_id=None,
                preset_id="fast-p6-v1",
                models={},
                embedding_model="openai:text-embedding-3-small",
                cost_cap_usd=Decimal("0.50"),
                default_daily_quota=20,
                global_daily_cap_usd=Decimal("50.00"),
            )
            await conn.commit()
        run_id = uuid.UUID(str(sub["run_id"] if "run_id" in sub else sub["id"]))

        ready = tmp_path / "ready"
        p1 = _spawn("hold", ready, test_db_url)
        procs.append(p1)
        await wait_until(lambda: asyncio.sleep(0, ready.exists()), 60, "worker 1 past spend node")
        p1.kill()  # kill -9 equivalent (TerminateProcess on Windows)
        p1.wait(timeout=10)

        async with pool.connection() as conn:
            await conn.execute(
                "UPDATE runs SET lease_expires_at = now() - interval '1 second' WHERE id = %s",
                (run_id,),
            )
            res = await run_queue.sweep_expired_leases(conn)
            await conn.commit()
            assert res["requeued"] == 1

        p2 = _spawn("finish", tmp_path / "unused", test_db_url)
        procs.append(p2)

        async def done() -> Any:
            async with pool.connection() as conn:
                r = await (
                    await conn.execute("SELECT status, attempts FROM runs WHERE id = %s", (run_id,))
                ).fetchone()
                await conn.commit()
            return r if r and r["status"] == "completed" else None

        row = await wait_until(done, 60, "run completion on worker 2")
        assert row["attempts"] == 2
        async with pool.connection() as conn:
            led = await (
                await conn.execute(
                    "SELECT count(*)::int AS n, max(attempts)::int AS att FROM budget_ledger "
                    "WHERE run_id = %s AND kind = 'search'",
                    (run_id,),
                )
            ).fetchone()
            await conn.commit()
        assert led is not None
        # spend node ran once: one ledger row, settled once (not re-executed after resume)
        assert led["n"] == 1 and led["att"] == 1
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
        await pools.close()
