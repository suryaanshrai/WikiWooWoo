"""E2E backend: the real API, worker and research agent.

Only Wikipedia, the embeddings and the answers of the models are scripted.

Usage (from backend/): uv run python ../frontend/e2e/backend/serve.py [--dump-openapi PATH]
Uses database wikiwoowoo_e2e (dropped and recreated on start). No external services are called.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

import psycopg
import uvicorn
from langchain_core.exceptions import ModelAuthenticationError
from pydantic import SecretStr

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # for the evals package

from evals.fakes import (
    FakeWikimedia,
    ScriptedModel,
    cite_by_title,
    make_agent_settings,
    make_analysis,
    make_decision,
    make_page,
    make_runner,
    scripted_provider_gateway,
)
from wikiwoowoo.api.app import create_app
from wikiwoowoo.core.config import SecretsBundle, Settings
from wikiwoowoo.db.migrate import run_migrations
from wikiwoowoo.db.pools import (
    DatabasePools,
    configure_windows_event_loop,
    create_app_pool,
    create_checkpointer_pool,
)
from wikiwoowoo.worker.emails import EmailDispatcher
from wikiwoowoo.worker.overviews import OverviewWriter
from wikiwoowoo.worker.runner import RunExecutionContext, RunWorker

ADMIN = os.environ.get(
    "WK_E2E_ADMIN_URL", "postgresql://wk_dev:wk_dev_password@127.0.0.1:5432/wikiwoowoo"
)
DB = os.environ.get("WK_E2E_DB", "wikiwoowoo_e2e")
DB_URL = urlunparse(urlparse(ADMIN)._replace(path=f"/{DB}"))
PORT = int(os.environ.get("WK_E2E_API_PORT", "18080"))
PUBLIC = os.environ.get("WK_E2E_PUBLIC_URL", "http://localhost:5173")


def settings() -> Settings:
    sec = SecretsBundle(
        db_app_url=SecretStr(DB_URL),
        db_migrate_url=SecretStr(DB_URL),
        jwt_signing_key=SecretStr(secrets.token_urlsafe(32)),
        token_pepper=SecretStr(secrets.token_urlsafe(32)),
        selftest_key=SecretStr(secrets.token_urlsafe(16)),
    )
    return make_agent_settings(
        PUBLIC_BASE_URL=PUBLIC,
        SMTP_TLS_MODE="none",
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


TURING = make_page(
    1,
    "Alan Turing",
    "Turing was born in Maida Vale, London. He was an English mathematician. In 1936 he formalised "
    "the concept of the algorithm in On Computable Numbers.",
)
ENIGMA = make_page(
    2,
    "Enigma machine",
    "The Enigma machine is a cipher device. Alan Turing was an English mathematician who broke its "
    "codes. In 1936 he formalised the concept of the algorithm in On Computable Numbers.",
)
PICTURE = {
    "url": "https://upload.wikimedia.org/alan-turing.jpg", "width": 250, "height": 333,
    "page_url": "https://en.wikipedia.org/wiki/File:Alan_turing_header.jpg",
}


class PacedWikimedia(FakeWikimedia):
    """Takes its time, so that a browser can see a run while it is going on."""

    seconds = 1.5
    read_seconds = 0.0

    async def search(self, query: str, **kwargs: Any) -> Any:
        await asyncio.sleep(self.seconds)
        return await super().search(query, **kwargs)

    async def fetch_article(self, *, page_id: int, **kwargs: Any) -> Any:
        await asyncio.sleep(self.read_seconds)
        return await super().fetch_article(page_id=page_id, **kwargs)


def script_for(question: str) -> tuple[PacedWikimedia, ScriptedModel]:
    """Words in the question choose the scenario: 'slow', 'fail' or 'Enigma'."""
    hit, entry, article = ENIGMA if "Enigma" in question else TURING
    wiki = PacedWikimedia(
        search_candidates=[replace(hit, picture=PICTURE)],
        lookup_entries=[entry],
        articles={hit.page_id: article},
    )
    if "slow" in question.lower():
        wiki.seconds = wiki.read_seconds = 3
    answer = cite_by_title(
        ("Alan Turing was an English mathematician.", hit.title),
        ("He formalised the concept of the algorithm.", hit.title),
        gaps=[{"sub_question_id": "sq1", "kind": "no_evidence",
               "detail": "Alan Turing: no source covered his later life in detail."}],
        summary="Turing was a pioneering mathematician.",
        topics=["Alan Turing"],
    )
    model = ScriptedModel(
        analyze=make_analysis(first_query=hit.title, parts=[
            "When did Alan Turing publish On Computable Numbers?",
            "Where was Alan Turing born?",
            "Which machine did Alan Turing design at Bletchley Park?",
        ]),
        decide=[
            make_decision("search", query=hit.title),
            make_decision("fetch", page_ids=[hit.page_id]),
            make_decision("finish"),
        ],
        write=ModelAuthenticationError("scripted") if "fail" in question.lower() else answer,
    )
    return wiki, model


def overview() -> dict[str, Any]:
    def item(text: str, *questions: str) -> dict[str, Any]:
        return {"text": text, "questions": list(questions)}

    return {
        "findings": [item("Turing laid the ground for computer science.", "Q1")],
        "connections": [item("His theory and his work on codes belong together.", "Q1", "Q2")],
        "gaps": [item("His later life is not covered.", "Q1")],
        "next_questions": [item("What is the Turing test?", "Q1")],
    }


async def main() -> None:
    cfg = settings()
    reset_db()
    app = create_app(cfg)
    pool = create_app_pool(DB_URL, max_size=10, name="e2e-worker")
    cp_pool = create_checkpointer_pool(DB_URL, max_size=4, name="e2e-worker-cp")
    pools = DatabasePools(app_pool=pool, cp_pool=cp_pool)
    await pools.open()

    async def research(ctx: RunExecutionContext) -> None:
        wiki, model = script_for(str(ctx.run_row["question"]))
        env = {"app_pool": pool, "cp_pool": cp_pool, "db_url": DB_URL}
        gateway = scripted_provider_gateway(pool, model)
        await make_runner(env, wiki=wiki, gateway=gateway, settings=cfg)(ctx)

    worker = RunWorker(pool=pool, db_url=DB_URL, settings=cfg, executor=research,
                       heartbeat_file=None, poll_interval_seconds=0.5)
    emails = EmailDispatcher(pool=pool, settings=cfg, worker_id=worker.worker_id)
    gateway = scripted_provider_gateway(pool, ScriptedModel(overview=overview()))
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
