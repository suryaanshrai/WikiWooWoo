"""M5 integration tests against Postgres 16 + pgvector + AsyncPostgresSaver."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from wikiwoowoo.agent.runner import AgentRunner
from wikiwoowoo.agent.tools import AgentDeps, exec_fetch_article
from wikiwoowoo.core.config import Settings
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.pools import create_app_pool, create_checkpointer_pool
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.indexing.purge import purge_article
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.llm.gateway import GatewayResult
from wikiwoowoo.llm.usage import TokenUsage
from wikiwoowoo.retrieval.strategies import HybridRrfRetriever
from wikiwoowoo.sources.extractor import ExtractedArticle, ExtractedSection
from wikiwoowoo.sources.wikimedia import FetchResult, LookupEntry, SearchCandidate, SearchResult
from wikiwoowoo.worker.runner import RunExecutionContext

pytestmark = pytest.mark.asyncio


class _DeterministicBackend:
    def __init__(self, dims: int = 1536) -> None:
        self._dims = dims

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self._dims
        seed = sum(ord(c) for c in text) % self._dims
        v[seed] = 1.0
        v[(seed + 1) % self._dims] = 0.25
        return v

    async def aembed_documents(
        self, texts: list[str], *_args: Any, **_kwargs: Any
    ) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    async def aembed_query(self, text: str, *_args: Any, **_kwargs: Any) -> list[float]:
        return self._vec(text)


class _FakeWikimedia:
    def __init__(
        self,
        *,
        search_candidates: list[SearchCandidate] | None = None,
        lookup_entries: list[LookupEntry] | None = None,
        articles: dict[int, ExtractedArticle] | None = None,
        fail_page_ids: set[int] | None = None,
    ) -> None:
        self.search_calls: list[str] = []
        self.lookup_calls: list[list[str]] = []
        self.fetch_calls: list[int] = []
        self._candidates = search_candidates or []
        self._lookup_entries = lookup_entries or []
        self._articles = articles or {}
        self._fail_page_ids = fail_page_ids or set()

    async def search(self, query: str, **_kwargs: Any) -> SearchResult:
        self.search_calls.append(query)
        return SearchResult(
            query=query,
            route="action",
            candidates=tuple(self._candidates),
            total_hits=len(self._candidates),
        )

    async def lookup_titles(self, titles: list[str], **_kwargs: Any) -> list[LookupEntry]:
        self.lookup_calls.append(list(titles))
        return list(self._lookup_entries)

    async def fetch_article(self, *, page_id: int, **_kwargs: Any) -> FetchResult:
        self.fetch_calls.append(page_id)
        if page_id in self._fail_page_ids:
            from wikiwoowoo.sources.wikimedia import WikimediaError

            raise WikimediaError("upstream_error", f"Simulated failure for {page_id}")
        art = self._articles[page_id]
        return FetchResult(article=art, raw_html=b"<html></html>", raw_bytes=13)


class _FakeGateway:
    def __init__(self, handler: Callable[[str, str, list[Any]], Any]) -> None:
        self._handler = handler
        self.calls: list[tuple[str, str]] = []

    async def invoke_structured(
        self,
        *,
        stage: str,
        schema: type[Any],
        messages: list[Any],
        call_key: str = "call-0",
        **_kwargs: Any,
    ) -> GatewayResult[Any]:
        self.calls.append((stage, call_key))
        obj = self._handler(stage, call_key, messages)
        if isinstance(obj, Exception):
            raise obj
        parsed = obj if isinstance(obj, schema) else schema.model_validate(obj)
        return GatewayResult(
            parsed=parsed,
            model_spec="openai:gpt-fake",
            provider="openai",
            model_name="gpt-fake",
            fallback_from=None,
            tokens=TokenUsage(input_tokens=10, output_tokens=10),
            cost_usd=Decimal("0.000100"),
            pricing_version="test",
            latency_ms=5,
            attempts=1,
        )


def _sample_article(page_id: int, title: str, rev_id: int, text: str) -> ExtractedArticle:
    import hashlib

    url = f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}"
    return ExtractedArticle(
        page_id=page_id,
        title=title,
        canonical_url=url,
        rev_id=rev_id,
        extraction_source="parsoid",
        extractor_version="test-v1",
        content_sha256=hashlib.sha256(text.encode("utf-8")).digest(),
        sections=(
            ExtractedSection(
                section_id=1,
                path=(title, "History"),
                level=2,
                anchor="History",
                anchor_verified=True,
                text=text,
            ),
        ),
        hatnotes=(),
        truncated=False,
    )


def _make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "PUBLIC_BASE_URL": "http://localhost:8080",
        "GLOBAL_DAILY_SPEND_CAP_USD": Decimal("10.00"),
        "WIKIMEDIA_USER_AGENT_CONTACT": "test@example.com",
        "SMTP_HOST": "127.0.0.1",
        "SMTP_PORT": 1025,
        "SMTP_FROM": "noreply@example.com",
        "RUN_COST_CAP_USD": Decimal("0.50"),
        "FAST_CLARIFY_POSITION": "before_search",
        "FAST_VALIDATOR_ENABLED": True,
        "FAST_LIGHT_JUDGE_ENABLED": True,
    }
    base.update(overrides)
    return Settings(**base)


@pytest_asyncio.fixture
async def m5_env(test_db_url: str) -> AsyncIterator[dict[str, Any]]:
    app_pool = create_app_pool(test_db_url, max_size=8, min_size=1)
    cp_pool = create_checkpointer_pool(test_db_url, max_size=8, min_size=1)
    await app_pool.open(wait=True)
    await cp_pool.open(wait=True)
    try:
        async with app_pool.connection() as conn:
            await conn.execute(
                """
                TRUNCATE TABLE
                    run_topics, topics, citations, answer_claims, answers,
                    run_evidence, run_articles, sub_questions, clarifications,
                    run_events, budget_ledger, llm_usage, outbound_emails,
                    notifications, runs, chats, personal_tokens, auth_sessions,
                    email_verifications, password_resets, users,
                    chunks, sections, article_sources, articles,
                    rate_counters, daily_spend, checkpoint_writes,
                    checkpoint_blobs, checkpoints
                CASCADE
                """
            )
            await conn.commit()

        user_id = new_uuid7()
        async with app_pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO users (id, email, password_hash, status, email_verified_at)
                VALUES (%s, %s, 'hash', 'active', now())
                """,
                (user_id, f"u-{user_id}@example.com"),
            )
            await conn.commit()

        ctx = UserContext(
            user_id=user_id,
            auth_via="session",
            scopes=frozenset({"runs:read", "runs:write", "chats:read", "chats:write"}),
        )
        yield {"app_pool": app_pool, "cp_pool": cp_pool, "db_url": test_db_url, "ctx": ctx}
    finally:
        await cp_pool.close()
        await app_pool.close()


async def _submit_and_admit(
    app_pool: Any,
    ctx: UserContext,
    *,
    question: str,
    mode: str,
    interactive: bool = True,
    worker_id: str = "w-test",
) -> dict[str, Any]:
    async with app_pool.connection() as conn:
        sub, _ = await runs_repo.submit_run(
            conn,
            ctx,
            request_id=f"req-{uuid.uuid4().hex[:12]}",
            question=question,
            mode=mode,  # type: ignore[arg-type]
            interactive=interactive,
            chat_id=None,
            preset_id=f"{mode}-p6-v1",
            models={},
            embedding_model="openai:text-embedding-3-small",
            cost_cap_usd=Decimal("0.50"),
            default_daily_quota=20,
            global_daily_cap_usd=Decimal("10.00"),
        )
        admitted = await runs_repo.admit_next_run(
            conn, worker_id=worker_id, global_max_active_runs=10, per_user_max_active_runs=5
        )
        await conn.commit()
    assert admitted is not None
    assert admitted["id"] == sub["run_id"]
    return admitted


def _make_runner(
    env: dict[str, Any],
    *,
    wiki: _FakeWikimedia,
    gateway: _FakeGateway,
    settings: Settings | None = None,
) -> AgentRunner:
    cfg = settings or _make_settings()
    embeddings = EmbeddingClient(backend=_DeterministicBackend(1536))
    ingestion = IngestionPipeline(
        pool=env["app_pool"],
        wikimedia=wiki,  # type: ignore[arg-type]
        embeddings=embeddings,
        db_url=env["db_url"],
    )
    retriever = HybridRrfRetriever(embeddings)
    cp = AsyncPostgresSaver(env["cp_pool"])
    deps = AgentDeps(
        pool=env["app_pool"],
        wikimedia=wiki,  # type: ignore[arg-type]
        ingestion=ingestion,
        embeddings=embeddings,
        retriever_fast=retriever,
        retriever_detailed=retriever,
        gateway=gateway,  # type: ignore[arg-type]
        settings=cfg,
        checkpointer=cp,
    )
    return AgentRunner(deps, checkpointer=cp)


def _exec_ctx(
    env: dict[str, Any], run_row: dict[str, Any], worker_id: str = "w-test"
) -> RunExecutionContext:
    import asyncio

    return RunExecutionContext(
        run_id=run_row["id"],
        worker_id=worker_id,
        run_row=run_row,
        pool=env["app_pool"],
        settings=_make_settings(),
        cancel_event=asyncio.Event(),
    )


async def test_fast_graph_happy_path_and_post_purge_survival(m5_env: dict[str, Any]) -> None:
    wiki = _FakeWikimedia(
        search_candidates=[
            SearchCandidate(
                rank=1,
                page_id=101,
                title="Python",
                description="Programming language",
                overview="Python is a high-level programming language created in 1991.",
                is_disambiguation=False,
                latest_rev_id=5001,
                length_bytes=4000,
                url="https://en.wikipedia.org/wiki/Python",
            )
        ],
        articles={
            101: _sample_article(
                101, "Python", 5001, "Python was created in 1991 by Guido van Rossum."
            )
        },
    )

    def handler(stage: str, call_key: str, _msgs: list[Any]) -> Any:
        if stage == "analyze":
            return {
                "question_type": "simple",
                "ambiguity_suspected": False,
                "subject_term": "Python",
                "candidate_titles": [],
                "first_query": "Python programming language",
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        if stage == "write":
            return {
                "interpretation": "",
                "assumptions": [],
                "other_interpretations": [],
                "sections": [
                    {
                        "heading": "Origin",
                        "claims": [
                            {
                                "sub_question_id": "",
                                "text": "Python was created in 1991 by Guido van Rossum.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            }
                        ],
                    }
                ],
                "gaps": [],
                "summary": "Python was created in 1991. Guido van Rossum designed it.",
                "topics": ["Python", "Programming Languages"],
            }
        if stage == "judge":
            return {
                "verdict": "pass",
                "claim_judgments": [{"claim_no": 1, "verdict": "supported", "note": "ok"}],
                "sub_question_coverage": [],
                "missing_aspects": [],
                "suggested_queries": [],
                "summary": "Grounded.",
            }
        raise AssertionError(f"Unexpected call {stage}/{call_key}")

    runner = _make_runner(m5_env, wiki=wiki, gateway=_FakeGateway(handler))
    run_row = await _submit_and_admit(
        m5_env["app_pool"], m5_env["ctx"], question="Who created Python?", mode="fast"
    )
    await runner(_exec_ctx(m5_env, run_row))

    async with m5_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, m5_env["ctx"], run_row["id"])
        assert detail["status"] == "completed"
        assert detail["end_reason"] == "answered"
        assert detail["answer"] is not None
        assert len(detail["answer"]["citations"]) == 1
        assert "oldid=5001" in detail["answer"]["citations"][0]["permalink"]
        assert "#History" in detail["answer"]["citations"][0]["url"]

        tcur = await conn.execute(
            "SELECT count(*)::int AS cnt FROM run_topics WHERE run_id = %s",
            (run_row["id"],),
        )
        assert (await tcur.fetchone())["cnt"] == 2

        # Phase 0 post-purge survival: purge article 101 from shared collection.
        await purge_article(m5_env["app_pool"], 101)

        # Answer, citations, topics, and run_evidence MUST survive intact.
        detail_after = await runs_repo.get_run_detail(conn, m5_env["ctx"], run_row["id"])
        assert detail_after["answer"]["citations"][0]["passage_text"] != ""
        ecur = await conn.execute(
            "SELECT count(*)::int AS cnt FROM run_evidence WHERE run_id = %s",
            (run_row["id"],),
        )
        assert (await ecur.fetchone())["cnt"] == 1
        art_status = await collection_repo.get_article_status(conn, 101)
        assert art_status is not None and art_status.status == "purged"


async def test_detailed_judge_at_most_one_revision_loop_and_rewrite(m5_env: dict[str, Any]) -> None:
    wiki = _FakeWikimedia(
        search_candidates=[
            SearchCandidate(
                rank=1,
                page_id=201,
                title="Rust",
                description="Systems language",
                overview="Rust was started by Graydon Hoare in 2006.",
                is_disambiguation=False,
                latest_rev_id=6001,
                length_bytes=4000,
                url="https://en.wikipedia.org/wiki/Rust",
            )
        ],
        articles={
            201: _sample_article(
                201, "Rust", 6001, "Rust began as a personal project by Graydon Hoare in 2006."
            )
        },
    )
    decide_count = 0
    judge_count = 0
    rewrite_count = 0

    def handler(stage: str, call_key: str, _msgs: list[Any]) -> Any:
        nonlocal decide_count, judge_count, rewrite_count
        if stage == "analyze":
            return {
                "question_type": "simple",
                "ambiguity_suspected": False,
                "subject_term": "Rust",
                "candidate_titles": [],
                "first_query": "Rust language",
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        if stage == "decompose":
            return {
                "sub_questions": [
                    {"sq_id": "sq1", "text": "Who created Rust?", "queries": ["Rust"]}
                ]
            }
        if stage == "decide":
            decide_count += 1
            if decide_count == 1:
                return {
                    "action": "search",
                    "unit_id": "s1",
                    "query": "Rust language",
                    "page_ids": [],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "find rust",
                }
            if decide_count == 2:
                return {
                    "action": "fetch",
                    "unit_id": "",
                    "query": "",
                    "page_ids": [201],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "read rust",
                }
            return {
                "action": "finish",
                "unit_id": "",
                "query": "",
                "page_ids": [],
                "k": 0,
                "coverage": [{"sq_id": "sq1", "status": "covered"}],
                "note": "done",
                "reason": "enough",
            }
        if stage == "write":
            return {
                "interpretation": "",
                "assumptions": [],
                "other_interpretations": [],
                "sections": [
                    {
                        "heading": "Rust",
                        "claims": [
                            {
                                "sub_question_id": "sq1",
                                "text": "Rust began in 2006 by Graydon Hoare.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            },
                            {
                                "sub_question_id": "sq1",
                                "text": "Rust was written in 1995.",
                                "material": True,
                                "is_key": False,
                                "evidence_labels": ["E1"],
                            },
                        ],
                    }
                ],
                "gaps": [],
                "summary": "Rust began in 2006. Graydon Hoare started it.",
                "topics": ["Rust"],
            }
        if stage == "judge":
            judge_count += 1
            # ALWAYS return revise + missing coverage -> graph MUST loop at most once!
            return {
                "verdict": "revise",
                "claim_judgments": [
                    {"claim_no": 1, "verdict": "supported", "note": "ok"},
                    {"claim_no": 2, "verdict": "unsupported", "note": "wrong year"},
                ],
                "sub_question_coverage": [{"sq_id": "sq1", "status": "partial"}],
                "missing_aspects": ["Need version history"],
                "suggested_queries": ["Rust version history"],
                "summary": "Needs revision.",
            }
        if stage == "rewrite":
            rewrite_count += 1
            return {
                "interpretation": "",
                "assumptions": [],
                "other_interpretations": [],
                "sections": [
                    {
                        "heading": "Rust",
                        "claims": [
                            {
                                "sub_question_id": "sq1",
                                "text": "Rust began in 2006 by Graydon Hoare.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            }
                        ],
                    }
                ],
                "gaps": [
                    {
                        "sub_question_id": "sq1",
                        "kind": "unverified_claim",
                        "detail": "Removed unsupported 1995 claim.",
                    }
                ],
                "summary": "Rust began in 2006. One claim was removed.",
                "topics": ["Rust"],
            }
        raise AssertionError(f"Unexpected call {stage}/{call_key}")

    runner = _make_runner(m5_env, wiki=wiki, gateway=_FakeGateway(handler))
    run_row = await _submit_and_admit(
        m5_env["app_pool"], m5_env["ctx"], question="Tell me about Rust", mode="detailed"
    )
    await runner(_exec_ctx(m5_env, run_row))

    assert judge_count == 2  # initial + 1 post-revision pass
    assert rewrite_count == 1
    async with m5_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, m5_env["ctx"], run_row["id"])
        assert detail["status"] == "completed_with_gaps"
        assert detail["sub_questions"][0]["coverage"] == "partial"


async def test_clarify_pause_resume_and_deploy_fallback(m5_env: dict[str, Any]) -> None:
    wiki = _FakeWikimedia(
        lookup_entries=[
            LookupEntry(
                requested_title="Mercury (planet)",
                page_id=301,
                title="Mercury (planet)",
                canonical_url="https://en.wikipedia.org/wiki/Mercury_(planet)",
                latest_rev_id=7001,
                length_bytes=3000,
                description="Smallest planet",
                overview="Mercury is the first planet from the Sun.",
            ),
            LookupEntry(
                requested_title="Mercury (element)",
                page_id=302,
                title="Mercury (element)",
                canonical_url="https://en.wikipedia.org/wiki/Mercury_(element)",
                latest_rev_id=7002,
                length_bytes=3000,
                description="Chemical element",
                overview="Mercury is a chemical element with symbol Hg.",
            ),
        ],
        search_candidates=[
            SearchCandidate(
                rank=1,
                page_id=301,
                title="Mercury (planet)",
                description="Smallest planet",
                overview="Mercury is the first planet from the Sun.",
                is_disambiguation=False,
                latest_rev_id=7001,
                length_bytes=3000,
                url="https://en.wikipedia.org/wiki/Mercury_(planet)",
            )
        ],
        articles={
            301: _sample_article(
                301, "Mercury (planet)", 7001, "Mercury is the closest planet to the Sun."
            )
        },
    )

    seen_interps: list[str] = []

    def handler(stage: str, call_key: str, msgs: list[Any]) -> Any:
        if stage == "analyze" and call_key == "analyze:init":
            return {
                "question_type": "ambiguous_candidate",
                "ambiguity_suspected": True,
                "subject_term": "Mercury",
                "candidate_titles": ["Mercury (planet)", "Mercury (element)"],
                "first_query": "Mercury",
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        if stage == "analyze" and call_key == "analyze:score":
            return {
                "context_resolves_it": False,
                "interpretations": [
                    {
                        "option_id": "planet",
                        "label": "Mercury (planet)",
                        "description": "Planet",
                        "page_id": 301,
                        "likelihood": 0.45,
                    },
                    {
                        "option_id": "element",
                        "label": "Mercury (element)",
                        "description": "Element",
                        "page_id": 302,
                        "likelihood": 0.40,
                    },
                ],
            }
        if stage == "decompose":
            seen_interps.append(str(msgs[1].content))
            return {
                "sub_questions": [
                    {"sq_id": "sq1", "text": "About Mercury planet", "queries": ["Mercury planet"]}
                ]
            }
        if stage == "decide":
            if call_key == "decide:0":
                return {
                    "action": "search",
                    "unit_id": "s1",
                    "query": "Mercury planet",
                    "page_ids": [],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "s",
                }
            if call_key == "decide:1":
                return {
                    "action": "fetch",
                    "unit_id": "",
                    "query": "",
                    "page_ids": [301],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "f",
                }
            return {
                "action": "finish",
                "unit_id": "",
                "query": "",
                "page_ids": [],
                "k": 0,
                "coverage": [{"sq_id": "sq1", "status": "covered"}],
                "note": "",
                "reason": "done",
            }
        if stage == "write":
            return {
                "interpretation": "Mercury (planet)",
                "assumptions": [],
                "other_interpretations": [],
                "sections": [
                    {
                        "heading": "Overview",
                        "claims": [
                            {
                                "sub_question_id": "sq1",
                                "text": "Mercury is the closest planet to the Sun.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            }
                        ],
                    }
                ],
                "gaps": [],
                "summary": "Mercury is the closest planet to the Sun. It is the smallest planet.",
                "topics": ["Mercury"],
            }
        if stage == "judge":
            return {
                "verdict": "pass",
                "claim_judgments": [{"claim_no": 1, "verdict": "supported", "note": "ok"}],
                "sub_question_coverage": [{"sq_id": "sq1", "status": "covered"}],
                "missing_aspects": [],
                "suggested_queries": [],
                "summary": "ok",
            }
        raise AssertionError(f"Unexpected {stage}/{call_key}")

    runner = _make_runner(m5_env, wiki=wiki, gateway=_FakeGateway(handler))

    # 1. Normal pause & resume
    r1 = await _submit_and_admit(
        m5_env["app_pool"],
        m5_env["ctx"],
        question="Tell me about Mercury",
        mode="detailed",
        interactive=True,
    )
    await runner(_exec_ctx(m5_env, r1))
    assert wiki.search_calls == []  # D-35: zero searches before clarification!

    async with m5_env["app_pool"].connection() as conn:
        d1 = await runs_repo.get_run_detail(conn, m5_env["ctx"], r1["id"])
        assert d1["status"] == "awaiting_clarification"
        await runs_repo.reply_clarification(conn, m5_env["ctx"], r1["id"], option_id="planet")
        r1_resumed = await runs_repo.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert r1_resumed is not None and r1_resumed["previous_queued_reason"] == "resume_clarification"
    await runner(_exec_ctx(m5_env, r1_resumed))
    async with m5_env["app_pool"].connection() as conn:
        d1_done = await runs_repo.get_run_detail(conn, m5_env["ctx"], r1["id"])
        assert d1_done["status"] == "completed"
        assert d1_done["answer"]["interpretation"] == "Mercury (planet)"

    # 2. Deploy-incompatible checkpoint fallback (corrupt/missing checkpoint)
    r2 = await _submit_and_admit(
        m5_env["app_pool"],
        m5_env["ctx"],
        question="Explain Mercury",
        mode="detailed",
        interactive=True,
    )
    await runner(_exec_ctx(m5_env, r2))
    async with m5_env["app_pool"].connection() as conn:
        # Simulate incompatible deploy by wiping checkpoint thread before resume.
        await runs_repo.delete_checkpoint_thread(conn, r2["id"])
        await runs_repo.reply_clarification(conn, m5_env["ctx"], r2["id"], option_id="planet")
        r2_resumed = await runs_repo.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert r2_resumed is not None
    await runner(_exec_ctx(m5_env, r2_resumed))
    async with m5_env["app_pool"].connection() as conn:
        d2_done = await runs_repo.get_run_detail(conn, m5_env["ctx"], r2["id"])
        assert d2_done["status"] == "completed"
        assert d2_done["answer"]["interpretation"] == "Mercury (planet)"
    assert any("Mercury (planet)" in s for s in seen_interps)


async def test_fr8_non_interactive_dual_and_send_isolation(m5_env: dict[str, Any]) -> None:
    wiki = _FakeWikimedia(
        lookup_entries=[
            LookupEntry(
                requested_title="Mercury (planet)",
                page_id=401,
                title="Mercury (planet)",
                canonical_url="https://en.wikipedia.org/wiki/Mercury_(planet)",
                latest_rev_id=8001,
                length_bytes=2000,
            ),
            LookupEntry(
                requested_title="Mercury (element)",
                page_id=402,
                title="Mercury (element)",
                canonical_url="https://en.wikipedia.org/wiki/Mercury_(element)",
                latest_rev_id=8002,
                length_bytes=2000,
            ),
        ],
        search_candidates=[
            SearchCandidate(
                rank=1,
                page_id=401,
                title="Mercury (planet)",
                description="Planet",
                overview="Planet overview",
                is_disambiguation=False,
                latest_rev_id=8001,
                length_bytes=2000,
                url="https://en.wikipedia.org/wiki/Mercury_(planet)",
            ),
            SearchCandidate(
                rank=2,
                page_id=402,
                title="Mercury (element)",
                description="Element",
                overview="Element overview",
                is_disambiguation=False,
                latest_rev_id=8002,
                length_bytes=2000,
                url="https://en.wikipedia.org/wiki/Mercury_(element)",
            ),
        ],
        articles={
            401: _sample_article(
                401, "Mercury (planet)", 8001, "Mercury is the first planet from the Sun."
            ),
        },
        fail_page_ids={402},  # Branch 402 fails; branch 401 MUST survive (pitfalls 6.11)!
    )

    write_seen_dual = False

    def handler(stage: str, call_key: str, msgs: list[Any]) -> Any:
        nonlocal write_seen_dual
        if stage == "analyze" and call_key == "analyze:init":
            return {
                "question_type": "ambiguous_candidate",
                "ambiguity_suspected": True,
                "subject_term": "Mercury",
                "candidate_titles": ["Mercury (planet)", "Mercury (element)"],
                "first_query": "Mercury",
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        if stage == "analyze" and call_key == "analyze:score":
            return {
                "context_resolves_it": False,
                "interpretations": [
                    {
                        "option_id": "planet",
                        "label": "Mercury (planet)",
                        "description": "Planet",
                        "page_id": 401,
                        "likelihood": 0.45,
                    },
                    {
                        "option_id": "element",
                        "label": "Mercury (element)",
                        "description": "Element",
                        "page_id": 402,
                        "likelihood": 0.40,
                    },
                ],
            }
        if stage == "decompose":
            assert "non_interactive_dual: True" in str(msgs[1].content)
            return {
                "sub_questions": [
                    {"sq_id": "sq1", "text": "Mercury (planet)", "queries": ["Mercury planet"]},
                    {"sq_id": "sq2", "text": "Mercury (element)", "queries": ["Mercury element"]},
                ]
            }
        if stage == "decide":
            if call_key == "decide:0":
                return {
                    "action": "search",
                    "unit_id": "s1",
                    "query": "Mercury",
                    "page_ids": [],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "s",
                }
            if call_key == "decide:1":
                return {
                    "action": "fetch",
                    "unit_id": "",
                    "query": "",
                    "page_ids": [401, 402],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "parallel fetch",
                }
            return {
                "action": "finish",
                "unit_id": "",
                "query": "",
                "page_ids": [],
                "k": 0,
                "coverage": [],
                "note": "",
                "reason": "done",
            }
        if stage == "write":
            write_seen_dual = "non_interactive_dual: True" in str(msgs[1].content)
            return {
                "interpretation": "Mercury (planet) / Mercury (element)",
                "assumptions": ["Covered both meanings briefly."],
                "other_interpretations": ["Mercury (planet)", "Mercury (element)"],
                "sections": [
                    {
                        "heading": "Planet",
                        "claims": [
                            {
                                "sub_question_id": "sq1",
                                "text": "Mercury is the first planet from the Sun.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            }
                        ],
                    }
                ],
                "gaps": [],
                "summary": (
                    "Mercury is the first planet. The chemical element article failed to load."
                ),
                "topics": ["Mercury"],
            }
        if stage == "judge":
            return {
                "verdict": "pass",
                "claim_judgments": [{"claim_no": 1, "verdict": "supported", "note": "ok"}],
                "sub_question_coverage": [
                    {"sq_id": "sq1", "status": "covered"},
                    {"sq_id": "sq2", "status": "missing"},
                ],
                "missing_aspects": [],
                "suggested_queries": [],
                "summary": "ok",
            }
        raise AssertionError(f"Unexpected {stage}/{call_key}")

    runner = _make_runner(m5_env, wiki=wiki, gateway=_FakeGateway(handler))
    r = await _submit_and_admit(
        m5_env["app_pool"],
        m5_env["ctx"],
        question="Tell me about Mercury",
        mode="detailed",
        interactive=False,
    )
    await runner(_exec_ctx(m5_env, r))

    assert write_seen_dual is True
    async with m5_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, m5_env["ctx"], r["id"])
        assert detail["status"] == "completed_with_gaps"
        assert any(g["kind"] == "fetch_failed" for g in detail["answer"]["gaps"])
        rels = {a["page_id"]: set(a["relations"]) for a in detail["articles"]}
        assert "added" in rels[401]
        assert "failed" in rels[402]


async def test_crash_resume_reuses_checkpoint_without_double_search(m5_env: dict[str, Any]) -> None:
    wiki = _FakeWikimedia(
        search_candidates=[
            SearchCandidate(
                rank=1,
                page_id=501,
                title="Go",
                description="Language",
                overview="Go was designed at Google in 2009.",
                is_disambiguation=False,
                latest_rev_id=9001,
                length_bytes=2000,
                url="https://en.wikipedia.org/wiki/Go",
            )
        ],
        articles={
            501: _sample_article(
                501, "Go", 9001, "Go is a programming language designed at Google in 2009."
            )
        },
    )
    crashed_once = False

    def handler(stage: str, call_key: str, _msgs: list[Any]) -> Any:
        nonlocal crashed_once
        if stage == "analyze":
            return {
                "question_type": "simple",
                "ambiguity_suspected": False,
                "subject_term": "Go",
                "candidate_titles": [],
                "first_query": "Go",
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        if stage == "decompose":
            return {
                "sub_questions": [{"sq_id": "sq1", "text": "Who designed Go?", "queries": ["Go"]}]
            }
        if stage == "decide":
            if call_key == "decide:0":
                return {
                    "action": "search",
                    "unit_id": "s1",
                    "query": "Go",
                    "page_ids": [],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "s",
                }
            if call_key == "decide:1" and not crashed_once:
                crashed_once = True
                raise RuntimeError("Simulated SIGKILL mid-run")
            if call_key == "decide:1":
                return {
                    "action": "fetch",
                    "unit_id": "",
                    "query": "",
                    "page_ids": [501],
                    "k": 0,
                    "coverage": [],
                    "note": "",
                    "reason": "f",
                }
            return {
                "action": "finish",
                "unit_id": "",
                "query": "",
                "page_ids": [],
                "k": 0,
                "coverage": [{"sq_id": "sq1", "status": "covered"}],
                "note": "",
                "reason": "done",
            }
        if stage == "write":
            return {
                "interpretation": "",
                "assumptions": [],
                "other_interpretations": [],
                "sections": [
                    {
                        "heading": "Go",
                        "claims": [
                            {
                                "sub_question_id": "sq1",
                                "text": "Go was designed at Google in 2009.",
                                "material": True,
                                "is_key": True,
                                "evidence_labels": ["E1"],
                            }
                        ],
                    }
                ],
                "gaps": [],
                "summary": "Go was designed at Google. It appeared in 2009.",
                "topics": ["Go"],
            }
        if stage == "judge":
            return {
                "verdict": "pass",
                "claim_judgments": [{"claim_no": 1, "verdict": "supported", "note": "ok"}],
                "sub_question_coverage": [{"sq_id": "sq1", "status": "covered"}],
                "missing_aspects": [],
                "suggested_queries": [],
                "summary": "ok",
            }
        raise AssertionError(f"Unexpected {stage}/{call_key}")

    gw = _FakeGateway(handler)
    runner1 = _make_runner(m5_env, wiki=wiki, gateway=gw)
    r = await _submit_and_admit(
        m5_env["app_pool"],
        m5_env["ctx"],
        question="Who designed Go?",
        mode="detailed",
        worker_id="w1",
    )
    with pytest.raises(RuntimeError, match="SIGKILL"):
        await runner1(_exec_ctx(m5_env, r, worker_id="w1"))
    assert len(wiki.search_calls) == 1

    # Simulate drain/crash requeue and fresh worker instance resuming from Postgres checkpoint.
    async with m5_env["app_pool"].connection() as conn:
        await runs_repo.requeue_run_on_drain(conn, run_id=r["id"], worker_id="w1")
        r_resumed = await runs_repo.admit_next_run(conn, worker_id="w2")
        await conn.commit()
    assert r_resumed is not None and r_resumed["previous_queued_reason"] == "resume_drain"

    runner2 = _make_runner(m5_env, wiki=wiki, gateway=gw)
    await runner2(_exec_ctx(m5_env, r_resumed, worker_id="w2"))

    # Search s1 MUST NOT have executed a second time!
    assert len(wiki.search_calls) == 1
    async with m5_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, m5_env["ctx"], r["id"])
        assert detail["status"] == "completed"
        assert detail["budget"]["searches_used"] == 1


async def test_fetch_refuses_disambiguation_and_unlisted_articles(m5_env: dict[str, Any]) -> None:
    wiki = _FakeWikimedia(
        articles={
            n: _sample_article(n, f"Page {n}", n, "Some text about the page.") for n in (601, 602)
        }
    )

    def no_llm(stage: str, call_key: str, _msgs: list[Any]) -> Any:
        raise AssertionError(f"Unexpected {stage}/{call_key}")

    deps = _make_runner(m5_env, wiki=wiki, gateway=_FakeGateway(no_llm))._deps
    run = await _submit_and_admit(
        m5_env["app_pool"], m5_env["ctx"], question="Tell me about Mercury", mode="fast"
    )
    candidates = [
        {
            "page_id": 601,
            "title": "Mercury",
            "url": "https://en.wikipedia.org/wiki/Mercury",
            "latest_rev_id": 601,
            "length_bytes": 100,
            "is_disambiguation": True,
        }
    ]
    listed = await exec_fetch_article(
        deps, run_id=run["id"], page_id=601, title=None, candidates=candidates
    )
    assert (listed["status"], listed["reason"]) == ("skipped", "disambiguation")
    unlisted = await exec_fetch_article(
        deps, run_id=run["id"], page_id=602, title=None, candidates=candidates
    )
    assert (unlisted["status"], unlisted["reason"]) == ("skipped", "not_in_candidates")
    assert wiki.fetch_calls == []
    async with m5_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, m5_env["ctx"], run["id"])
    assert detail["budget"]["fetches_used"] == 0
