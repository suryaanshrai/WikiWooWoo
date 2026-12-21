"""Ingestion when an owner dies, is cancelled or fails (NFR-2, NFR-4, D-51)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import psycopg
import pytest
import pytest_asyncio

from tests.integration.test_m2_wiki_ingest_retrieval import (
    DeterministicEmbeddingBackend,
    _clean_m2_tables,
    _seed_user_chat_run,
)
from wikiwoowoo.db.pools import create_app_pool
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.indexing.pipeline import IngestionPipeline, IngestOutcome
from wikiwoowoo.indexing.purge import purge_expired_articles
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.sources.extractor import extract_parsoid_html
from wikiwoowoo.sources.wikimedia import FetchResult, WikimediaError

pytestmark = pytest.mark.integration

PAGE_ID = 7001


class FakeWiki:
    """Stands in for Wikipedia: returns one small article, hangs, or fails."""

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.hang = False
        self.started = asyncio.Event()

    async def fetch_article(
        self, *, page_id: int, rev_id: int, title: str, canonical_url: str, **_: Any
    ) -> FetchResult:
        self.started.set()
        if self.hang:
            await asyncio.Event().wait()
        if self.error is not None:
            raise self.error
        html = (
            '<html><body><section data-mw-section-id="0"><p>Solar power is light.</p></section>'
            '<section data-mw-section-id="1"><h2 id="Use">Use</h2><p>Panels.</p></section>'
            "</body></html>"
        )
        article = extract_parsoid_html(
            html, page_id=page_id, rev_id=rev_id, title=title, canonical_url=canonical_url
        )
        return FetchResult(article=article, raw_html=html.encode())


class Env:
    def __init__(self, pool: Any, db_url: str) -> None:
        self.pool = pool
        self.wiki = FakeWiki()
        self.pipe = IngestionPipeline(
            pool=pool,
            wikimedia=self.wiki,  # type: ignore[arg-type]
            embeddings=EmbeddingClient(
                model_id="openai:text-embedding-3-small", backend=DeterministicEmbeddingBackend()
            ),
            db_url=db_url,
            wait_timeout_seconds=5.0,
            poll_interval_seconds=0.1,
        )

    async def ingest(self, run_id: UUID) -> IngestOutcome:
        return await self.pipe.ensure_article(
            run_id=run_id,
            page_id=PAGE_ID,
            rev_id=9001,
            title="Solar power",
            canonical_url="https://en.wikipedia.org/wiki/Solar_power",
        )


@pytest_asyncio.fixture
async def env(
    test_db_url: str, db_conn: psycopg.Connection[dict[str, object]]
) -> AsyncIterator[Env]:
    _clean_m2_tables(db_conn)
    async with create_app_pool(test_db_url, max_size=6) as pool:
        yield Env(pool, test_db_url)


@pytest.mark.asyncio
async def test_waiting_run_takes_over_when_the_owner_crashed(
    env: Env, db_conn: psycopg.Connection[dict[str, object]]
) -> None:
    _, _, dead_run = _seed_user_chat_run(db_conn)
    _, _, run_id = _seed_user_chat_run(db_conn)
    async with env.pool.connection() as conn:
        # Owner died: nobody renews this lease and nobody sends a notification.
        assert await collection_repo.try_claim_article(
            conn,
            page_id=PAGE_ID,
            title="Solar power",
            canonical_url="u",
            run_id=dead_run,
            lease_seconds=1,
        )
    outcome = await env.ingest(run_id)
    assert (outcome.status, outcome.reason) == ("added", None)
    assert outcome.waited is True


@pytest.mark.asyncio
async def test_cancelled_owner_hands_the_article_to_the_waiting_run(
    env: Env, db_conn: psycopg.Connection[dict[str, object]]
) -> None:
    _, _, run1 = _seed_user_chat_run(db_conn)
    _, _, run2 = _seed_user_chat_run(db_conn)
    env.wiki.hang = True
    owner = asyncio.create_task(env.ingest(run1))
    await env.wiki.started.wait()
    waiter = asyncio.create_task(env.ingest(run2))
    await asyncio.sleep(0.3)
    env.wiki.hang = False
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    start = time.monotonic()
    assert (await waiter).status == "added"
    assert time.monotonic() - start < 3.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "reason"),
    [(WikimediaError("timeout", "slow"), "timeout"), (RuntimeError("bug"), "upstream_error")],
)
async def test_failed_refetch_is_linked_to_the_run_and_old_text_is_still_purged(
    env: Env,
    db_conn: psycopg.Connection[dict[str, object]],
    error: Exception,
    reason: str,
) -> None:
    _, _, old_run = _seed_user_chat_run(db_conn, status="completed")
    _, _, run_id = _seed_user_chat_run(db_conn, status="completed")
    assert (await env.ingest(old_run)).status == "added"
    db_conn.execute("UPDATE articles SET expires_at = now() - interval '1 hour'")
    db_conn.execute("UPDATE chunks SET expires_at = now() - interval '1 hour'")

    env.wiki.error = error
    outcome = await env.ingest(run_id)
    assert (outcome.status, outcome.reason) == ("failed", reason)
    link = db_conn.execute(
        "SELECT relation, reason FROM run_articles WHERE run_id = %s", (run_id,)
    ).fetchone()
    assert link == {"relation": "failed", "reason": reason}

    # D-51: expired text goes after 7 days, also when the article could not be fetched again.
    assert await purge_expired_articles(env.pool) == 1
    left = db_conn.execute(
        "SELECT (SELECT count(*) FROM chunks) + (SELECT count(*) FROM article_sources) AS n"
    ).fetchone()
    assert left == {"n": 0}


@pytest.mark.asyncio
async def test_waiting_timeout_is_linked_to_the_run(
    env: Env, db_conn: psycopg.Connection[dict[str, object]]
) -> None:
    _, _, owner = _seed_user_chat_run(db_conn)
    _, _, run_id = _seed_user_chat_run(db_conn)
    async with env.pool.connection() as conn:
        assert await collection_repo.try_claim_article(
            conn, page_id=PAGE_ID, title="Solar power", canonical_url="u", run_id=owner
        )
    env.pipe._wait_timeout_seconds = 0.2
    outcome = await env.ingest(run_id)
    assert (outcome.status, outcome.reason) == ("failed", "waiting_timeout")
    link = db_conn.execute(
        "SELECT relation, reason FROM run_articles WHERE run_id = %s", (run_id,)
    ).fetchone()
    assert link == {"relation": "failed", "reason": "waiting_timeout"}


def test_deleting_sections_uses_an_index_on_chunks(
    test_db_url: str, db_conn: psycopg.Connection[dict[str, object]]
) -> None:
    """Without it every deleted section scans all chunks and the purge hits its 5 s timeout."""
    row = db_conn.execute(
        "SELECT 1 AS ok FROM pg_indexes WHERE tablename = 'chunks' AND indexdef LIKE %s",
        ("%(section_id)%",),
    ).fetchone()
    assert row is not None
