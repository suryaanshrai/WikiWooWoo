"""E2E backend: real API + RunWorker + EmailDispatcher with a fake research executor.

Usage (from backend/): uv run python ../frontend/e2e/backend/serve.py [--dump-openapi PATH]
Uses database wikiwoowoo_e2e (dropped and recreated on start). No external services are called.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

import psycopg
import uvicorn
from langchain_core.messages import AIMessage
from pgvector import HalfVector
from pydantic import SecretStr

from wikiwoowoo.agent.overview import OverviewOutput
from wikiwoowoo.api.app import create_app
from wikiwoowoo.core.config import SecretsBundle, Settings
from wikiwoowoo.db.migrate import run_migrations
from wikiwoowoo.db.pools import DatabasePools, configure_windows_event_loop, create_app_pool
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import run_endings, run_metadata
from wikiwoowoo.llm.gateway import ModelGateway
from wikiwoowoo.llm.presets import load_presets_config
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.worker.emails import EmailDispatcher
from wikiwoowoo.worker.overviews import OverviewWriter
from wikiwoowoo.worker.runner import RunExecutionContext, RunWorker

ADMIN = os.environ.get(
    "WK_E2E_ADMIN_URL", "postgresql://wk_dev:wk_dev_password@127.0.0.1:5432/wikiwoowoo"
)
DB = os.environ.get("WK_E2E_DB", "wikiwoowoo_e2e")
DB_URL = urlunparse(urlparse(ADMIN)._replace(path=f"/{DB}"))
PORT = int(os.environ.get("WK_E2E_API_PORT", "18080"))
CONFIG_DIR = Path(__file__).resolve().parents[3] / "config"
PUBLIC = os.environ.get("WK_E2E_PUBLIC_URL", "http://localhost:5173")


def settings() -> Settings:
    sec = SecretsBundle(
        db_app_url=SecretStr(DB_URL),
        db_migrate_url=SecretStr(DB_URL),
        jwt_signing_key=SecretStr(secrets.token_urlsafe(32)),
        token_pepper=SecretStr(secrets.token_urlsafe(32)),
        selftest_key=SecretStr(secrets.token_urlsafe(16)),
    )
    return Settings(
        PUBLIC_BASE_URL=PUBLIC,
        GLOBAL_DAILY_SPEND_CAP_USD=Decimal("10"),
        WIKIMEDIA_USER_AGENT_CONTACT="https://example.test e2e@example.test",
        SMTP_HOST="127.0.0.1",
        SMTP_PORT=1025,
        SMTP_FROM="noreply@example.test",
        SMTP_TLS_MODE="none",
        CAPTCHA_ENABLED=False,
        TAVILY_FALLBACK_ENABLED=False,
        LANGFUSE_ENABLED=False,
        REGISTER_PER_IP_HOUR=1000,
        REGISTER_GLOBAL_HOUR=10000,
        secrets=sec,
    )


def reset_db() -> None:
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (DB,),
        )
        c.execute(f"DROP DATABASE IF EXISTS {DB}")
        c.execute(f"CREATE DATABASE {DB} ENCODING 'UTF8' TEMPLATE template0")
    run_migrations(DB_URL)


async def fake_executor(ctx: RunExecutionContext) -> None:
    """Scripted run. Question keywords: 'slow' (paced), 'fail' (failed run), 'Enigma' (article).

    A question of more than 300 characters is split into parts, as the real graphs do.
    """
    q = str(ctx.run_row["question"])
    rid = ctx.run_id
    pace = 2.5 if "slow" in q.lower() else 0.25

    async def ev(key: str, typ: str, headline: str, payload: dict, vis: str = "headline",
                 phase: str | None = None) -> None:
        async with ctx.pool.connection() as conn:
            await events_repo.append_event(
                conn, rid, event_key=key, event_type=typ, visibility=vis,  # type: ignore[arg-type]
                phase=phase, headline=headline, payload=payload,
            )
            await conn.commit()
        await asyncio.sleep(pace)

    await ev("s1", "stage.started", "Searching Wikipedia", {"phase": "searching"}, phase="searching")
    await ev("s2", "search.completed", "Found 2 candidate articles",
             {"query": q[:60], "route": "wikipedia", "candidates": 2,
              "searches_used": 1, "searches_left": 2}, phase="searching")
    await ev("a1", "article.added", "Added article: Alan Turing",
             {"page_id": 1, "rev_id": 11, "title": "Alan Turing",
              "url": "https://en.wikipedia.org/wiki/Alan_Turing", "chunk_count": 12},
             phase="reading")
    if len(q) > 300:
        parts = ["When did Alan Turing publish On Computable Numbers?",
                 "Where was Alan Turing born?",
                 "Which machine did Alan Turing design at Bletchley Park?"]
        await ev("p1", "question.split", f"Split into {len(parts)} parts", {"parts": parts})
        for n, part in enumerate(parts):
            await ev(f"r{n}", "retrieval.completed", "",
                     {"query": part, "k": 8, "returned": 8}, vis="detail")
    if "fail" in q.lower():
        async with ctx.pool.connection() as conn:
            await run_endings.fail_run(
                conn, run_id=rid, end_reason="internal_error",
                error_payload={"code": "fake_failure", "message": "Scripted failure."},
                worker_id=ctx.worker_id, browser_ack_seconds=ctx.settings.BROWSER_ACK_SECONDS,
            )
            await conn.commit()
        return
    await ev("w1", "stage.started", "Writing answer", {"phase": "writing"}, phase="writing")
    answer = {
        "interpretation": "The life and work of Alan Turing",
        "assumptions": [], "other_interpretations": [],
        "sections": [{"heading": "Overview", "claims": [
            {"sub_question_id": "sq1", "text": "Alan Turing was an English mathematician.",
             "material": True, "is_key": True, "evidence_labels": ["E1"]},
            {"sub_question_id": "sq1", "text": "He formalised the concept of the algorithm.",
             "material": True, "is_key": False, "evidence_labels": ["E1"]}]}],
        "gaps": [{"sub_question_id": "sq2", "kind": "no_evidence",
                  "detail": "No source covered his later life in detail."}],
        "summary": "Turing was a pioneering mathematician.", "topics": ["Alan Turing"],
    }
    claims = [
        {"claim_no": 1, "sub_question_id": None, "text": c["text"], "is_key": c["is_key"],
         "support": None, "citation_nos": [1]}
        for c in answer["sections"][0]["claims"]
    ]
    page_id, title = (2, "Enigma machine") if "Enigma" in q else (1, "Alan Turing")
    cits = [{
        "citation_no": 1, "page_id": page_id, "rev_id": 11, "title": title,
        "url": f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}#Early_life",
        "permalink": "https://en.wikipedia.org/w/index.php?title=Alan_Turing&oldid=11",
        "section_path": ["Early life"],
        "passage_text": "Turing was born in Maida Vale, London. He was an English mathematician.",
        "evidence_label": "E1"}]
    async with ctx.pool.connection() as conn:
        await collection_repo.try_claim_article(
            conn, page_id=1, title="Alan Turing", run_id=rid,
            canonical_url="https://en.wikipedia.org/wiki/Alan_Turing",
        )
        await collection_repo.save_picture(conn, page_id=1, picture={
            "url": "https://upload.wikimedia.org/alan-turing.jpg", "width": 250, "height": 333,
            "page_url": "https://en.wikipedia.org/wiki/File:Alan_turing_header.jpg"})
        ok = await run_endings.complete_run(
            conn, run_id=rid, end_reason="gaps_reported", answer_payload=answer,
            claims=claims, citations=cits, worker_id=ctx.worker_id,
            browser_ack_seconds=ctx.settings.BROWSER_ACK_SECONDS,
        )
        await run_metadata.save_topics(
            conn, run_id=rid, user_id=ctx.run_row["user_id"], topics=answer["topics"]
        )
        # All answers have the same content, so questions with different articles are related.
        await conn.execute(
            "UPDATE answers SET embedding = %s WHERE run_id = %s", (HalfVector([0.1] * 1536), rid)
        )
        await conn.commit()
    assert ok


class FakeOverviewModel:
    """Answers every request for an overview with the same text about the first two questions."""

    def with_structured_output(self, *_args: Any, **_kwargs: Any) -> FakeOverviewModel:
        return self

    async def ainvoke(self, _messages: Any) -> dict[str, Any]:
        await asyncio.sleep(1)
        def item(text: str, *questions: str) -> dict[str, Any]:
            return {"text": text, "questions": list(questions)}

        parsed = OverviewOutput.model_validate({
            "findings": [item("Turing laid the ground for computer science.", "Q1")],
            "connections": [item("His theory and his work on codes belong together.", "Q1", "Q2")],
            "gaps": [item("His later life is not covered.", "Q1")],
            "next_questions": [item("What is the Turing test?", "Q1")],
        })
        usage = {"input_tokens": 900, "output_tokens": 120, "total_tokens": 1020}
        raw = AIMessage(content="{}", usage_metadata=usage)
        return {"raw": raw, "parsed": parsed, "parsing_error": None}


async def main() -> None:
    cfg = settings()
    reset_db()
    app = create_app(cfg)
    pool = create_app_pool(DB_URL, max_size=10, name="e2e-worker")
    pools = DatabasePools(app_pool=pool)
    await pools.open()
    worker = RunWorker(pool=pool, db_url=DB_URL, settings=cfg, executor=fake_executor,
                       heartbeat_file=None, poll_interval_seconds=0.5)
    emails = EmailDispatcher(pool=pool, settings=cfg, worker_id=worker.worker_id)
    gateway = ModelGateway(
        presets=load_presets_config(CONFIG_DIR / "model-presets.yaml"),
        pricing=load_pricing_config(CONFIG_DIR / "pricing.yaml"),
        model_builder=lambda *_args, **_kwargs: FakeOverviewModel(),
    )
    overviews = OverviewWriter(pool=pool, gateway=gateway, global_daily_cap_usd=Decimal("10"),
                               poll_interval_seconds=0.5)
    worker.start()
    emails.start()
    overviews.start()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    try:
        await server.serve()
    finally:
        await overviews.stop()
        await emails.stop()
        await worker.drain(timeout_seconds=5.0)
        await pools.close()


if __name__ == "__main__":
    configure_windows_event_loop()
    if "--dump-openapi" in sys.argv:
        path = sys.argv[sys.argv.index("--dump-openapi") + 1]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(create_app(settings()).openapi(), f, indent=1)
    else:
        asyncio.run(main())
