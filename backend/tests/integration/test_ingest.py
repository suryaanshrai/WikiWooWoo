"""Downloading and indexing articles: limits, sharing between runs, failures and expiry."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
import pytest_asyncio
import respx
from typer.testing import CliRunner

from tests.integration.ingest_helpers import KeywordEmbeddingBackend, clean_collection, seed_run
from wikiwoowoo.cli.main import app as cli_app
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.pools import create_app_pool
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.indexing.pipeline import IngestionPipeline, IngestOutcome
from wikiwoowoo.indexing.purge import purge_expired_articles
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.retrieval.snapshots import EvidenceSnapshotter, load_run_evidence
from wikiwoowoo.retrieval.strategies import build_retriever
from wikiwoowoo.sources.extractor import extract_parsoid_html
from wikiwoowoo.sources.limiter import WikiLimiter, release_permit, try_acquire_permit_and_token
from wikiwoowoo.sources.tavily import TAVILY_SEARCH_URL, TavilySearchClient, reserve_tavily_credit
from wikiwoowoo.sources.wikimedia import (
    REST_REVISION_HTML_TMPL,
    FetchResult,
    WikimediaClient,
    WikimediaError,
)

pytestmark = pytest.mark.integration


@respx.mock
async def test_wikipedia_permits_are_shared_and_a_long_wait_uses_tavily(
    test_db_url: str,
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    clean_collection(db_conn)
    pool = create_app_pool(test_db_url, max_size=6)
    await pool.open(wait=True)
    try:
        # Verify at most 3 concurrent wiki_permits can be held
        held: list[tuple[int, str]] = []
        async with pool.connection() as conn:
            for i in range(3):
                slot, _ = await try_acquire_permit_and_token(conn, holder=f"h{i}", lease_seconds=60)
                assert slot is not None
                held.append((slot, f"h{i}"))
            extra_slot, _ = await try_acquire_permit_and_token(conn, holder="h3", lease_seconds=60)
            assert extra_slot is None
            await conn.commit()

        # Setup Tavily fallback (>5s wait)
        respx.post(TAVILY_SEARCH_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://en.wikipedia.org/wiki/Solar_energy",
                            "content": "Solar energy is radiant light.",
                        },
                        {
                            "url": "https://en.wikipedia.org/wiki/Talk:Solar_energy",
                            "content": "Ignored talk page",
                        },
                    ]
                },
            )
        )
        waiting_events: list[float] = []
        fallback_events: list[float] = []

        async def on_waiting(waited: float) -> None:
            waiting_events.append(waited)

        async def on_fallback(waited: float) -> None:
            fallback_events.append(waited)

        async def credit_check() -> bool:
            async with pool.connection() as c:
                allowed = await reserve_tavily_credit(c, daily_cap=500)
                await c.commit()
                return allowed

        limiter = WikiLimiter(pool, db_url=test_db_url, waiting_event_threshold=2.0)
        async with httpx.AsyncClient() as http_client:
            tavily = TavilySearchClient(api_key="fake-key", http_client=http_client)
            wiki = WikimediaClient(
                user_agent_contact="https://example.com; test@example.com",
                limiter=limiter,
                http_client=http_client,
                tavily_client=tavily,
                tavily_credit_check=credit_check,
                tavily_fallback_wait_seconds=5.0,
            )
            res = await wiki.search(
                "solar energy",
                on_waiting=on_waiting,
                on_tavily_fallback=on_fallback,
            )

        assert res.route == "tavily_fallback"
        assert len(res.candidates) == 1
        assert res.candidates[0].title == "Solar energy"
        assert res.candidates[0].page_id is None  # D-79 C-7: resolved at fetch time
        assert len(waiting_events) == 1 and waiting_events[0] >= 2.0
        assert len(fallback_events) == 1 and fallback_events[0] >= 5.0

        # Release permits
        async with pool.connection() as conn:
            for slot, holder in held:
                await release_permit(conn, slot=slot, holder=holder)
            await conn.commit()

        # Verify blocked_until blocks acquisition globally
        await limiter.record_backoff(30.0)
        async with pool.connection() as conn:
            blocked_slot, hint = await try_acquire_permit_and_token(conn, holder="after-429")
            assert blocked_slot is None
            assert hint > 0.0
            await conn.commit()
    finally:
        await pool.close()


@respx.mock
async def test_concurrent_runs_download_an_article_once(
    test_db_url: str,
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    clean_collection(db_conn)
    _, _, run1 = seed_run(db_conn)
    _, _, run2 = seed_run(db_conn)

    fetch_count = 0
    html = (
        '<html><head><meta property="mw:pageId" content="7001"/></head>'
        '<body><section data-mw-section-id="0"><p>Solar power converts sunlight.</p></section>'
        '<section data-mw-section-id="1"><h2 id="Panels">Panels</h2>'
        "<p>Photovoltaic panels generate DC electricity.</p></section></body></html>"
    )

    async def slow_handler(request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        await asyncio.sleep(0.25)
        return httpx.Response(200, headers={"content-revision-id": "9001"}, text=html)

    respx.get(REST_REVISION_HTML_TMPL.format(rev_id=9001)).mock(side_effect=slow_handler)

    pool = create_app_pool(test_db_url, max_size=8)
    await pool.open(wait=True)
    try:
        emb = EmbeddingClient(
            model_id="openai:text-embedding-3-small",
            backend=KeywordEmbeddingBackend(),
        )
        async with httpx.AsyncClient() as http_client:
            wiki = WikimediaClient(
                user_agent_contact="https://example.com; test@example.com",
                http_client=http_client,
            )
            pipe = IngestionPipeline(
                pool=pool,
                wikimedia=wiki,
                embeddings=emb,
                db_url=test_db_url,
                wait_timeout_seconds=10.0,
                poll_interval_seconds=0.5,
            )
            waiting_pages: list[int] = []

            async def on_waiting(pid: int) -> None:
                waiting_pages.append(pid)

            r1, r2 = await asyncio.gather(
                pipe.ensure_article(
                    run_id=run1,
                    page_id=7001,
                    rev_id=9001,
                    title="Solar power",
                    canonical_url="https://en.wikipedia.org/wiki/Solar_power",
                    on_waiting=on_waiting,
                ),
                pipe.ensure_article(
                    run_id=run2,
                    page_id=7001,
                    rev_id=9001,
                    title="Solar power",
                    canonical_url="https://en.wikipedia.org/wiki/Solar_power",
                    on_waiting=on_waiting,
                ),
            )

        assert fetch_count == 1
        statuses = sorted([r1.status, r2.status])
        assert statuses == ["added", "reused"]
        added = r1 if r1.status == "added" else r2
        reused = r2 if r1.status == "added" else r1
        assert added.budget_consumed is True
        assert reused.budget_consumed is False
        assert reused.waited is True
        assert waiting_pages == [7001]

        # Verify DB rows
        relations = db_conn.execute(
            "SELECT run_id, relation FROM run_articles WHERE page_id = 7001 ORDER BY relation"
        ).fetchall()
        assert [r["relation"] for r in relations] == ["added", "reused"]
        src_row = db_conn.execute(
            "SELECT raw_bytes FROM article_sources WHERE page_id = 7001"
        ).fetchone()
        assert src_row is not None and int(str(src_row["raw_bytes"])) > 0
    finally:
        await pool.close()


async def test_article_finishing_between_reads_is_reused(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner may finish right after the waiter's first read; the waiter must not retry."""
    row = SimpleNamespace(status="fetching", last_error=None)
    reads = 0

    def after_read() -> None:
        nonlocal reads
        reads += 1
        row.status = "ready"

    async def status(*_a: Any, **_k: Any) -> Any:
        seen = SimpleNamespace(status=row.status, last_error=None)
        after_read()
        return seen

    async def reusable(*_a: Any, **_k: Any) -> Any:
        found = row if row.status == "ready" else None
        after_read()
        return found

    monkeypatch.setattr(collection_repo, "get_article_status", status)
    monkeypatch.setattr(collection_repo, "get_reusable_article", reusable)
    pool = create_app_pool(test_db_url, max_size=2)
    await pool.open(wait=True)
    try:
        pipe = IngestionPipeline(
            pool=pool,
            wikimedia=None,  # type: ignore[arg-type]
            embeddings=None,  # type: ignore[arg-type]
            wait_timeout_seconds=2.0,
            poll_interval_seconds=0.05,
        )
        result, _ = await pipe._wait_for_owner(page_id=1, run_id=new_uuid7())
        assert result == "reused"
        assert reads == 2
    finally:
        await pool.close()


@respx.mock
async def test_expired_articles_are_hidden_and_purged_but_evidence_stays(
    test_db_url: str,
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    clean_collection(db_conn)
    _, _, active_run = seed_run(db_conn, status="running")
    _, _, done_run = seed_run(db_conn, status="completed")

    pages = {
        8001: (
            9101,
            "Solar arrays",
            '<html><head><meta property="mw:pageId" content="8001"/></head>'
            '<body><section data-mw-section-id="0"><p>Solar arrays capture sunlight.</p></section>'
            '<section data-mw-section-id="1"><h2 id="Efficiency">Efficiency</h2>'
            "<p>Solar efficiency improves every decade.</p></section></body></html>",
        ),
        8002: (
            9102,
            "Quantum dots",
            '<html><head><meta property="mw:pageId" content="8002"/></head>'
            '<body><section data-mw-section-id="0">'
            "<p>Quantum dots are nanocrystals.</p></section></body></html>",
        ),
        8003: (
            9103,
            "Expired topic",
            '<html><head><meta property="mw:pageId" content="8003"/></head>'
            '<body><section data-mw-section-id="0">'
            "<p>Expired topic text about solar cells.</p></section></body></html>",
        ),
    }
    for _pid, (rid, _, html) in pages.items():
        respx.get(REST_REVISION_HTML_TMPL.format(rev_id=rid)).mock(
            return_value=httpx.Response(200, headers={"content-revision-id": str(rid)}, text=html)
        )

    pool = create_app_pool(test_db_url, max_size=6)
    await pool.open(wait=True)
    try:
        emb = EmbeddingClient(
            model_id="openai:text-embedding-3-small",
            backend=KeywordEmbeddingBackend(),
        )
        async with httpx.AsyncClient() as http_client:
            wiki = WikimediaClient(
                user_agent_contact="https://example.com; test@example.com",
                http_client=http_client,
            )
            pipe = IngestionPipeline(pool=pool, wikimedia=wiki, embeddings=emb, db_url=test_db_url)
            for pid, (rid, title, _) in pages.items():
                outcome = await pipe.ensure_article(
                    run_id=done_run if pid != 8001 else active_run,
                    page_id=pid,
                    rev_id=rid,
                    title=title,
                    canonical_url=f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}",
                )
                assert outcome.status == "added"

        # Expire both 8001 (linked to active_run) and 8003 (only linked to completed run)
        db_conn.execute(
            "UPDATE articles SET expires_at = now() - interval '1 hour' "
            "WHERE page_id IN (8001, 8003)"
        )
        db_conn.execute(
            "UPDATE chunks SET expires_at = now() - interval '1 hour' WHERE page_id IN (8001, 8003)"
        )

        # Hard filter: expired articles invisible to reuse and R3/R1/R2 retrieval BEFORE purge
        async with pool.connection() as conn:
            assert await collection_repo.get_reusable_article(conn, page_id=8003) is None
            r3 = build_retriever("R3", emb)
            hits = await r3.retrieve(conn, "solar", k=10)
            assert all(h.page_id not in (8001, 8003) for h in hits)
            r1_hits = await build_retriever("R1", emb).retrieve(conn, "quantum", k=10)
            assert [h.page_id for h in r1_hits] == [8002]
            r2_hits = await build_retriever("R2", emb).retrieve(conn, "expired", k=10)
            assert r2_hits == []
            await conn.commit()

        # Snapshot 8002 into run_evidence twice (dedupe check)
        snapshotter = EvidenceSnapshotter()
        async with pool.connection() as conn:
            r3 = build_retriever("R3", emb)
            q_hits = await r3.retrieve(conn, "quantum", k=5)
            assert len(q_hits) >= 1
            ev1 = await snapshotter.snapshot(conn, run_id=done_run, chunks=q_hits, query="quantum")
            ev2 = await snapshotter.snapshot(
                conn, run_id=done_run, chunks=q_hits, query="quantum 2"
            )
            await conn.commit()
        assert [e.label for e in ev1] == ["E1"]
        assert [e.label for e in ev2] == ["E1"]  # Deduplicated by chunk_id

        # Nightly purge: 8003 purged (slim tombstone kept), 8001 survives (active_run!)
        purged = await purge_expired_articles(pool, batch_size=100)
        assert purged == 1
        row_8003 = db_conn.execute(
            "SELECT status, chunk_count, purged_at FROM articles WHERE page_id = 8003"
        ).fetchone()
        assert row_8003 is not None
        assert row_8003["status"] == "purged"
        assert row_8003["chunk_count"] == 0
        assert row_8003["purged_at"] is not None
        chunk_count_8003 = db_conn.execute(
            "SELECT count(*) AS c FROM chunks WHERE page_id = 8003"
        ).fetchone()
        assert chunk_count_8003 is not None and chunk_count_8003["c"] == 0

        row_8001 = db_conn.execute("SELECT status FROM articles WHERE page_id = 8001").fetchone()
        assert row_8001 is not None and row_8001["status"] == "ready"

        # Single-article purge refuses 8001 (active run), succeeds on 8002 (completed run)
        def purge(page_id: int) -> str:
            command = ["article", "purge", str(page_id), "--yes", "--db-url", test_db_url]
            return CliRunner().invoke(cli_app, command).output

        assert "active run" in purge(8001)
        assert "Purged article" in purge(8002)
        assert "not found" in purge(999999)

        # run_evidence survives purge of 8002 completely intact
        async with pool.connection() as conn:
            loaded = await load_run_evidence(conn, run_id=done_run, limit=16)
            await conn.commit()
        assert len(loaded) == 1
        assert loaded[0].label == "E1"
        assert loaded[0].page_id == 8002
        assert "nanocrystals" in loaded[0].text
    finally:
        await pool.close()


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


class IngestEnv:
    def __init__(self, pool: Any, db_url: str) -> None:
        self.pool = pool
        self.wiki = FakeWiki()
        self.pipe = IngestionPipeline(
            pool=pool,
            wikimedia=self.wiki,  # type: ignore[arg-type]
            embeddings=EmbeddingClient(
                model_id="openai:text-embedding-3-small", backend=KeywordEmbeddingBackend()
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
async def ingest_env(
    test_db_url: str, db_conn: psycopg.Connection[dict[str, object]]
) -> AsyncIterator[IngestEnv]:
    clean_collection(db_conn)
    async with create_app_pool(test_db_url, max_size=6) as pool:
        yield IngestEnv(pool, test_db_url)


async def test_waiting_run_takes_over_when_the_owner_crashed(
    ingest_env: IngestEnv, db_conn: psycopg.Connection[dict[str, object]]
) -> None:
    _, _, dead_run = seed_run(db_conn)
    _, _, run_id = seed_run(db_conn)
    async with ingest_env.pool.connection() as conn:
        # Owner died: nobody renews this lease and nobody sends a notification.
        assert await collection_repo.try_claim_article(
            conn,
            page_id=PAGE_ID,
            title="Solar power",
            canonical_url="u",
            run_id=dead_run,
            lease_seconds=1,
        )
    outcome = await ingest_env.ingest(run_id)
    assert (outcome.status, outcome.reason) == ("added", None)
    assert outcome.waited is True


async def test_cancelled_owner_hands_the_article_to_the_waiting_run(
    ingest_env: IngestEnv, db_conn: psycopg.Connection[dict[str, object]]
) -> None:
    _, _, run1 = seed_run(db_conn)
    _, _, run2 = seed_run(db_conn)
    ingest_env.wiki.hang = True
    owner = asyncio.create_task(ingest_env.ingest(run1))
    await ingest_env.wiki.started.wait()
    waiter = asyncio.create_task(ingest_env.ingest(run2))
    await asyncio.sleep(0.3)
    ingest_env.wiki.hang = False
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    start = time.monotonic()
    assert (await waiter).status == "added"
    assert time.monotonic() - start < 3.0


@pytest.mark.parametrize(
    ("error", "reason"),
    [(WikimediaError("timeout", "slow"), "timeout"), (RuntimeError("bug"), "upstream_error")],
)
async def test_failed_refetch_is_linked_to_the_run_and_old_text_is_still_purged(
    ingest_env: IngestEnv,
    db_conn: psycopg.Connection[dict[str, object]],
    error: Exception,
    reason: str,
) -> None:
    _, _, old_run = seed_run(db_conn, status="completed")
    _, _, run_id = seed_run(db_conn, status="completed")
    assert (await ingest_env.ingest(old_run)).status == "added"
    db_conn.execute("UPDATE articles SET expires_at = now() - interval '1 hour'")
    db_conn.execute("UPDATE chunks SET expires_at = now() - interval '1 hour'")

    ingest_env.wiki.error = error
    outcome = await ingest_env.ingest(run_id)
    assert (outcome.status, outcome.reason) == ("failed", reason)
    link = db_conn.execute(
        "SELECT relation, reason FROM run_articles WHERE run_id = %s", (run_id,)
    ).fetchone()
    assert link == {"relation": "failed", "reason": reason}

    # D-51: expired text goes after 7 days, also when the article could not be fetched again.
    assert await purge_expired_articles(ingest_env.pool) == 1
    left = db_conn.execute(
        "SELECT (SELECT count(*) FROM chunks) + (SELECT count(*) FROM article_sources) AS n"
    ).fetchone()
    assert left == {"n": 0}


async def test_waiting_timeout_is_linked_to_the_run(
    ingest_env: IngestEnv, db_conn: psycopg.Connection[dict[str, object]]
) -> None:
    _, _, owner = seed_run(db_conn)
    _, _, run_id = seed_run(db_conn)
    async with ingest_env.pool.connection() as conn:
        assert await collection_repo.try_claim_article(
            conn, page_id=PAGE_ID, title="Solar power", canonical_url="u", run_id=owner
        )
    ingest_env.pipe._wait_timeout_seconds = 0.2
    outcome = await ingest_env.ingest(run_id)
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
