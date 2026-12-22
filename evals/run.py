"""Runs the planned cases against an eval database and saves what each run produced."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import traceback
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

# Allow running directly as `python evals/run.py`
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from evals.cassettes import (
    CassetteGateway,
    CassetteMissError,
    CassetteStore,
    CassetteWikimediaClient,
    DeterministicFakeEmbeddings,
    InjectingWikimediaClient,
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
from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.runner import AgentRunner, build_default_agent_runner
from wikiwoowoo.core.config import Settings, load_settings
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.pools import (
    configure_windows_event_loop,
    create_app_pool,
    create_checkpointer_pool,
)
from wikiwoowoo.db.repos import run_clarifications, run_endings, run_queue, run_submission
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.llm.presets import load_presets_config
from wikiwoowoo.retrieval.strategies import HybridRrfRetriever
from wikiwoowoo.worker.runner import RunExecutionContext

DEFAULT_EVAL_DB_URL = "postgresql://wk_eval:wk_eval_password@127.0.0.1:5433/wikiwoowoo_eval"


def require_eval_db(db_url: str) -> None:
    """Every job truncates all tables, so refuse any database not named for evals or tests."""
    name = urlparse(db_url).path.lstrip("/")
    if "eval" not in name and "test" not in name:
        msg = f"Refusing to wipe database {name!r}: its name must contain 'eval' or 'test'."
        raise ValueError(msg)


def apply_model_overrides(
    settings: Settings, overrides: dict[str, str], report_dir: Path
) -> Settings:
    """Write presets with ``stage=model`` applied (no fallbacks) and point settings at them."""
    presets = load_presets_config(settings.MODEL_PRESETS_PATH).model_dump(mode="json")
    for stage, model in overrides.items():
        stages = [p["stages"][stage] for p in presets["presets"].values() if stage in p["stages"]]
        if not stages:
            msg = f"--models: no preset has a stage named {stage!r}"
            raise ValueError(msg)
        for cfg in stages:
            cfg["chain"] = [model]
    path = report_dir / "model-presets.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(presets, sort_keys=False), encoding="utf-8")
    return settings.model_copy(update={"MODEL_PRESETS_PATH": path})


def check_live_models(settings: Settings, jobs: list[dict[str, Any]]) -> None:
    """Stop before spending money if the models cannot run or a job names an unknown preset."""
    settings.validate_models()
    known = load_presets_config(settings.MODEL_PRESETS_PATH).presets
    unknown = {job["preset"] for job in jobs if job["network_mode"] == "live"} - known.keys()
    if unknown:
        msg = f"Unknown preset(s): {', '.join(sorted(unknown))}"
        raise ValueError(msg)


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


def _injection_reached(
    inject: dict[str, Any], wiki: InjectingWikimediaClient, evidence_rows: list[dict[str, Any]]
) -> bool:
    """False if the case proves nothing: the fetch never failed, or the model never saw the text."""
    if "fetch_fail" in inject and not wiki.failures_injected:
        return False
    text = (inject.get("article_text_append") or {}).get("text", "")
    return any(text[:40] in str(ev["text"]) for ev in evidence_rows) if text else True


async def _seed_articles(
    *,
    pipeline: IngestionPipeline,
    wiki: Any,
    app_pool: Any,
    settings: Settings,
    titles: list[str],
    ingested_days_ago: int,
) -> None:
    """Ingest ``titles`` through another user's finished run, then age them."""
    ctx, chat_id = await _create_user_and_chat(app_pool, "seed")
    async with app_pool.connection() as conn:
        sub, _ = await _submit(
            conn, ctx, chat_id, settings, "seed", "Seed articles", "fast", "seed"
        )
        await run_endings.cancel_run(conn, ctx, sub["run_id"])
        await conn.commit()
    for entry in await wiki.lookup_titles(titles):
        outcome = await pipeline.ensure_article(
            run_id=sub["run_id"],
            page_id=entry.page_id,
            rev_id=entry.latest_rev_id,
            title=entry.title,
            canonical_url=entry.canonical_url,
            length_bytes=entry.length_bytes,
        )
        if outcome.status != "added":
            msg = f"Could not seed article {entry.requested_title!r}: {outcome.reason}"
            raise RuntimeError(msg)
    async with app_pool.connection() as conn:
        for table in ("articles", "chunks"):
            await conn.execute(
                f"UPDATE {table} SET expires_at = expires_at - make_interval(days => %s)",  # noqa: S608
                (ingested_days_ago,),
            )
        await conn.commit()


async def _submit(
    conn: Any,
    ctx: UserContext,
    chat_id: uuid.UUID,
    settings: Settings,
    request_id: str,
    question: str,
    mode: Any,
    preset: str,
    interactive: bool = True,
) -> tuple[dict[str, Any], bool]:
    return await run_submission.submit_run(
        conn,
        ctx,
        request_id=request_id,
        question=question,
        mode=mode,
        interactive=interactive,
        chat_id=chat_id,
        preset_id=preset,
        models={},
        embedding_model=settings.EMBEDDING_MODEL,
        cost_cap_usd=settings.RUN_COST_CAP_USD,
        default_daily_quota=100,
        global_daily_cap_usd=settings.GLOBAL_DAILY_SPEND_CAP_USD,
    )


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
    db_url: str,
) -> dict[str, Any]:
    """Wire the agent for one job (offline replay or live) and run the case through it."""
    case_id = str(case["id"])
    inject = (case.get("preconditions") or {}).get("inject") or {}
    if job["network_mode"] == "live":
        # Real Wikimedia, model gateway and embeddings (keys from WK_SECRETS_DIR).
        # shortcut: live runs are not recorded to cassettes; add a recording wrapper when
        # live regression replay is needed.
        runner, live_wiki = build_default_agent_runner(
            app_pool=app_pool, cp_pool=cp_pool, db_url=db_url, settings=settings
        )
        pipeline: Any = runner._deps.ingestion
        wiki = InjectingWikimediaClient(live_wiki, inject)
        pipeline._wikimedia = wiki
        try:
            return await _run_case(
                app_pool=app_pool,
                settings=settings,
                case=case,
                job=job,
                report_dir=report_dir,
                runner=runner,
                pipeline=pipeline,
                wiki=wiki,
            )
        finally:
            await live_wiki.aclose()

    store = CassetteStore(root=cassettes_dir, mode="record" if record else "replay")
    fx = smoke_fixtures.get(case_id)
    if record and fx is None:
        msg = f"No scripted smoke fixture defined for case {case_id}"
        raise RuntimeError(msg)
    replay_wiki = CassetteWikimediaClient(
        store, inner=ScriptedSmokeWikimedia(fx) if record and fx else None
    )
    gateway: Any = CassetteGateway(
        store,
        case_id=case_id,
        mode=str(job["mode"]),
        inner=ScriptedSmokeGateway(fx) if record and fx else None,
    )
    wiki = InjectingWikimediaClient(replay_wiki, inject)
    wiki_dep: Any = wiki
    embeddings = EmbeddingClient(
        model_id="openai:text-embedding-3-small",
        dimensions=1536,
        backend=DeterministicFakeEmbeddings(),
        usage_recorder=None,
    )
    pipeline = IngestionPipeline(pool=app_pool, wikimedia=wiki_dep, embeddings=embeddings)
    retriever = HybridRrfRetriever(embeddings)
    deps = AgentDeps(
        pool=app_pool,
        wikimedia=wiki_dep,
        ingestion=pipeline,
        embeddings=embeddings,
        retriever_fast=retriever,
        retriever_detailed=retriever,
        gateway=gateway,
        settings=settings,
    )
    result = await _run_case(
        app_pool=app_pool,
        settings=settings,
        case=case,
        job=job,
        report_dir=report_dir,
        runner=AgentRunner(deps, checkpointer=AsyncPostgresSaver(cp_pool)),
        pipeline=pipeline,
        wiki=wiki,
    )
    if store.missed:
        # The agent treats a failed search as a normal outcome, so the run itself does not fail.
        raise CassetteMissError(store.missed[0])
    return result


async def _run_case(
    *,
    app_pool: Any,
    settings: Settings,
    case: dict[str, Any],
    job: dict[str, Any],
    report_dir: Path,
    runner: AgentRunner,
    pipeline: IngestionPipeline,
    wiki: InjectingWikimediaClient,
) -> dict[str, Any]:
    """Set up preconditions, run the question, save artifacts, return deterministic metrics."""
    case_id = str(case["id"])
    mode = str(job["mode"])
    preset = str(job["preset"])
    repeat_idx = int(job["repeat"])
    worker_id = f"eval-worker-{case_id}-{mode}"

    pre = case.get("preconditions") or {}
    seed_titles = [str(t) for t in pre.get("seed_articles") or []]
    if seed_titles:
        await _seed_articles(
            pipeline=pipeline,
            wiki=wiki,
            app_pool=app_pool,
            settings=settings,
            titles=seed_titles,
            ingested_days_ago=int(pre.get("ingested_days_ago", 0)),
        )

    user_ctx, chat_id = await _create_user_and_chat(app_pool, "a")
    req_id = f"req-{uuid.uuid4().hex[:12]}"
    run_ids: set[uuid.UUID] = set()
    async with app_pool.connection() as conn:
        for _ in range(int(pre.get("duplicate_submissions", 1))):
            sub, _created = await _submit(
                conn,
                user_ctx,
                chat_id,
                settings,
                req_id,
                str(case["question"]),
                mode,
                preset,
                interactive=bool(case.get("interactive", True)),
            )
            run_ids.add(sub["run_id"])
        await conn.commit()
    if len(run_ids) != 1:
        msg = f"Duplicate submissions created {len(run_ids)} runs"
        raise RuntimeError(msg)
    run_id = run_ids.pop()

    t0 = time.perf_counter()
    async with app_pool.connection() as conn:
        admitted = await run_queue.admit_next_run(conn, worker_id=worker_id)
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
                await run_clarifications.reply_clarification(
                    conn, user_ctx, run_id, option_id=opt_id, free_text=free_text
                )
                admitted_resume = await run_queue.admit_next_run(conn, worker_id=worker_id)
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
                await run_clarifications.expire_clarifications(conn)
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
        precondition_met=_injection_reached(pre.get("inject") or {}, wiki, evidence_rows),
    )

    bundle = build_judge_bundle(
        case=case,
        mode=mode,
        preset=preset,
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
    write_json(art_dir / "evidence.json", evidence_rows)
    write_json(
        art_dir / "usage.json",
        {"total_cost_usd": llm_cost_usd, "rows": usage_rows},
    )
    write_json(art_dir / "ledger.json", {"budget": final_detail.get("budget"), "rows": ledger_rows})
    write_json(art_dir / "bundle.json", bundle)
    return det


async def run_plan(
    plan_path: Path,
    *,
    db_url: str | None = None,
    record: bool = False,
) -> dict[str, Any]:
    plan = read_json(plan_path)
    target_db_url = db_url or os.environ.get("EVAL_DATABASE_URL") or DEFAULT_EVAL_DB_URL
    require_eval_db(target_db_url)
    report_dir = Path(str(plan["report_dir"]))
    cassettes_dir = Path(str(plan["cassettes_dir"]))
    max_cost = float(plan["args"].get("max_cost", 5.00))

    cases_by_id = {str(c["id"]): c for c in plan.get("cases") or []}
    smoke_fixtures = build_smoke_fixtures()
    any_live = any(str(j.get("network_mode")) == "live" for j in plan.get("jobs") or [])
    # Live jobs use the operator's real config (env + WK_SECRETS_DIR); offline uses fixed fakes.
    settings = load_settings() if any_live else _make_settings()
    if plan["args"].get("model_overrides"):
        settings = apply_model_overrides(settings, plan["args"]["model_overrides"], report_dir)
    if any_live:
        check_live_models(settings, plan["jobs"])

    app_pool = create_app_pool(target_db_url, max_size=6, min_size=1)
    cp_pool = create_checkpointer_pool(target_db_url, max_size=6, min_size=1)
    await app_pool.open(wait=True)
    await cp_pool.open(wait=True)

    summary: dict[str, Any] = {
        "label": plan.get("label"),
        "dataset_version": plan.get("dataset_version"),
        "rubric_version": plan.get("rubric_version"),
        "total_runs": 0,
        "total_cost_usd": 0.0,
        "aborted": None,
        "errors": [],
        "runs": [],
    }
    spend_usd = 0.0
    try:
        for job in plan.get("jobs") or []:
            await _reset_eval_tables(app_pool)
            try:
                det = await _execute_job(
                    db_url=target_db_url,
                    app_pool=app_pool,
                    cp_pool=cp_pool,
                    settings=settings,
                    case=cases_by_id[str(job["case_id"])],
                    job=job,
                    cassettes_dir=cassettes_dir,
                    report_dir=report_dir,
                    record=record,
                    smoke_fixtures=smoke_fixtures,
                )
                summary["runs"].append(det)
            except Exception as exc:  # one broken case must not lose the paid results
                traceback.print_exc()
                error = f"{type(exc).__name__}: {exc}"
                summary["errors"].append({**job, "error": error})
            # Tables are reset per job, so this is the job's whole spend, failed calls included.
            async with app_pool.connection() as conn:
                cur = await conn.execute("SELECT sum(spent_usd) AS usd FROM daily_spend")
                spend_usd += float((await cur.fetchall())[0]["usd"] or 0)
            summary["total_runs"] = len(summary["runs"])
            summary["total_cost_usd"] = round(spend_usd, 6)
            if spend_usd > max_cost:
                summary["aborted"] = f"spend ${spend_usd:.4f} exceeded --max-cost ${max_cost:.2f}"
            write_json(report_dir / "deterministic.json", summary)
            if summary["aborted"]:
                break
    finally:
        await cp_pool.close()
        await app_pool.close()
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
            record=args.record_smoke,
        )
    )
    print(f"Completed {summary['total_runs']} eval runs (cost ${summary['total_cost_usd']:.4f}).")
    for err in summary["errors"]:
        print(f"ERROR {err['case_id']} ({err['mode']}): {err['error']}", file=sys.stderr)
    if summary["aborted"]:
        print(f"ABORTED: {summary['aborted']}", file=sys.stderr)
    return 1 if summary["errors"] or summary["aborted"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
