"""Run budgets and model costs, also across retries, crashes, midnight and operator changes."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import SecretStr
from typer.testing import CliRunner

from tests.integration.helpers import Env
from wikiwoowoo.cli.main import app as cli_app
from wikiwoowoo.core.config import SecretsBundle
from wikiwoowoo.core.errors import ServiceCapacityError
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.pools import create_app_pool
from wikiwoowoo.db.repos import llm_costs, run_queue
from wikiwoowoo.db.repos.llm_costs import (
    abandon_llm_cost,
    check_daily_spend_cap,
    raise_if_daily_spend_capped,
    reserve_llm_cost,
    settle_llm_cost,
    sweep_orphaned_reservations,
)
from wikiwoowoo.db.repos.tool_budget import (
    reserve_fetch,
    reserve_lookup,
    reserve_search,
    settle_fetch,
    settle_lookup,
    settle_search,
)
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.llm.errors import CostReserveReachedError, TransientProviderError
from wikiwoowoo.llm.gateway import ModelGateway, make_embedding_usage_recorder
from wikiwoowoo.llm.presets import load_presets_config
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.llm.schemas import StrictLLMOutput
from wikiwoowoo.llm.usage import TokenUsage
from wikiwoowoo.worker.leader import MaintenanceLeader

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]
PRESETS_PATH = REPO_ROOT / "config" / "model-presets.yaml"
PRICING_PATH = REPO_ROOT / "config" / "pricing.yaml"


class _Draft(StrictLLMOutput):
    text: str


async def _seed_run(pool: Any, *, cost_cap: Decimal = Decimal("0.50")) -> UUID:
    user_id = new_uuid7()
    chat_id = new_uuid7()
    run_id = new_uuid7()
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute(
                """
                INSERT INTO users (id, email, password_hash, status)
                VALUES (%s, %s, 'hash', 'active')
                """,
                (user_id, f"m3-{user_id}@example.com"),
            )
            await conn.execute(
                "INSERT INTO chats (id, user_id, title) VALUES (%s, %s, 'M3 Test')",
                (chat_id, user_id),
            )
            await conn.execute(
                """
                INSERT INTO runs (
                    id, user_id, chat_id, chat_ordinal, request_id, request_fingerprint,
                    submitted_via, question, mode, preset_id, models, embedding_model,
                    interactive, flow_version, status, queue_ts, cost_cap_usd
                )
                VALUES (
                    %s, %s, %s, 1, %s, E'\\x01', 'session', 'Test?', 'detailed',
                    'detailed-p6-v1', '{}'::jsonb, 'openai:text-embedding-3-small',
                    true, 1, 'queued', now(), %s
                )
                """,
                (run_id, user_id, chat_id, f"req-{run_id}", cost_cap),
            )
    return run_id


async def test_run_budget_is_three_searches_fetches_and_lookups(test_db_url: str) -> None:
    pool = create_app_pool(test_db_url, max_size=4)
    await pool.open()
    try:
        run_id = await _seed_run(pool)
        missing_run = new_uuid7()

        async with pool.connection() as conn:
            # Missing run error branch.
            with pytest.raises(LookupError):
                await reserve_search(conn, run_id=missing_run, unit_key="s-missing")

            # Search: 3 max, replay returns cached, failed search STILL counts.
            r1 = await reserve_search(conn, run_id=run_id, unit_key="s1")
            assert r1.allowed and not r1.is_replay and r1.state == "reserved"
            await settle_search(
                conn, run_id=run_id, unit_key="s1", succeeded=False, reason="wiki_5xx"
            )
            r1_replay = await reserve_search(conn, run_id=run_id, unit_key="s1")
            assert r1_replay.allowed and r1_replay.is_replay and r1_replay.state == "failed"

            r2 = await reserve_search(conn, run_id=run_id, unit_key="s2")
            await settle_search(
                conn, run_id=run_id, unit_key="s2", succeeded=True, result={"hits": [1]}
            )
            r3 = await reserve_search(conn, run_id=run_id, unit_key="s3")
            await settle_search(conn, run_id=run_id, unit_key="s3", succeeded=True)
            assert r2.allowed and r3.allowed

            r4 = await reserve_search(conn, run_id=run_id, unit_key="s4")
            assert not r4.allowed and r4.reason == "search_budget_exhausted"

            # Lookup: deterministic sorted key, replay, 3 max free.
            l1 = await reserve_lookup(conn, run_id=run_id, titles=["B", "A"])
            l1_same = await reserve_lookup(conn, run_id=run_id, titles=["A", "B"])
            assert l1.allowed and not l1.is_replay
            assert l1_same.is_replay and l1_same.unit_key == l1.unit_key
            await settle_lookup(
                conn,
                run_id=run_id,
                unit_key=l1.unit_key,
                succeeded=True,
                result={"resolved": ["A", "B"]},
            )

            l2 = await reserve_lookup(conn, run_id=run_id, titles=["C"])
            await settle_lookup(
                conn, run_id=run_id, unit_key=l2.unit_key, succeeded=False, reason="timeout"
            )
            l3 = await reserve_lookup(conn, run_id=run_id, titles=["D"])
            await settle_lookup(conn, run_id=run_id, unit_key=l3.unit_key, succeeded=True)
            l4 = await reserve_lookup(conn, run_id=run_id, titles=["E"])
            assert not l4.allowed and l4.reason == "lookup_budget_exhausted"

            # Fetch: 3 failed frees fetches_used, then fail_room blocks 4th failure.
            for pid in (10, 11, 12):
                f = await reserve_fetch(conn, run_id=run_id, page_id=pid)
                assert f.allowed and not f.is_replay
                await settle_fetch(
                    conn, run_id=run_id, page_id=pid, succeeded=False, reason="http_500"
                )
            # Failed page replay is NOT allowed (D-34 no retry).
            f10_replay = await reserve_fetch(conn, run_id=run_id, page_id=10)
            assert f10_replay.is_replay and not f10_replay.allowed
            # No-op settle branches (missing and already-settled).
            await settle_fetch(conn, run_id=run_id, page_id=999, succeeded=True)
            await settle_fetch(conn, run_id=run_id, page_id=10, succeeded=True)
            # 4th new page blocked by fail_room cap!
            f13 = await reserve_fetch(conn, run_id=run_id, page_id=13)
            assert not f13.allowed and f13.reason == "fetch_failure_cap_reached"

            cur = await conn.execute(
                """
                SELECT searches_used, fetches_used, fetch_failures, lookups_used
                FROM runs WHERE id=%s
                """,
                (run_id,),
            )
            row = await cur.fetchone()
            assert row == {
                "searches_used": 3,
                "fetches_used": 0,
                "fetch_failures": 3,
                "lookups_used": 3,
            }

            # Second run tests live=3 fetch cap.
            run2 = await _seed_run(pool)
            for pid in (20, 21, 22):
                f = await reserve_fetch(conn, run_id=run2, page_id=pid)
                assert f.allowed
                await settle_fetch(
                    conn, run_id=run2, page_id=pid, succeeded=True, result={"chunks": 5}
                )
            f20_replay = await reserve_fetch(conn, run_id=run2, page_id=20)
            assert f20_replay.is_replay and f20_replay.allowed
            f23 = await reserve_fetch(conn, run_id=run2, page_id=23)
            assert not f23.allowed and f23.reason == "fetch_budget_exhausted"
    finally:
        await pool.close()


async def test_cost_caps_stop_the_run_and_then_all_new_runs(test_db_url: str) -> None:
    pool = create_app_pool(test_db_url, max_size=4)
    await pool.open()
    try:
        run_id = await _seed_run(pool, cost_cap=Decimal("0.50"))
        # Use an isolated future UTC day so test rows never collide.
        test_day = date(2099, 5, 1)
        daily_cap = Decimal("0.60")

        async with pool.connection() as conn:
            # No daily_spend row yet branch.
            empty_status = await check_daily_spend_cap(
                conn, global_daily_cap_usd=daily_cap, day=test_day
            )
            assert not empty_status.is_capped and empty_status.spent_usd == Decimal("0")

            # Missing usage row error branches.
            with pytest.raises(LookupError):
                await settle_llm_cost(
                    conn,
                    run_id=run_id,
                    call_key="missing",
                    actual_usd=Decimal("0.01"),
                    tokens=TokenUsage(),
                    pricing_version="v1",
                    latency_ms=10,
                    day=test_day,
                )
            with pytest.raises(LookupError):
                await abandon_llm_cost(conn, run_id=run_id, call_key="missing", day=test_day)

            # Reserve $0.20, replay returns existing reservation.
            res1 = await reserve_llm_cost(
                conn,
                run_id=run_id,
                call_key="c1",
                stage="decide",
                provider="anthropic",
                model="claude-haiku-5-5",
                reserved_usd=Decimal("0.20"),
                day=test_day,
            )
            res1_replay = await reserve_llm_cost(
                conn,
                run_id=run_id,
                call_key="c1",
                stage="decide",
                provider="anthropic",
                model="claude-haiku-5-5",
                reserved_usd=Decimal("0.20"),
                day=test_day,
            )
            assert not res1.is_replay and res1_replay.is_replay

            # Abandon c1: releases $0.20 from run, retains 50% ($0.10) in daily_spend!
            ab = await abandon_llm_cost(
                conn, run_id=run_id, call_key="c1", global_daily_cap_usd=daily_cap, day=test_day
            )
            assert ab.released_from_run_usd == Decimal("0.200000")
            assert ab.retained_daily_usd == Decimal("0.100000")
            assert not ab.already_finalized
            ab_again = await abandon_llm_cost(conn, run_id=run_id, call_key="c1", day=test_day)
            assert ab_again.already_finalized

            run_cost_cur = await conn.execute("SELECT cost_usd FROM runs WHERE id=%s", (run_id,))
            run_cost_row = await run_cost_cur.fetchone()
            assert run_cost_row is not None and run_cost_row["cost_usd"] == Decimal("0.000000")

            ds_status = await raise_if_daily_spend_capped(
                conn, global_daily_cap_usd=daily_cap, day=test_day
            )
            assert ds_status.reserved_usd == Decimal("0.100000")
            assert not ds_status.is_capped

            # Below-cap settle branch.
            await reserve_llm_cost(
                conn,
                run_id=run_id,
                call_key="c-small",
                stage="analyze",
                provider="openai",
                model="gpt-6-luna",
                reserved_usd=Decimal("0.01"),
                day=test_day,
            )
            small_settled = await settle_llm_cost(
                conn,
                run_id=run_id,
                call_key="c-small",
                actual_usd=Decimal("0.00"),
                tokens=TokenUsage(10, 0, 0, 5, 0),
                pricing_version="2026-01-01T00:00:00Z",
                latency_ms=50,
                global_daily_cap_usd=daily_cap,
                day=test_day,
            )
            assert not small_settled.spend_capped

            # Effective cap ($0.50 - $0.10 reserve = $0.40) blocks pre-write overspend.
            with pytest.raises(CostReserveReachedError):
                await reserve_llm_cost(
                    conn,
                    run_id=run_id,
                    call_key="too-big",
                    stage="decide",
                    provider="anthropic",
                    model="claude-haiku-5-5",
                    reserved_usd=Decimal("0.41"),
                    effective_cap_usd=Decimal("0.40"),
                    day=test_day,
                )

            # Settle $0.50 on c2 -> total daily = $0.50 spent + $0.10 retained = $0.60 -> CAPPED!
            await reserve_llm_cost(
                conn,
                run_id=run_id,
                call_key="c2",
                stage="write",
                provider="anthropic",
                model="claude-sonnet-5-5",
                reserved_usd=Decimal("0.50"),
                day=test_day,
            )
            settled = await settle_llm_cost(
                conn,
                run_id=run_id,
                call_key="c2",
                actual_usd=Decimal("0.50"),
                tokens=TokenUsage(1000, 0, 0, 500, 0),
                pricing_version="2026-01-01T00:00:00Z",
                latency_ms=1234,
                trace_id=str(run_id),
                global_daily_cap_usd=daily_cap,
                day=test_day,
            )
            assert settled.spend_capped is True and not settled.already_settled
            settled_again = await settle_llm_cost(
                conn,
                run_id=run_id,
                call_key="c2",
                actual_usd=Decimal("0.50"),
                tokens=TokenUsage(1000, 0, 0, 500, 0),
                pricing_version="2026-01-01T00:00:00Z",
                latency_ms=1234,
                day=test_day,
            )
            assert settled_again.already_settled is True

            # Verify HTTP 503 service_capacity_reached with Retry-After until midnight UTC.
            with pytest.raises(ServiceCapacityError) as exc_info:
                await raise_if_daily_spend_capped(
                    conn,
                    global_daily_cap_usd=daily_cap,
                    day=test_day,
                    now=datetime(2099, 5, 1, 12, 0, tzinfo=UTC),
                )
            assert exc_info.value.http_status == 503
            assert exc_info.value.code == "service_capacity_reached"
            assert exc_info.value.retry_after_seconds == 43200

            # Verify orphaned reservation sweep abandons stale rows and keeps 50%.
            run_orphan = await _seed_run(pool)
            await reserve_llm_cost(
                conn,
                run_id=run_orphan,
                call_key="orphan-1",
                stage="analyze",
                provider="openai",
                model="gpt-6-luna",
                reserved_usd=Decimal("0.04"),
                day=test_day,
            )
            await conn.execute(
                """
                UPDATE llm_usage
                SET created_at = now() - interval '120 seconds'
                WHERE run_id = %s AND call_key = 'orphan-1'
                """,
                (run_orphan,),
            )
            # Run abandon cap-trigger branch too (0.60 already exceeded).
            swept = await sweep_orphaned_reservations(
                conn, older_than_seconds=60, global_daily_cap_usd=daily_cap
            )
            assert swept == 1

            # Also verify abandon_llm_cost directly hits daily cap threshold cleanly.
            run_ab_cap = await _seed_run(pool)
            ab_day = date(2099, 5, 2)
            await reserve_llm_cost(
                conn,
                run_id=run_ab_cap,
                call_key="ab-cap",
                stage="write",
                provider="openai",
                model="gpt-6.2-sol",
                reserved_usd=Decimal("0.20"),
                day=ab_day,
            )
            await abandon_llm_cost(
                conn,
                run_id=run_ab_cap,
                call_key="ab-cap",
                global_daily_cap_usd=Decimal("0.10"),
                day=ab_day,
            )
            flag_cur = await conn.execute(
                "SELECT capped_at FROM daily_spend WHERE day = %s", (ab_day,)
            )
            flag_row = await flag_cur.fetchone()
            assert flag_row is not None and flag_row["capped_at"] is not None
            # Clean up global spend_capped flag for other tests.
            await conn.execute(
                "UPDATE service_flags SET value = 'false'::jsonb WHERE key = 'spend_capped'"
            )
    finally:
        await pool.close()


async def test_fallback_calls_and_embeddings_are_booked(test_db_url: str) -> None:
    pool = create_app_pool(test_db_url, max_size=4)
    await pool.open()
    try:
        presets = load_presets_config(PRESETS_PATH)
        pricing = load_pricing_config(PRICING_PATH)
        run_id = await _seed_run(pool, cost_cap=Decimal("0.50"))

        class _FakeRun:
            def __init__(self, spec: str) -> None:
                self._spec = spec

            async def ainvoke(self, _msgs: Any) -> Any:
                if self._spec.startswith("anthropic:"):
                    raise TransientProviderError("503 overloaded")
                return {
                    "raw": AIMessage(
                        content="ok",
                        usage_metadata={
                            "input_tokens": 500,
                            "output_tokens": 100,
                            "total_tokens": 600,
                        },
                    ),
                    "parsed": _Draft(text="Answer from fallback"),
                    "parsing_error": None,
                }

        class _FakeModel:
            def __init__(self, spec: str) -> None:
                self._spec = spec

            def with_structured_output(self, _schema: Any, **_kwargs: Any) -> _FakeRun:
                return _FakeRun(self._spec)

        gw = ModelGateway(
            presets=presets,
            pricing=pricing,
            secrets=SecretsBundle(
                anthropic_api_key=SecretStr("sk-ant"),
                openai_api_key=SecretStr("sk-oai"),
                gemini_api_key=SecretStr("AIza"),
            ),
            db_pool=pool,
            model_builder=lambda spec, **_kw: _FakeModel(spec),
        )
        res = await gw.invoke_structured(
            stage="analyze",
            schema=_Draft,
            messages=[HumanMessage(content="Explain gravity")],
            mode="detailed",
            run_id=run_id,
            call_key="analyze-0",
            is_pre_write=True,
            cost_cap_usd=Decimal("0.50"),
        )
        assert res.provider == "openai"

        # Wire M2 EmbeddingClient usage_recorder -> llm_usage!
        class _FakeEmbBackend:
            async def aembed_documents(
                self, texts: list[str], *args: Any, **kwargs: Any
            ) -> list[list[float]]:
                return [[0.0] * 1536 for _ in texts]

            async def aembed_query(self, text: str, *args: Any, **kwargs: Any) -> list[float]:
                return [0.0] * 1536

        emb = EmbeddingClient(
            model_id="openai:text-embedding-3-small",
            backend=_FakeEmbBackend(),
            usage_recorder=make_embedding_usage_recorder(db_pool=pool, pricing=pricing),
        )
        await emb.embed_documents(["hello world chunk"], run_id=run_id)
        await emb.embed_query("gravity query", run_id=run_id)

        async with pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT call_key, stage, provider, state, fallback_from, input_tokens, output_tokens
                FROM llm_usage
                WHERE run_id = %s
                ORDER BY created_at ASC, call_key ASC
                """,
                (run_id,),
            )
            rows = await cur.fetchall()
            by_key = {str(r["call_key"]): r for r in rows}
            assert by_key["analyze-0"]["state"] == "abandoned"
            assert by_key["analyze-0:fb1"]["state"] == "settled"
            assert by_key["analyze-0:fb1"]["fallback_from"] == "anthropic:claude-haiku-5-5"
            assert by_key["analyze-0:fb1"]["input_tokens"] == 500
            assert any(r["stage"] == "embed_chunks" and r["state"] == "settled" for r in rows)
            assert any(r["stage"] == "embed_query" and r["state"] == "settled" for r in rows)
    finally:
        await pool.close()


CAP = Decimal("1.00")


async def _reserve(env: Env, run: uuid.UUID, key: str, usd: str, **kw: Any) -> None:
    async with env.pool.connection() as conn:
        await llm_costs.reserve_llm_cost(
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


async def _settle(env: Env, run: uuid.UUID, key: str, usd: str) -> llm_costs.CostSettlement:
    async with env.pool.connection() as conn:
        res = await llm_costs.settle_llm_cost(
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


async def _day(env: Env, day: date) -> tuple[Decimal, Decimal]:
    row = await env.one("SELECT spent_usd, reserved_usd FROM daily_spend WHERE day = %s", day)
    return row["spent_usd"], row["reserved_usd"]


async def _move_to_yesterday(env: Env, key: str) -> date:
    """Pretend the reservation was made just before midnight."""
    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    await env.execute(
        "UPDATE llm_usage SET created_at = created_at - interval '1 day' WHERE call_key = %s", key
    )
    await env.execute("UPDATE daily_spend SET day = %s", yesterday)
    return yesterday


async def _capped(env: Env) -> bool:
    row = await env.one("SELECT value FROM service_flags WHERE key = 'spend_capped'")
    return bool(row["value"])


async def test_call_that_crosses_midnight_is_settled_on_its_own_day(env: Env) -> None:
    today = datetime.now(UTC).date()
    ctx, _ = await env.user("midnight")
    run = await env.run(ctx)
    await _reserve(env, run, "late", "0.30")
    yesterday = await _move_to_yesterday(env, "late")
    await _reserve(env, run, "new", "0.10")

    await _settle(env, run, "late", "0.20")
    assert await _day(env, yesterday) == (Decimal("0.20"), Decimal("0"))
    assert await _day(env, today) == (Decimal("0"), Decimal("0.10"))


async def test_yesterdays_cap_does_not_pause_today(env: Env) -> None:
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
async def test_repeating_a_call_after_a_crash_counts_its_real_cost(env: Env, first: str) -> None:
    today = datetime.now(UTC).date()
    ctx, _ = await env.user("repeat")
    run = await env.run(ctx)
    await _reserve(env, run, "c1", "0.20")
    if first == "settled":
        await _settle(env, run, "c1", "0.05")
        before = (Decimal("0.05"), Decimal("0"))
    else:
        async with env.pool.connection() as conn:
            await llm_costs.abandon_llm_cost(conn, run_id=run, call_key="c1")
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


async def test_repeated_call_still_respects_the_run_cap(env: Env) -> None:
    ctx, _ = await env.user("repeat-cap")
    run = await env.run(ctx)
    await _reserve(env, run, "c1", "0.30")
    await _settle(env, run, "c1", "0.30")
    with pytest.raises(CostReserveReachedError):
        await _reserve(env, run, "c1", "0.30")  # 0.60 > the run's 0.50


async def test_sweep_leaves_calls_that_are_still_running(env: Env) -> None:
    ctx, _ = await env.user("sweep")
    run = await env.run(ctx)
    await _reserve(env, run, "slow", "0.20")

    async def sweep() -> int:
        async with env.pool.connection() as conn:
            n = await llm_costs.sweep_orphaned_reservations(conn, older_than_seconds=120)
            await conn.commit()
        return n

    await env.execute(
        "UPDATE runs SET segment_started_at = now() - interval '10 minutes' WHERE id = %s", run
    )
    await env.execute("UPDATE llm_usage SET created_at = now() - interval '5 minutes'")
    assert await sweep() == 0, "a long model call by a live worker is not an orphan"

    async with env.pool.connection() as conn:
        await run_queue.requeue_run_on_drain(conn, run_id=run, worker_id="w1")
        await conn.commit()
    assert await sweep() == 1
    async with env.pool.connection() as conn:
        assert await run_queue.admit_next_run(conn, worker_id="w2") is not None
        await conn.commit()
    assert (await env.one("SELECT cost_usd FROM runs WHERE id = %s", run))["cost_usd"] == 0


async def test_sweep_does_not_deadlock_with_a_worker(env: Env) -> None:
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
                n = await llm_costs.sweep_orphaned_reservations(conn, older_than_seconds=120)
                await conn.commit()
            return n

        task = asyncio.create_task(sweep())
        done, _ = await asyncio.wait({task}, timeout=2)
        assert done, "the sweep must skip a busy run, not wait for it holding daily_spend"
        assert task.result() == 1


def _leader(env: Env) -> MaintenanceLeader:
    settings = env.settings.model_copy(update={"GLOBAL_DAILY_SPEND_CAP_USD": CAP})
    return MaintenanceLeader(pool=env.pool, db_url=env.db_url, settings=settings)


async def _rollover(env: Env, leader: MaintenanceLeader) -> bool:
    async with env.pool.connection() as conn:
        ran = await leader.run_midnight_rollover(conn)
        await conn.commit()
    return ran


async def test_restarting_the_leader_does_not_lift_todays_cap(env: Env) -> None:
    today = datetime.now(UTC).date()
    await env.execute("INSERT INTO daily_spend (day, spent_usd) VALUES (%s, 2)", today)
    await env.execute("UPDATE service_flags SET value = 'true' WHERE key = 'spend_capped'")
    await _rollover(env, _leader(env))
    assert await _capped(env) is True

    await env.execute("UPDATE daily_spend SET day = %s", today - timedelta(days=1))
    await _rollover(env, _leader(env))
    assert await _capped(env) is False


async def test_failed_rollover_is_tried_again(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    leader = _leader(env)
    await env.execute("UPDATE service_flags SET value = 'true' WHERE key = 'spend_capped'")

    async def boom(*_: Any, **__: Any) -> None:
        raise OSError("db restart")

    with monkeypatch.context() as m:
        m.setattr(llm_costs, "check_daily_spend_cap", boom)
        with pytest.raises(OSError):
            await _rollover(env, leader)
    assert await _rollover(env, leader) is True
    assert await _capped(env) is False
    assert await _rollover(env, leader) is False


async def test_operator_can_raise_the_cap_for_today(env: Env) -> None:
    today = datetime.now(UTC).date()
    ctx, hdr = await env.user("override")
    run = await env.run(ctx)
    await env.execute("UPDATE daily_spend SET spent_usd = 60 WHERE day = %s", today)
    await env.execute(
        "INSERT INTO daily_spend (day, spent_usd) VALUES (%s, 60) ON CONFLICT (day) DO NOTHING",
        today,
    )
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
        await env.execute("DELETE FROM service_flags WHERE key = 'daily_spend_cap_override_usd'")
