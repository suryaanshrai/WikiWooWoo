"""Spend ledger across retries, crashes, midnight and the operator override (FR-14, D-67)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.integration.test_guards import Env, env  # noqa: F401
from wikiwoowoo.cli.main import app as cli_app
from wikiwoowoo.db.repos import ledger
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.llm.errors import CostReserveReachedError
from wikiwoowoo.llm.usage import TokenUsage
from wikiwoowoo.worker.leader import MaintenanceLeader

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

CAP = Decimal("1.00")


async def _reserve(env: Env, run: uuid.UUID, key: str, usd: str, **kw: Any) -> None:  # noqa: F811
    async with env.pool.connection() as conn:
        await ledger.reserve_llm_cost(
            conn,
            run_id=run,
            call_key=key,
            stage="write",
            provider="openai",
            model="m",
            reserved_usd=Decimal(usd),
            **kw,
        )
        await conn.commit()


async def _settle(
    env: Env, run: uuid.UUID, key: str, usd: str  # noqa: F811
) -> ledger.CostSettlement:
    async with env.pool.connection() as conn:
        res = await ledger.settle_llm_cost(
            conn,
            run_id=run,
            call_key=key,
            actual_usd=Decimal(usd),
            tokens=TokenUsage(10, 0, 0, 5, 0),
            pricing_version="v1",
            latency_ms=1,
            global_daily_cap_usd=CAP,
        )
        await conn.commit()
    return res


async def _day(env: Env, day: date) -> tuple[Decimal, Decimal]:  # noqa: F811
    row = await env.one("SELECT spent_usd, reserved_usd FROM daily_spend WHERE day = %s", day)
    return row["spent_usd"], row["reserved_usd"]


async def _move_to_yesterday(env: Env, key: str) -> date:  # noqa: F811
    """Pretend the reservation was made just before midnight."""
    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    await env.execute(
        "UPDATE llm_usage SET created_at = created_at - interval '1 day' WHERE call_key = %s", key
    )
    await env.execute("UPDATE daily_spend SET day = %s", yesterday)
    return yesterday


async def _capped(env: Env) -> bool:  # noqa: F811
    row = await env.one("SELECT value FROM service_flags WHERE key = 'spend_capped'")
    return bool(row["value"])


async def test_call_that_crosses_midnight_is_settled_on_its_own_day(env: Env) -> None:  # noqa: F811
    today = datetime.now(UTC).date()
    ctx, _ = await env.user("midnight")
    run = await env.run(ctx)
    await _reserve(env, run, "late", "0.30")
    yesterday = await _move_to_yesterday(env, "late")
    await _reserve(env, run, "new", "0.10")

    await _settle(env, run, "late", "0.20")
    assert await _day(env, yesterday) == (Decimal("0.20"), Decimal("0"))
    assert await _day(env, today) == (Decimal("0"), Decimal("0.10"))


async def test_yesterdays_cap_does_not_pause_today(env: Env) -> None:  # noqa: F811
    ctx, _ = await env.user("cap-yesterday")
    run = await env.run(ctx)
    await _reserve(env, run, "late", "0.30")
    yesterday = await _move_to_yesterday(env, "late")
    await env.execute("UPDATE daily_spend SET spent_usd = 5 WHERE day = %s", yesterday)
    await _settle(env, run, "late", "0.20")
    assert await _capped(env) is False

    await _reserve(env, run, "now", "0.30")
    await env.execute(
        "UPDATE daily_spend SET spent_usd = 5 WHERE day = %s", datetime.now(UTC).date()
    )
    assert (await _settle(env, run, "now", "0.20")).spend_capped
    assert await _capped(env) is True


@pytest.mark.parametrize("first", ["abandoned", "settled"])
async def test_repeating_a_call_after_a_crash_counts_its_real_cost(
    env: Env, first: str  # noqa: F811
) -> None:
    today = datetime.now(UTC).date()
    ctx, _ = await env.user("repeat")
    run = await env.run(ctx)
    await _reserve(env, run, "c1", "0.20")
    if first == "settled":
        await _settle(env, run, "c1", "0.05")
        before = (Decimal("0.05"), Decimal("0"))
    else:
        async with env.pool.connection() as conn:
            await ledger.abandon_llm_cost(conn, run_id=run, call_key="c1")
            await conn.commit()
        before = (Decimal("0"), Decimal("0.10"))  # half stays reserved: it may have been billed
    assert await _day(env, today) == before

    # The resumed run makes the same call again, and pays again.
    await _reserve(env, run, "c1", "0.20")
    assert await _day(env, today) == (before[0], before[1] + Decimal("0.20"))
    assert not (await _settle(env, run, "c1", "0.15")).already_settled

    assert await _day(env, today) == (before[0] + Decimal("0.15"), before[1])
    row = await env.one(
        """
        SELECT r.cost_usd AS run_cost, u.cost_usd AS call_cost, u.input_tokens
        FROM runs r JOIN llm_usage u ON u.run_id = r.id WHERE r.id = %s
        """,
        run,
    )
    calls = 2 if first == "settled" else 1
    assert row["run_cost"] == row["call_cost"] == before[0] + Decimal("0.15")
    assert row["input_tokens"] == 10 * calls


async def test_repeated_call_still_respects_the_run_cap(env: Env) -> None:  # noqa: F811
    ctx, _ = await env.user("repeat-cap")
    run = await env.run(ctx)
    await _reserve(env, run, "c1", "0.30")
    await _settle(env, run, "c1", "0.30")
    with pytest.raises(CostReserveReachedError):
        await _reserve(env, run, "c1", "0.30")  # 0.60 > the run's 0.50


async def test_sweep_leaves_calls_that_are_still_running(env: Env) -> None:  # noqa: F811
    ctx, _ = await env.user("sweep")
    run = await env.run(ctx)
    await _reserve(env, run, "slow", "0.20")

    async def sweep() -> int:
        async with env.pool.connection() as conn:
            n = await ledger.sweep_orphaned_reservations(conn, older_than_seconds=120)
            await conn.commit()
        return n

    await env.execute(
        "UPDATE runs SET segment_started_at = now() - interval '10 minutes' WHERE id = %s", run
    )
    await env.execute("UPDATE llm_usage SET created_at = now() - interval '5 minutes'")
    assert await sweep() == 0, "a long model call by a live worker is not an orphan"

    async with env.pool.connection() as conn:
        await runs_repo.requeue_run_on_drain(conn, run_id=run, worker_id="w1")
        await conn.commit()
    assert await sweep() == 1
    async with env.pool.connection() as conn:
        assert await runs_repo.admit_next_run(conn, worker_id="w2") is not None
        await conn.commit()
    assert (await env.one("SELECT cost_usd FROM runs WHERE id = %s", run))["cost_usd"] == 0


async def test_sweep_does_not_deadlock_with_a_worker(env: Env) -> None:  # noqa: F811
    ctx, _ = await env.user("deadlock")
    r1, r2 = await env.run(ctx, admit_as=None), await env.run(ctx, admit_as=None)
    for run in (r1, r2):
        await _reserve(env, run, "c", "0.10")
    await env.execute("UPDATE llm_usage SET created_at = now() - interval '5 minutes'")

    async with env.pool.connection() as worker:
        # The worker holds r2 and is about to touch daily_spend.
        await worker.execute("SELECT 1 FROM runs WHERE id = %s FOR UPDATE", (r2,))

        async def sweep() -> int:
            async with env.pool.connection() as conn:
                n = await ledger.sweep_orphaned_reservations(conn, older_than_seconds=120)
                await conn.commit()
            return n

        task = asyncio.create_task(sweep())
        done, _ = await asyncio.wait({task}, timeout=2)
        assert done, "the sweep must skip a busy run, not wait for it holding daily_spend"
        assert task.result() == 1


# --- Midnight rollover and operator override --------------------------------------------------


def _leader(env: Env) -> MaintenanceLeader:  # noqa: F811
    settings = env.settings.model_copy(update={"GLOBAL_DAILY_SPEND_CAP_USD": CAP})
    return MaintenanceLeader(pool=env.pool, db_url=env.db_url, settings=settings)


async def _rollover(env: Env, leader: MaintenanceLeader) -> bool:  # noqa: F811
    async with env.pool.connection() as conn:
        ran = await leader.run_midnight_rollover(conn)
        await conn.commit()
    return ran


async def test_restarting_the_leader_does_not_lift_todays_cap(env: Env) -> None:  # noqa: F811
    today = datetime.now(UTC).date()
    await env.execute("INSERT INTO daily_spend (day, spent_usd) VALUES (%s, 2)", today)
    await env.execute("UPDATE service_flags SET value = 'true' WHERE key = 'spend_capped'")
    await _rollover(env, _leader(env))
    assert await _capped(env) is True

    await env.execute("UPDATE daily_spend SET day = %s", today - timedelta(days=1))
    await _rollover(env, _leader(env))
    assert await _capped(env) is False


async def test_failed_rollover_is_tried_again(
    env: Env, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    leader = _leader(env)
    await env.execute("UPDATE service_flags SET value = 'true' WHERE key = 'spend_capped'")

    async def boom(*_: Any, **__: Any) -> None:
        raise OSError("db restart")

    with monkeypatch.context() as m:
        m.setattr(ledger, "check_daily_spend_cap", boom)
        with pytest.raises(OSError):
            await _rollover(env, leader)
    assert await _rollover(env, leader) is True
    assert await _capped(env) is False
    assert await _rollover(env, leader) is False


async def test_operator_can_raise_the_cap_for_today(env: Env) -> None:  # noqa: F811
    today = datetime.now(UTC).date()
    ctx, hdr = await env.user("override")
    run = await env.run(ctx)
    await env.execute("UPDATE daily_spend SET spent_usd = 60 WHERE day = %s", today)
    await env.execute("INSERT INTO daily_spend (day, spent_usd) VALUES (%s, 60) "
                      "ON CONFLICT (day) DO NOTHING", today)
    await env.execute("UPDATE service_flags SET value = 'true' WHERE key = 'spend_capped'")

    async def submit(key: str) -> int:
        body = {"request_id": key, "question": "What is Mars?"}
        return (await env.client.post("/v1/runs", headers=hdr, json=body)).status_code

    try:
        assert await submit("a") == 503
        res = await asyncio.to_thread(
            CliRunner().invoke, cli_app, ["spend-cap", "set", "80", "--db-url", env.db_url]
        )
        assert res.exit_code == 0, res.output
        assert await submit("b") == 201
        await _reserve(env, run, "c", "0.10")
        assert not (await _settle(env, run, "c", "0.10")).spend_capped
        assert await _capped(env) is False

        await env.execute(
            "UPDATE service_flags SET updated_at = now() - interval '1 day' "
            "WHERE key = 'daily_spend_cap_override_usd'"
        )
        assert await submit("c") == 503, "the override is for one day only"
    finally:
        await env.execute(
            "DELETE FROM service_flags WHERE key = 'daily_spend_cap_override_usd'"
        )
