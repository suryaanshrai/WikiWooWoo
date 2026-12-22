"""Integration tests for M3: budget_ledger (100% branch), caps, daily_spend, and gateway."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import SecretStr

from wikiwoowoo.core.config import SecretsBundle
from wikiwoowoo.core.errors import ServiceCapacityError
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.pools import create_app_pool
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
from wikiwoowoo.llm.presets import compute_answer_reserve_usd, load_presets_config
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.llm.schemas import StrictLLMOutput
from wikiwoowoo.llm.usage import TokenUsage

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


@pytest.mark.integration
async def test_budget_ledger_3_3_3_caps_and_branches(test_db_url: str) -> None:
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


@pytest.mark.integration
async def test_cost_cap_daily_spend_50pct_abandon_and_503(test_db_url: str) -> None:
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


@pytest.mark.integration
async def test_gateway_db_fallback_and_embedding_usage_recorder(test_db_url: str) -> None:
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
            answer_reserve_usd=compute_answer_reserve_usd(
                presets.get_preset("detailed-p6-v1"), pricing
            ),
        )
        assert res.provider == "openai"

        # Wire M2 EmbeddingClient usage_recorder -> llm_usage!
        class _FakeEmbBackend:
            async def aembed_documents(
                self, texts: list[str], *args: Any, **kwargs: Any
            ) -> list[list[float]]:
                return [[0.0] * 1536 for _ in texts]

            async def aembed_query(
                self, text: str, *args: Any, **kwargs: Any
            ) -> list[float]:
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
