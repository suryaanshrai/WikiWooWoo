"""Integration tests for M2 against Postgres 16 + pgvector."""

from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
import respx

from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.pools import create_app_pool
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.indexing.purge import purge_article, purge_expired_articles
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.retrieval.snapshots import EvidenceSnapshotter, load_run_evidence
from wikiwoowoo.retrieval.strategies import build_retriever
from wikiwoowoo.sources.limiter import WikiLimiter, release_permit, try_acquire_permit_and_token
from wikiwoowoo.sources.tavily import TAVILY_SEARCH_URL, TavilySearchClient, reserve_tavily_credit
from wikiwoowoo.sources.wikimedia import REST_REVISION_HTML_TMPL, WikimediaClient

pytestmark = pytest.mark.integration


def _make_vec(seed: int, dims: int = 1536) -> list[float]:
    raw = [0.0] * dims
    raw[seed % dims] = 1.0
    raw[(seed + 1) % dims] = 0.25
    norm = math.sqrt(sum(x * x for x in raw))
    return [x / norm for x in raw]


class DeterministicEmbeddingBackend:
    """Offline embedding backend mapping keywords to orthogonal-ish unit vectors."""

    async def aembed_documents(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            low = t.lower()
            if "solar" in low:
                out.append(_make_vec(1))
            elif "quantum" in low:
                out.append(_make_vec(20))
            elif "expired" in low:
                out.append(_make_vec(40))
            else:
                out.append(_make_vec(80))
        return out

    async def aembed_query(self, text: str, **kwargs: Any) -> list[float]:
        return (await self.aembed_documents([text]))[0]


def _seed_user_chat_run(
    conn: psycopg.Connection[dict[str, object]],
    *,
    status: str = "running",
) -> tuple[UUID, UUID, UUID]:
    user_id = new_uuid7()
    chat_id = new_uuid7()
    run_id = new_uuid7()
    email = f"m2-{user_id}@example.com"
    conn.execute(
        """
        INSERT INTO users (id, email, email_verified_at, password_hash, status)
        VALUES (%s, %s, now(), 'hash', 'active')
        """,
        (user_id, email),
    )
    conn.execute(
        "INSERT INTO chats (id, user_id, title) VALUES (%s, %s, 'M2 Test')",
        (chat_id, user_id),
    )
    lease_owner = "worker-test" if status == "running" else None
    lease_sql = "now() + interval '60 seconds'" if status == "running" else "NULL"
    conn.execute(
        f"""
        INSERT INTO runs (
            id, user_id, chat_id, chat_ordinal, request_id, request_fingerprint,
            submitted_via, question, mode, preset_id, models, embedding_model,
            interactive, flow_version, status, queue_ts, lease_owner, lease_expires_at,
            cost_cap_usd
        )
        VALUES (
            %s, %s, %s, 1, %s, '\\x01'::bytea,
            'session', 'test question', 'fast', 'fast-v1', '{{}}'::jsonb,
            'openai:text-embedding-3-small', true, 1, %s, now(), %s, {lease_sql}, 0.50
        )
        """,  # noqa: S608
        (run_id, user_id, chat_id, f"req-{run_id}", status, lease_owner),
    )
    return user_id, chat_id, run_id


def _clean_m2_tables(conn: psycopg.Connection[dict[str, object]]) -> None:
    conn.execute(
        "TRUNCATE TABLE run_evidence, run_articles, chunks, sections, article_sources, "
        "articles, rate_counters, runs, chats, users CASCADE"
    )
    conn.execute(
        "UPDATE wiki_permits SET holder = NULL, run_id = NULL, acquired_at = NULL, "
        "lease_expires_at = NULL"
    )
    conn.execute(
        "UPDATE wiki_limiter SET tokens = 10, capacity = 10, refill_per_sec = 2.5, "
        "updated_at = now(), blocked_until = NULL WHERE id = 1"
    )


@pytest.mark.asyncio
@respx.mock
async def test_wiki_permits_and_tavily_fallback_after_5s(
    test_db_url: str,
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    _clean_m2_tables(db_conn)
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


@pytest.mark.asyncio
@respx.mock
async def test_claim_row_dedupe_concurrent_runs(
    test_db_url: str,
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    _clean_m2_tables(db_conn)
    _, _, run1 = _seed_user_chat_run(db_conn)
    _, _, run2 = _seed_user_chat_run(db_conn)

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
            backend=DeterministicEmbeddingBackend(),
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


@pytest.mark.asyncio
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
        result, _ = await pipe._wait_for_owner(
            page_id=1, run_id=new_uuid7(), title="T", canonical_url="u"
        )
        assert result == "reused"
        assert reads == 2
    finally:
        await pool.close()


@pytest.mark.asyncio
@respx.mock
async def test_ttl_filter_purge_active_run_survival_and_run_evidence(
    test_db_url: str,
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    _clean_m2_tables(db_conn)
    _, _, active_run = _seed_user_chat_run(db_conn, status="running")
    _, _, done_run = _seed_user_chat_run(db_conn, status="completed")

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
            backend=DeterministicEmbeddingBackend(),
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
        assert await purge_article(pool, 8001) == "active_run"
        assert await purge_article(pool, 8002) == "purged"
        assert await purge_article(pool, 999999) == "not_found"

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


@pytest.mark.asyncio
@respx.mock
async def test_r4_neighbors_and_r5_rerank_and_verified_anchor_url(
    test_db_url: str,
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    _clean_m2_tables(db_conn)
    _, _, run_id = _seed_user_chat_run(db_conn, status="running")

    # Build a section with multiple chunks so R4 neighbour expansion finds ordinal-1/+1
    para = " ".join(
        f"Sentence {i} describes solar photovoltaic cell efficiency and silicon wafers."
        for i in range(1, 90)
    )
    html = (
        '<html><head><meta property="mw:pageId" content="8500"/></head>'
        '<body><section data-mw-section-id="1"><h2 id="Silicon_cells">Silicon cells</h2>'
        f"<p>{para}</p></section></body></html>"
    )
    respx.get(REST_REVISION_HTML_TMPL.format(rev_id=9500)).mock(
        return_value=httpx.Response(200, headers={"content-revision-id": "9500"}, text=html)
    )

    pool = create_app_pool(test_db_url, max_size=4)
    await pool.open(wait=True)
    try:
        emb = EmbeddingClient(
            model_id="openai:text-embedding-3-small",
            backend=DeterministicEmbeddingBackend(),
        )
        async with httpx.AsyncClient() as http_client:
            wiki = WikimediaClient(
                user_agent_contact="https://example.com; test@example.com",
                http_client=http_client,
            )
            pipe = IngestionPipeline(pool=pool, wikimedia=wiki, embeddings=emb, db_url=test_db_url)
            res = await pipe.ensure_article(
                run_id=run_id,
                page_id=8500,
                rev_id=9500,
                title="Photovoltaics",
                canonical_url="https://en.wikipedia.org/wiki/Photovoltaics",
            )
            assert res.status == "added"
            assert res.chunk_count >= 2

        async with pool.connection() as conn:
            r4_hits = await build_retriever("R4", emb).retrieve(conn, "solar", k=1)
            assert len(r4_hits) >= 2  # Expanded neighbour in same section

            async def reverse_rerank(q: str, cands: list[Any], k: int) -> list[Any]:
                return list(reversed(cands))[:k]

            r5_hits = await build_retriever("R5", emb, rerank_fn=reverse_rerank).retrieve(
                conn, "solar", k=1
            )
            assert len(r5_hits) == 1

            ev = await EvidenceSnapshotter().snapshot(
                conn, run_id=run_id, chunks=r4_hits, query="solar"
            )
            await conn.commit()

        assert ev[0].url == "https://en.wikipedia.org/wiki/Photovoltaics#Silicon_cells"
    finally:
        await pool.close()
