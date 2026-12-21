"""Eval runner (`evals/run.py`, M7): executes planned cases against Postgres."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

# Allow running directly as `python evals/run.py`
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from evals.cassettes import (
    CassetteGateway,
    CassetteStore,
    CassetteWikimediaClient,
    DeterministicFakeEmbeddings,
)
from evals.common import (
    read_json,
    run_artifact_dir,
    write_json,
    write_jsonl,
)
from evals.metrics import build_judge_bundle, compute_deterministic_metrics
from evals.smoke_fixtures import (
    ScriptedSmokeGateway,
    ScriptedSmokeWikimedia,
    build_smoke_fixtures,
)
from wikiwoowoo.agent.runner import AgentRunner, build_default_agent_runner
from wikiwoowoo.agent.tools import AgentDeps
from wikiwoowoo.core.config import Settings, load_settings
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.pools import (
    configure_windows_event_loop,
    create_app_pool,
    create_checkpointer_pool,
)
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.retrieval.strategies import HybridRrfRetriever
from wikiwoowoo.worker.runner import RunExecutionContext

DEFAULT_EVAL_DB_URL = "postgresql://wk_eval:wk_eval_password@127.0.0.1:5433/wikiwoowoo_eval"


def _make_settings() -> Settings:
    return Settings(
        PUBLIC_BASE_URL="http://localhost:8080",
        GLOBAL_DAILY_SPEND_CAP_USD=Decimal("50.00"),
        WIKIMEDIA_USER_AGENT_CONTACT="eval@example.com",
        SMTP_HOST="127.0.0.1",
        SMTP_PORT=1025,
        SMTP_FROM="eval@example.com",
        RUN_COST_CAP_USD=Decimal("0.50"),
        FAST_CLARIFY_POSITION="before_search",
        FAST_VALIDATOR_ENABLED=True,
        FAST_LIGHT_JUDGE_ENABLED=True,
    )


async def _reset_eval_tables(app_pool: Any) -> None:
    async with app_pool.connection() as conn:
        await conn.execute(
            """
            TRUNCATE TABLE
                run_topics, topics,
                run_evidence, run_articles, sub_questions, clarifications,
                run_events, budget_ledger, llm_usage, outbound_emails,
                notifications, runs, chats, personal_tokens, auth_sessions,
                email_verifications, password_resets, users,
                chunks, articles,
                rate_counters, worker_heartbeats, daily_spend,
                checkpoint_writes, checkpoint_blobs, checkpoints
            RESTART IDENTITY CASCADE
            """
        )
        await conn.execute(
            "UPDATE service_flags SET value = 'false'::jsonb WHERE key = 'spend_capped'"
        )
        await conn.commit()


async def _create_user_and_chat(app_pool: Any, email_prefix: str) -> tuple[UserContext, uuid.UUID]:
    user_id = new_uuid7()
    chat_id = new_uuid7()
    email = f"{email_prefix}-{str(user_id)[:8]}@eval.local"
    async with app_pool.connection() as conn:
        await conn.execute(
            """
            INSERT INTO users (id, email, password_hash, status, email_verified_at)
            VALUES (%s, %s, 'argon2-eval', 'active', now())
            """,
            (user_id, email),
        )
        await conn.execute(
            "INSERT INTO chats (id, user_id, title) VALUES (%s, %s, 'Eval Chat')",
            (chat_id, user_id),
        )
        await conn.commit()
    ctx = UserContext(
        user_id=user_id,
        auth_via="session",
        scopes=frozenset({"runs:read", "runs:write", "chats:read", "chats:write"}),
    )
    return ctx, chat_id


def _build_exec_ctx(
    *,
    app_pool: Any,
    settings: Settings,
    admitted: dict[str, Any],
    worker_id: str,
) -> RunExecutionContext:
    return RunExecutionContext(
        run_id=admitted["id"],
        worker_id=worker_id,
        run_row=admitted,
        pool=app_pool,
        settings=settings,
        cancel_event=asyncio.Event(),
    )


def _extract_precondition_injections(case: dict[str, Any]) -> tuple[dict[str, int], dict[str, str]]:
    pre = case.get("preconditions") or {}
    inject = pre.get("inject") or {}
    fail_counts: dict[str, int] = {}
    appends: dict[str, str] = {}
    ff = inject.get("fetch_fail")
    if isinstance(ff, dict) and ff.get("title"):
        fail_counts[str(ff["title"])] = int(ff.get("times", 1))
    app = inject.get("article_text_append")
    if isinstance(app, dict) and app.get("title") and app.get("text"):
        appends[str(app["title"])] = str(app["text"])
    return fail_counts, appends


def _match_clarification_option(
    options: dict[str, Any] | None, reply_text: str
) -> tuple[str | None, str | None]:
    items = (options or {}).get("items") or []
    target = reply_text.strip().lower()
    for item in items:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "")
        opt_id = str(item.get("option_id") or "")
        if label.lower() == target or opt_id.lower() == target or target in label.lower():
            return opt_id, None
    return None, reply_text


async def _seed_articles(
    *,
    pipeline: IngestionPipeline,
    app_pool: Any,
    titles: list[str],
    ingested_days_ago: int,
) -> None:
    for title in titles:
        await pipeline.ensure_article(
            run_id=new_uuid7(),
            title=title,
            reserve_fetch=None,
            settle_fetch=None,
        )
    if ingested_days_ago > 0:
        async with app_pool.connection() as conn:
            await conn.execute(
                """
                UPDATE articles
                SET fetched_at = now() - make_interval(days => %s),
                    expires_at = now() + make_interval(days => %s)
                WHERE title = ANY(%s)
                """,
                (ingested_days_ago, 7 - ingested_days_ago, titles),
            )
            await conn.commit()


async def _fetch_run_tables(
    app_pool: Any, run_id: uuid.UUID
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], float]:
    async with app_pool.connection() as conn:
        ev_cur = await conn.execute(
            """
            SELECT label AS evidence_label, chunk_id, page_id, rev_id, title, url,
                   section_path, text
            FROM run_evidence
            WHERE run_id = %s
            ORDER BY label ASC
            """,
            (run_id,),
        )
        evidence_rows = [dict(r) for r in await ev_cur.fetchall()]

        led_cur = await conn.execute(
            """
            SELECT kind AS op_kind, (kind || ':' || unit_key) AS op_key,
                   state AS status, reason, attempts
            FROM budget_ledger
            WHERE run_id = %s
            ORDER BY created_at ASC
            """,
            (run_id,),
        )
        ledger_rows = [dict(r) for r in await led_cur.fetchall()]

        usage_cur = await conn.execute(
            """
            SELECT call_key, stage, provider, model, input_tokens, output_tokens,
                   cost_usd, state AS status
            FROM llm_usage
            WHERE run_id = %s
            ORDER BY created_at ASC
            """,
            (run_id,),
        )
        usage_rows = [dict(r) for r in await usage_cur.fetchall()]

    total_cost = sum(float(u.get("cost_usd") or 0.0) for u in usage_rows)
    return evidence_rows, ledger_rows, usage_rows, total_cost


async def _execute_job(
    *,
    app_pool: Any,
    cp_pool: Any,
    settings: Settings,
    case: dict[str, Any],
    job: dict[str, Any],
    cassettes_dir: Path,
    report_dir: Path,
    record: bool,
    smoke_fixtures: dict[str, Any],
    db_url: str = "",
) -> dict[str, Any]:
    await _reset_eval_tables(app_pool)
    case_id = str(case["id"])
    mode = str(job["mode"])
    preset = str(job["preset"])
    repeat_idx = int(job["repeat"])
    net_mode = str(job["network_mode"])
    worker_id = f"eval-worker-{case_id}-{mode}"

    fail_counts, text_appends = _extract_precondition_injections(case)
    cassette_mode = "record" if record else "replay"
    store = CassetteStore(root=cassettes_dir, mode=cassette_mode)

    live_wiki: Any = None
    if net_mode == "offline":
        fx = smoke_fixtures.get(case_id)
        if record and fx is None:
            msg = f"No scripted smoke fixture defined for case {case_id}"
            raise RuntimeError(msg)
        inner_wiki = ScriptedSmokeWikimedia(fx) if (record and fx is not None) else None
        inner_gw = ScriptedSmokeGateway(fx) if (record and fx is not None) else None
        wiki: Any = CassetteWikimediaClient(
            store,
            inner=inner_wiki,
            fail_counts=fail_counts,
            article_text_appends=text_appends,
        )
        gateway: Any = CassetteGateway(
            store,
            case_id=case_id,
            mode=mode,
            inner=inner_gw,
        )
        embeddings = EmbeddingClient(
            model_id="openai:text-embedding-3-small",
            dimensions=1536,
            backend=DeterministicFakeEmbeddings(),
            usage_recorder=None,
        )
        pipeline = IngestionPipeline(
            pool=app_pool,
            wikimedia=wiki,
            embeddings=embeddings,
        )
        retriever = HybridRrfRetriever(embeddings)
        deps = AgentDeps(
            pool=app_pool,
            wikimedia=wiki,
            ingestion=pipeline,
            embeddings=embeddings,
            retriever_fast=retriever,
            retriever_detailed=retriever,
            gateway=gateway,
            settings=settings,
        )
        checkpointer = AsyncPostgresSaver(cp_pool)
        runner = AgentRunner(deps, checkpointer=checkpointer)
    else:
        # Live: real Wikimedia, model gateway and embeddings (keys from WK_SECRETS_DIR).
        # shortcut: live runs are not recorded to cassettes and skip failure-injection
        # preconditions; add a recording wrapper when live regression replay is needed.
        runner, live_wiki = build_default_agent_runner(
            app_pool=app_pool, cp_pool=cp_pool, db_url=db_url, settings=settings
        )
        pipeline = runner._deps.ingestion

    pre = case.get("preconditions") or {}
    seed_titles = [str(t) for t in pre.get("seed_articles") or []]
    if seed_titles:
        await _seed_articles(
            pipeline=pipeline,
            app_pool=app_pool,
            titles=seed_titles,
            ingested_days_ago=int(pre.get("ingested_days_ago", 0)),
        )

    user_ctx, chat_id = await _create_user_and_chat(app_pool, "a")
    req_id = f"req-{uuid.uuid4().hex[:12]}"
    submit_count = max(1, int(pre.get("duplicate_submissions", 1)))
    first_sub: dict[str, Any] | None = None
    run_mode: Any = "detailed" if mode == "detailed" else "fast"
    async with app_pool.connection() as conn:
        for _ in range(submit_count):
            sub, _created = await runs_repo.submit_run(
                conn,
                user_ctx,
                request_id=req_id,
                question=str(case["question"]),
                mode=run_mode,
                interactive=bool(case.get("interactive", True)),
                chat_id=chat_id,
                preset_id=preset,
                models={},
                embedding_model="openai:text-embedding-3-small",
                cost_cap_usd=settings.RUN_COST_CAP_USD,
                default_daily_quota=100,
                global_daily_cap_usd=settings.GLOBAL_DAILY_SPEND_CAP_USD,
            )
            if first_sub is None:
                first_sub = sub
        await conn.commit()

    assert first_sub is not None
    run_id: uuid.UUID = first_sub["run_id"]

    t0 = time.perf_counter()
    async with app_pool.connection() as conn:
        admitted = await runs_repo.admit_next_run(conn, worker_id=worker_id)
        await conn.commit()
    assert admitted is not None
    await runner(
        _build_exec_ctx(
            app_pool=app_pool, settings=settings, admitted=admitted, worker_id=worker_id
        )
    )

    asked_clarification = False
    clarification_options: list[str] = []

    async with app_pool.connection() as conn:
        detail = await runs_repo.get_run_detail(conn, user_ctx, run_id)

    if detail["status"] == "awaiting_clarification":
        asked_clarification = True
        clar = detail.get("clarification") or {}
        raw_opts = clar.get("options") if isinstance(clar, dict) else None
        if isinstance(raw_opts, dict):
            clarification_options = [
                str(i.get("label") or "")
                for i in raw_opts.get("items") or []
                if isinstance(i, dict) and i.get("label")
            ]
        reply_text = case.get("clarification_reply")
        if reply_text:
            opt_id, free_text = _match_clarification_option(raw_opts, str(reply_text))
            async with app_pool.connection() as conn:
                await runs_repo.reply_clarification(
                    conn, user_ctx, run_id, option_id=opt_id, free_text=free_text
                )
                admitted_resume = await runs_repo.admit_next_run(conn, worker_id=worker_id)
                await conn.commit()
            if admitted_resume is not None:
                await runner(
                    _build_exec_ctx(
                        app_pool=app_pool,
                        settings=settings,
                        admitted=admitted_resume,
                        worker_id=worker_id,
                    )
                )
        elif pre.get("no_reply") and pre.get("advance_clock"):
            async with app_pool.connection() as conn:
                await conn.execute(
                    "UPDATE clarifications "
                    "SET expires_at = now() - interval '1 minute' WHERE run_id = %s",
                    (run_id,),
                )
                await runs_repo.sweep_expired_clarifications(conn)
                await conn.commit()

    latency_ms = (time.perf_counter() - t0) * 1000.0

    async with app_pool.connection() as conn:
        final_detail = await runs_repo.get_run_detail(conn, user_ctx, run_id, include_events=True)

    evidence_rows, ledger_rows, usage_rows, llm_cost_usd = await _fetch_run_tables(app_pool, run_id)
    events = list(final_detail.get("events") or [])
    det = compute_deterministic_metrics(
        case=case,
        mode=mode,
        preset=preset,
        repeat_idx=repeat_idx,
        run_detail=final_detail,
        evidence_rows=evidence_rows,
        ledger_rows=ledger_rows,
        llm_cost_usd=llm_cost_usd,
        asked_clarification=asked_clarification,
        clarification_options=clarification_options,
        latency_ms=latency_ms,
    )

    bundle = build_judge_bundle(
        case=case,
        mode=mode,
        repeat_idx=repeat_idx,
        run_detail=final_detail,
        evidence_rows=evidence_rows,
        asked_clarification=asked_clarification,
        clarification_options=clarification_options,
        events=events,
    )

    art_dir = run_artifact_dir(report_dir, case_id, mode, preset, repeat_idx)
    write_jsonl(art_dir / "events.jsonl", events)
    write_json(art_dir / "answer.json", final_detail.get("answer") or {})
    write_json(
        art_dir / "usage.json",
        {"total_cost_usd": llm_cost_usd, "rows": usage_rows},
    )
    write_json(art_dir / "ledger.json", {"budget": final_detail.get("budget"), "rows": ledger_rows})
    write_json(art_dir / "bundle.json", bundle)
    if live_wiki is not None:
        await live_wiki.aclose()
    return det


async def run_plan(
    plan_path: Path,
    *,
    db_url: str | None = None,
    record_override: bool | None = None,
) -> dict[str, Any]:
    plan = read_json(plan_path)
    target_db_url = (
        db_url
        or os.environ.get("EVAL_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or DEFAULT_EVAL_DB_URL
    )
    report_dir = Path(str(plan["report_dir"]))
    cassettes_dir = Path(str(plan["cassettes_dir"]))
    record = bool(plan["args"].get("record", False)) if record_override is None else record_override
    max_cost = float(plan["args"].get("max_cost", 5.00))

    cases_by_id = {str(c["id"]): c for c in plan.get("cases") or []}
    smoke_fixtures = build_smoke_fixtures()
    any_live = any(str(j.get("network_mode")) == "live" for j in plan.get("jobs") or [])
    # Live jobs use the operator's real config (env + WK_SECRETS_DIR); offline uses fixed fakes.
    settings = load_settings() if any_live else _make_settings()

    app_pool = create_app_pool(target_db_url, max_size=6, min_size=1)
    cp_pool = create_checkpointer_pool(target_db_url, max_size=6, min_size=1)
    await app_pool.open(wait=True)
    await cp_pool.open(wait=True)

    results: list[dict[str, Any]] = []
    spend_usd = 0.0
    try:
        for job in plan.get("jobs") or []:
            case = cases_by_id[str(job["case_id"])]
            det = await _execute_job(
                db_url=target_db_url,
                app_pool=app_pool,
                cp_pool=cp_pool,
                settings=settings,
                case=case,
                job=job,
                cassettes_dir=cassettes_dir,
                report_dir=report_dir,
                record=record,
                smoke_fixtures=smoke_fixtures,
            )
            results.append(det)
            spend_usd += float(det["m14_cost_usd"])
            if spend_usd > max_cost:
                msg = (
                    f"ABORT: Actual eval spend ${spend_usd:.4f} exceeded --max-cost ${max_cost:.2f}"
                )
                raise RuntimeError(msg)
    finally:
        await cp_pool.close()
        await app_pool.close()

    summary = {
        "label": plan.get("label"),
        "dataset_version": plan.get("dataset_version"),
        "rubric_version": plan.get("rubric_version"),
        "total_runs": len(results),
        "total_cost_usd": round(spend_usd, 6),
        "runs": results,
    }
    write_json(report_dir / "deterministic.json", summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    configure_windows_event_loop()
    parser = argparse.ArgumentParser(description="Execute an eval plan against Postgres.")
    parser.add_argument("--plan", required=True, help="Path to plan.json.")
    parser.add_argument("--db-url", default=None, help="Postgres connection URL.")
    parser.add_argument(
        "--record-smoke",
        action="store_true",
        help="Record smoke cassettes using scripted offline smoke fixtures.",
    )
    args = parser.parse_args(argv)
    summary = asyncio.run(
        run_plan(
            Path(args.plan),
            db_url=args.db_url,
            record_override=True if args.record_smoke else None,
        )
    )
    print(f"Completed {summary['total_runs']} eval runs (cost ${summary['total_cost_usd']:.4f}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
