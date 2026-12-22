"""M5 integration tests against Postgres 16 + pgvector + AsyncPostgresSaver."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from typer.testing import CliRunner

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.fetch_tool import fetch_article
from wikiwoowoo.agent.runner import AgentRunner
from wikiwoowoo.agent.schemas import (
    AmbiguityScoreOutput,
    AnalyzeInitialOutput,
    AnswerDraft,
    JudgeVerdict,
    PickArticlesOutput,
)
from wikiwoowoo.cli.main import app
from wikiwoowoo.core.config import Settings
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.pools import create_app_pool, create_checkpointer_pool
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.db.repos import run_clarifications, run_endings, run_queue, run_submission
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    ProviderUnavailableError,
)
from wikiwoowoo.llm.gateway import GatewayResult, ModelGateway
from wikiwoowoo.llm.presets import load_presets_config
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.llm.usage import TokenUsage
from wikiwoowoo.retrieval.strategies import HybridRrfRetriever
from wikiwoowoo.sources.extractor import ExtractedArticle, ExtractedSection
from wikiwoowoo.sources.wikimedia import (
    FetchResult,
    LookupEntry,
    SearchCandidate,
    SearchResult,
    WikimediaError,
)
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
        results: dict[str, list[SearchCandidate]] | None = None,
    ) -> None:
        self._results = results or {}  # per query; other queries find search_candidates
        self.search_calls: list[str] = []
        self.lookup_calls: list[list[str]] = []
        self.fetch_calls: list[int] = []
        self._candidates = search_candidates or []
        self._lookup_entries = lookup_entries or []
        self._articles = articles or {}
        self._fail_page_ids = fail_page_ids or set()

    async def search(self, query: str, **_kwargs: Any) -> SearchResult:
        self.search_calls.append(query)
        found = self._results.get(query, self._candidates)
        return SearchResult(
            query=query, route="action", candidates=tuple(found), total_hits=len(found)
        )

    async def lookup_titles(self, titles: list[str], **_kwargs: Any) -> list[LookupEntry]:
        self.lookup_calls.append(list(titles))
        return [e for e in self._lookup_entries if e.requested_title in titles]

    async def fetch_article(self, *, page_id: int, **_kwargs: Any) -> FetchResult:
        self.fetch_calls.append(page_id)
        if page_id in self._fail_page_ids:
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


def _page(page_id: int, title: str, text: str) -> tuple[SearchCandidate, LookupEntry, Any]:
    """One Wikipedia page as a search hit, a title lookup entry and a fetchable article."""
    url = f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}"
    hit = SearchCandidate(
        rank=1,
        page_id=page_id,
        title=title,
        description=f"About {title}",
        overview=text,
        is_disambiguation=False,
        latest_rev_id=page_id,
        length_bytes=1000,
        url=url,
    )
    entry = LookupEntry(
        requested_title=title,
        page_id=page_id,
        title=title,
        canonical_url=url,
        latest_rev_id=page_id,
        length_bytes=1000,
        description=f"About {title}",
        overview=text,
    )
    return hit, entry, _sample_article(page_id, title, page_id, text)


def _analysis(**over: Any) -> dict[str, Any]:
    return {
        "question_type": "simple",
        "ambiguity_suspected": False,
        "subject_term": "",
        "candidate_titles": [],
        "first_query": "first query",
        "out_of_scope": False,
        "out_of_scope_reason": "",
    } | over


def _decision(action: str, **over: Any) -> dict[str, Any]:
    return {
        "action": action,
        "unit_id": "",
        "query": "",
        "page_ids": [],
        "k": 0,
        "coverage": [],
        "note": "",
        "reason": "",
    } | over


def _answer(*claims: tuple[str, str], **over: Any) -> dict[str, Any]:
    """AnswerDraft payload from ``(text, evidence label)`` pairs; "" means uncited."""
    return {
        "interpretation": "",
        "assumptions": [],
        "other_interpretations": [],
        "sections": [
            {
                "heading": "Answer",
                "claims": [
                    {
                        "sub_question_id": "",
                        "text": text,
                        "material": True,
                        "is_key": False,
                        "evidence_labels": [label] if label else [],
                    }
                    for text, label in claims
                ],
            }
        ],
        "gaps": [],
        "summary": "S.",
        "topics": [],
    } | over


def _verdict(verdict: str = "pass", *claim_verdicts: str, **over: Any) -> dict[str, Any]:
    return {
        "verdict": verdict,
        "claim_judgments": [
            {"claim_no": i, "verdict": v, "note": ""} for i, v in enumerate(claim_verdicts, 1)
        ],
        "sub_question_coverage": [],
        "missing_aspects": [],
        "suggested_queries": [],
        "summary": "",
    } | over


_ONE_SUB_QUESTION = {"sub_questions": [{"sq_id": "sq1", "text": "Sub question", "queries": []}]}


class _Script:
    """Gateway handler: per call key (or stage) a payload, an exception, or a list of them."""

    def __init__(self, **replies: Any) -> None:
        self._replies = {"decompose": _ONE_SUB_QUESTION, "judge": _verdict()} | replies
        self.prompts: dict[str, list[str]] = {}

    def __call__(self, stage: str, call_key: str, msgs: list[Any]) -> Any:
        name = "score" if call_key == "analyze:score" else stage
        self.prompts.setdefault(name, []).append(str(msgs[1].content))
        reply = self._replies[name]
        if isinstance(reply, list):
            return reply.pop(0) if len(reply) > 1 else reply[0]
        return reply


async def _run(
    env: dict[str, Any],
    wiki: _FakeWikimedia,
    script: _Script,
    *,
    question: str,
    mode: str,
    interactive: bool = False,
    **settings: Any,
) -> dict[str, Any]:
    """Run one question to its end (or its clarification pause) and return the run detail."""
    runner = _make_runner(
        env,
        wiki=wiki,
        gateway=_FakeGateway(script),
        settings=_make_settings(**({"FAST_LIGHT_JUDGE_ENABLED": False} | settings)),
    )
    row = await _submit_and_admit(
        env["app_pool"], env["ctx"], question=question, mode=mode, interactive=interactive
    )
    await runner(_exec_ctx(env, row))
    return await _detail(env, row["id"])


async def _detail(env: dict[str, Any], run_id: Any) -> dict[str, Any]:
    async with env["app_pool"].connection() as conn:
        detail: dict[str, Any] = await runs_repo.get_run_detail(conn, env["ctx"], run_id)
    return detail


async def _events(env: dict[str, Any], run_id: Any) -> list[dict[str, Any]]:
    async with env["app_pool"].connection() as conn:
        cur = await conn.execute(
            "SELECT type AS event_type, visibility, headline, payload FROM run_events "
            "WHERE run_id = %s ORDER BY seq",
            (run_id,),
        )
        return [dict(r) for r in await cur.fetchall()]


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
        sub, _ = await run_submission.submit_run(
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
        admitted = await run_queue.admit_next_run(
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
        purged = CliRunner().invoke(
            app, ["article", "purge", "101", "--yes", "--db-url", m5_env["db_url"]]
        )
        assert purged.exit_code == 0, purged.output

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
        await run_clarifications.reply_clarification(
            conn, m5_env["ctx"], r1["id"], option_id="planet"
        )
        r1_resumed = await run_queue.admit_next_run(conn, worker_id="w-test")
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
        await run_endings.delete_checkpoint_thread(conn, r2["id"])
        await run_clarifications.reply_clarification(
            conn, m5_env["ctx"], r2["id"], option_id="planet"
        )
        r2_resumed = await run_queue.admit_next_run(conn, worker_id="w-test")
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
        await run_queue.requeue_run_on_drain(conn, run_id=r["id"], worker_id="w1")
        r_resumed = await run_queue.admit_next_run(conn, worker_id="w2")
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
    listed = await fetch_article(
        deps, run_id=run["id"], page_id=601, title=None, candidates=candidates
    )
    assert (listed["status"], listed["reason"]) == ("skipped", "disambiguation")
    unlisted = await fetch_article(
        deps, run_id=run["id"], page_id=602, title=None, candidates=candidates
    )
    assert (unlisted["status"], unlisted["reason"]) == ("skipped", "not_in_candidates")
    assert wiki.fetch_calls == []
    async with m5_env["app_pool"].connection() as conn:
        detail = await runs_repo.get_run_detail(conn, m5_env["ctx"], run["id"])
    assert detail["budget"]["fetches_used"] == 0


_COMPANY = _page(1, "Apple Inc.", "Apple Inc. is a technology company founded in 1976.")
_FRUIT = _page(2, "Apple", "An apple is an edible fruit grown on trees.")


def _apple_wiki() -> _FakeWikimedia:
    # The search only finds the company; the fruit is known from the title lookup alone.
    return _FakeWikimedia(
        search_candidates=[_COMPANY[0]],
        lookup_entries=[_COMPANY[1], _FRUIT[1]],
        articles={1: _COMPANY[2], 2: _FRUIT[2]},
    )


def _meanings(*meanings: tuple[str, int, float], resolved: bool = False) -> dict[str, Any]:
    return {
        "context_resolves_it": resolved,
        "interpretations": [
            {
                "option_id": f"m{i}",
                "label": label,
                "description": "",
                "page_id": page_id,
                "likelihood": likelihood,
            }
            for i, (label, page_id, likelihood) in enumerate(meanings, 1)
        ],
    }


@pytest.mark.parametrize("mode", ["fast", "detailed"])
async def test_ambiguous_question_without_candidate_titles_still_asks(
    m5_env: dict[str, Any], mode: str
) -> None:
    script = _Script(
        analyze=_analysis(question_type="ambiguous_candidate", subject_term="Apple"),
        score=_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, 0.4)),
    )
    detail = await _run(
        m5_env,
        _apple_wiki(),
        script,
        question="Tell me about Apple",
        mode=mode,
        interactive=True,
    )
    assert detail["status"] == "awaiting_clarification"
    labels = [o["label"] for o in detail["clarification"]["options"]["items"]]
    assert labels == ["Apple Inc.", "Apple (fruit)"]


async def test_clear_winner_answer_states_the_assumption_and_the_other_meaning(
    m5_env: dict[str, Any],
) -> None:
    script = _Script(
        analyze=_analysis(
            ambiguity_suspected=True, subject_term="Apple", candidate_titles=["Apple Inc."]
        ),
        score=_meanings(("Apple Inc.", 1, 0.95)),  # the model forgot the fruit
        write=_answer(("Apple Inc. was founded in 1976.", "E1")),  # and so did the writer
    )
    detail = await _run(m5_env, _apple_wiki(), script, question="Tell me about Apple", mode="fast")
    assert detail["status"] == "completed"
    assert detail["answer"]["assumptions"] == ["Assumed you meant Apple Inc."]
    assert detail["answer"]["other_interpretations"] == ["Apple (About Apple)"]


async def test_no_clear_winner_reads_both_meanings_in_fast_mode(m5_env: dict[str, Any]) -> None:
    wiki = _apple_wiki()
    script = _Script(
        analyze=_analysis(
            ambiguity_suspected=True, subject_term="Apple", candidate_titles=["Apple Inc."]
        ),
        score=_meanings(("Apple Inc.", 1, 0.5), ("Apple (fruit)", 2, 0.4)),
        write=_answer(("Apple Inc. was founded in 1976.", "E1")),
    )
    await _run(m5_env, wiki, script, question="Tell me about Apple", mode="fast")
    assert sorted(wiki.fetch_calls) == [1, 2]
    assert "technology company" in script.prompts["write"][0]
    assert "edible fruit" in script.prompts["write"][0]


async def test_clarified_meaning_decides_what_is_searched_read_and_retrieved(
    m5_env: dict[str, Any],
) -> None:
    wiki = _apple_wiki()
    script = _Script(
        analyze=_analysis(
            ambiguity_suspected=True, subject_term="Apple", first_query="Apple Inc. history"
        ),
        score=_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, 0.4)),
        write=_answer(("An apple is an edible fruit.", "E1")),
    )
    paused = await _run(
        m5_env,
        wiki,
        script,
        question="Where does Apple come from?",
        mode="fast",
        interactive=True,
    )
    async with m5_env["app_pool"].connection() as conn:
        await run_clarifications.reply_clarification(
            conn, m5_env["ctx"], paused["run_id"], option_id="m2"
        )
        row = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert row is not None
    runner = _make_runner(
        m5_env,
        wiki=wiki,
        gateway=_FakeGateway(script),
        settings=_make_settings(FAST_LIGHT_JUDGE_ENABLED=False),
    )
    await runner(_exec_ctx(m5_env, row))

    assert wiki.search_calls == ["Apple (fruit)"]
    assert 2 in wiki.fetch_calls
    queries = [
        e["payload"]["query"]
        for e in await _events(m5_env, row["id"])
        if e["event_type"] == "retrieval.completed"
    ]
    assert queries == ["Where does Apple come from? Apple (fruit)"]


async def test_answered_clarification_survives_a_crash_before_the_resume(
    m5_env: dict[str, Any],
) -> None:
    wiki = _apple_wiki()
    script = _Script(
        analyze=_analysis(ambiguity_suspected=True, subject_term="Apple"),
        score=_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, 0.4)),
        write=_answer(("An apple is an edible fruit.", "E1")),
    )
    paused = await _run(
        m5_env, wiki, script, question="Tell me about Apple", mode="fast", interactive=True
    )
    async with m5_env["app_pool"].connection() as conn:
        await run_clarifications.reply_clarification(
            conn, m5_env["ctx"], paused["run_id"], option_id="m2"
        )
        # The first worker takes the run and dies before it touches the checkpoint.
        await run_queue.admit_next_run(conn, worker_id="w-dead")
        await run_queue.requeue_run_on_drain(conn, run_id=paused["run_id"], worker_id="w-dead")
        row = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert row is not None and row["previous_queued_reason"] == "resume_drain"
    runner = _make_runner(
        m5_env,
        wiki=wiki,
        gateway=_FakeGateway(script),
        settings=_make_settings(FAST_LIGHT_JUDGE_ENABLED=False),
    )
    await runner(_exec_ctx(m5_env, row))
    detail = await _detail(m5_env, row["id"])
    assert detail["status"] == "completed"
    assert detail["answer"]["interpretation"] == "Apple (fruit)"


async def test_fast_comparison_reads_and_retrieves_both_sides(m5_env: dict[str, Any]) -> None:
    k2 = _page(11, "K2", "K2 is 8,611 metres tall.")
    everest = _page(12, "Mount Everest", "Mount Everest is 8,849 metres tall.")
    noise = [_page(20 + i, f"K2 film {i}", f"K2 film {i} is a movie.") for i in range(4)]
    wiki = _FakeWikimedia(
        search_candidates=[k2[0], *(n[0] for n in noise)],  # the search never finds Everest
        lookup_entries=[k2[1], everest[1]],
        articles={11: k2[2], 12: everest[2]} | {20 + i: n[2] for i, n in enumerate(noise)},
    )
    script = _Script(
        analyze=_analysis(
            question_type="comparison",
            subject_term="K2",
            candidate_titles=["K2", "Mount Everest"],
            first_query="K2 height",
        ),
        pick_articles={"page_ids": [11, 20, 21], "reason": ""},  # the model forgets Everest
        write=_answer(("K2 is 8,611 metres tall.", "E1")),
    )
    detail = await _run(
        m5_env, wiki, script, question="How much taller is Mount Everest than K2?", mode="fast"
    )
    assert {11, 12} <= set(wiki.fetch_calls)
    assert len(wiki.fetch_calls) == 2
    assert "8,849 metres" in script.prompts["write"][0]
    assert "8,611 metres" in script.prompts["write"][0]
    assert detail["budget"]["searches_used"] == 1
    queries = [
        e["payload"]["query"]
        for e in await _events(m5_env, detail["run_id"])
        if e["event_type"] == "retrieval.completed"
    ]
    assert queries[1:] == ["K2", "Mount Everest"]  # neither side can crowd out the other


@pytest.mark.parametrize("interactive", [False, True])
async def test_second_compared_subject_is_not_a_meaning_of_the_ambiguous_one(
    m5_env: dict[str, Any], interactive: bool
) -> None:
    microsoft = _page(3, "Microsoft", "Microsoft is a technology company founded in 1975.")
    wiki = _FakeWikimedia(
        search_candidates=[_COMPANY[0]],
        lookup_entries=[_COMPANY[1], _FRUIT[1], microsoft[1]],
        articles={1: _COMPANY[2], 2: _FRUIT[2], 3: microsoft[2]},
    )
    fruit_likelihood = 0.4 if interactive else 0.1
    script = _Script(
        analyze=_analysis(
            question_type="comparison",
            ambiguity_suspected=True,
            subject_term="Apple",
            candidate_titles=["Apple Inc.", "Microsoft"],
        ),
        score=_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, fruit_likelihood)),
        pick_articles={"page_ids": [], "reason": ""},
        write=_answer(("Apple Inc. was founded in 1976.", "E1")),
    )
    detail = await _run(
        m5_env,
        wiki,
        script,
        question="Compare Apple and Microsoft",
        mode="fast",
        interactive=interactive,
    )
    if interactive:
        labels = [o["label"] for o in detail["clarification"]["options"]["items"]]
        assert labels == ["Apple Inc.", "Apple (fruit)"]
        async with m5_env["app_pool"].connection() as conn:
            await run_clarifications.reply_clarification(
                conn, m5_env["ctx"], detail["run_id"], option_id="m1"
            )
            row = await run_queue.admit_next_run(conn, worker_id="w-test")
            await conn.commit()
        assert row is not None
        await _make_runner(
            m5_env,
            wiki=wiki,
            gateway=_FakeGateway(script),
            settings=_make_settings(FAST_LIGHT_JUDGE_ENABLED=False),
        )(_exec_ctx(m5_env, row))
    else:
        assert detail["answer"]["other_interpretations"] == ["Apple (fruit)"]
    queries = [
        e["payload"]["query"]
        for e in await _events(m5_env, detail["run_id"])
        if e["event_type"] == "retrieval.completed"
    ]
    assert queries[1:] == ["Apple Inc.", "Microsoft"]


_GO = _page(501, "Go", "Go is a programming language designed at Google in 2009.")


def _go_wiki(**over: Any) -> _FakeWikimedia:
    return _FakeWikimedia(**({"search_candidates": [_GO[0]], "articles": {501: _GO[2]}} | over))


async def test_decide_sees_the_evidence_and_earlier_searches(m5_env: dict[str, Any]) -> None:
    script = _Script(
        analyze=_analysis(),
        decide=[
            _decision("search", query="Go language"),
            _decision("fetch", page_ids=[501, 501]),
            _decision("finish"),
        ],
        write=_answer(("Go was designed at Google.", "E1")),
    )
    wiki = _go_wiki()
    await _run(m5_env, wiki, script, question="Who designed Go?", mode="detailed")
    assert wiki.fetch_calls == [501]
    assert "Go language" in script.prompts["decide"][1]
    passages = script.prompts["decide"][2].split("<passage label=")[1:]
    assert any("designed at Google in 2009" in p for p in passages)


async def test_last_fetch_is_not_spent_on_an_article_already_read(m5_env: dict[str, Any]) -> None:
    pages = [_GO, _page(502, "Rust", "Rust is a language."), _page(503, "C", "C is a language.")]
    wiki = _go_wiki(
        search_candidates=[p[0] for p in pages],
        articles={501 + i: p[2] for i, p in enumerate(pages)},
    )
    script = _Script(
        analyze=_analysis(),
        decide=[
            _decision("search", query="languages"),
            _decision("fetch", page_ids=[501, 502]),
            _decision("fetch", page_ids=[501, 503]),
            _decision("finish"),
        ],
        write=_answer(),
    )
    await _run(m5_env, wiki, script, question="Compare three languages", mode="detailed")
    assert sorted(wiki.fetch_calls) == [501, 502, 503]


async def test_two_searches_with_the_same_model_unit_id_both_run(m5_env: dict[str, Any]) -> None:
    script = _Script(
        analyze=_analysis(),
        decide=[
            _decision("search", unit_id="sq1", query="first"),
            _decision("search", unit_id="sq1", query="second"),
            _decision("finish"),
        ],
        write=_answer(),
    )
    wiki = _go_wiki()
    detail = await _run(m5_env, wiki, script, question="Who designed Go?", mode="detailed")
    assert wiki.search_calls == ["first", "second"]
    assert detail["budget"]["searches_used"] == 2


async def test_detailed_mode_can_read_a_backup_search_hit_without_page_id(
    m5_env: dict[str, Any],
) -> None:
    hit = replace(_GO[0], page_id=None, latest_rev_id=None, length_bytes=None)
    wiki = _go_wiki(search_candidates=[hit], lookup_entries=[_GO[1]])
    script = _Script(
        analyze=_analysis(),
        decide=[
            _decision("search", query="Go"),
            _decision("fetch", page_ids=[-1]),
            _decision("finish"),
        ],
        write=_answer(("Go was designed at Google.", "E1")),
    )
    await _run(m5_env, wiki, script, question="Who designed Go?", mode="detailed")
    assert "page_id=-1 title='Go'" in script.prompts["decide"][1]
    assert wiki.fetch_calls == [501]


async def test_failed_fetch_is_a_headline_even_when_the_title_lookup_fails(
    m5_env: dict[str, Any],
) -> None:
    hit = replace(_GO[0], page_id=None, latest_rev_id=None)
    other = _page(502, "Rust", "Rust is a programming language.")
    wiki = _go_wiki(
        search_candidates=[hit, other[0]], articles={502: other[2]}, fail_page_ids={502}
    )

    async def broken_lookup(_titles: list[str], **_kwargs: Any) -> list[LookupEntry]:
        raise WikimediaError("timeout", "no answer")

    wiki.lookup_titles = broken_lookup  # type: ignore[method-assign, assignment]
    script = _Script(analyze=_analysis(), write=_answer())
    detail = await _run(m5_env, wiki, script, question="Who designed Go?", mode="fast")
    failed = [
        e for e in await _events(m5_env, detail["run_id"]) if e["event_type"] == "fetch.failed"
    ]
    assert {e["headline"] for e in failed} == {"Could not read 'Go'", "Could not read 'Rust'"}
    assert {e["visibility"] for e in failed} == {"headline"}


async def test_out_of_scope_question_is_never_researched(m5_env: dict[str, Any]) -> None:
    wiki = _go_wiki()
    script = _Script(
        analyze=_analysis(out_of_scope=True, out_of_scope_reason="live price"),
        judge=_verdict("revise", sub_question_coverage=[{"sq_id": "sq1", "status": "missing"}]),
        decide=[_decision("search", query="bitcoin"), _decision("finish")],
        write=_answer(),
    )
    detail = await _run(m5_env, wiki, script, question="Bitcoin price now?", mode="detailed")
    assert wiki.search_calls == []
    assert detail["status"] == "completed_with_gaps"


_WRITTEN = (("Go was designed at Google.", "E1"), ("Go is from 1995.", "E1"))
_SEARCH_READ_FINISH = [
    _decision("search", query="Go"),
    _decision("fetch", page_ids=[501]),
    _decision("finish"),
]


@pytest.mark.parametrize("mode", ["fast", "detailed"])
@pytest.mark.parametrize(
    "error",
    [ProviderUnavailableError("down"), InvalidModelOutputError("bad"), CostReserveReachedError("")],
)
async def test_answer_is_kept_when_the_judge_call_fails(
    m5_env: dict[str, Any], mode: str, error: Exception
) -> None:
    script = _Script(
        analyze=_analysis(),
        decide=list(_SEARCH_READ_FINISH),
        write=_answer(_WRITTEN[0]),
        judge=error,
    )
    detail = await _run(
        m5_env,
        _go_wiki(),
        script,
        question="Who designed Go?",
        mode=mode,
        FAST_LIGHT_JUDGE_ENABLED=True,
    )
    assert detail["status"] in ("completed", "completed_with_gaps")
    assert len(detail["answer"]["citations"]) == 1


@pytest.mark.parametrize(
    "rewrite",
    [
        InvalidModelOutputError("bad"),
        _answer(*_WRITTEN),  # the editor kept the rejected claim
        _answer(_WRITTEN[0]),  # the editor removed it without telling the reader
    ],
)
async def test_unsupported_claim_becomes_a_gap_whatever_the_rewrite_does(
    m5_env: dict[str, Any], rewrite: Any
) -> None:
    script = _Script(
        analyze=_analysis(),
        decide=list(_SEARCH_READ_FINISH),
        write=_answer(*_WRITTEN),
        judge=_verdict("pass", "supported", "unsupported"),
        rewrite=rewrite,
    )
    detail = await _run(m5_env, _go_wiki(), script, question="Who designed Go?", mode="detailed")
    texts = [c["text"] for s in detail["answer"]["sections"] for c in s["claims"]]
    assert texts == ["Go was designed at Google."]
    assert detail["status"] == "completed_with_gaps"
    assert [g["kind"] for g in detail["answer"]["gaps"] if "1995" in g["detail"]] == [
        "unverified_claim"
    ]


async def test_support_labels_follow_their_claims_after_a_rewrite(m5_env: dict[str, Any]) -> None:
    good = [("Go was designed at Google.", "E1"), ("Go is a language.", "E1")]
    script = _Script(
        analyze=_analysis(),
        decide=list(_SEARCH_READ_FINISH),
        write=_answer(("Go is from 1995.", "E1"), *good),
        judge=_verdict("revise", "unsupported", "supported", "partial"),
        rewrite=_answer(*good),
    )
    detail = await _run(m5_env, _go_wiki(), script, question="Who designed Go?", mode="detailed")
    async with m5_env["app_pool"].connection() as conn:
        cur = await conn.execute(
            "SELECT text, support FROM answer_claims WHERE run_id = %s ORDER BY claim_no",
            (detail["run_id"],),
        )
        rows = [(r["text"], r["support"]) for r in await cur.fetchall()]
    assert rows == [("Go was designed at Google.", "supported"), ("Go is a language.", "partial")]


async def test_first_draft_is_kept_when_the_writer_retry_fails(m5_env: dict[str, Any]) -> None:
    script = _Script(
        analyze=_analysis(),
        write=[
            _answer(_WRITTEN[0], ("Uncited claim.", "")),
            InvalidModelOutputError("cut off twice"),
        ],
    )
    detail = await _run(m5_env, _go_wiki(), script, question="Who designed Go?", mode="fast")
    assert detail["status"] == "completed_with_gaps"
    texts = [c["text"] for s in detail["answer"]["sections"] for c in s["claims"]]
    assert texts == ["Go was designed at Google."]


async def test_cost_cap_at_the_writer_ends_with_gaps_not_a_failure(m5_env: dict[str, Any]) -> None:
    script = _Script(analyze=_analysis(), write=CostReserveReachedError("cap"))
    detail = await _run(m5_env, _go_wiki(), script, question="Who designed Go?", mode="fast")
    assert (detail["status"], detail["end_reason"]) == ("completed_with_gaps", "cost_cap")


async def test_revision_round_keeps_its_own_events(m5_env: dict[str, Any]) -> None:
    script = _Script(
        analyze=_analysis(),
        decide=[*_SEARCH_READ_FINISH, _decision("finish")],
        write=_answer(_WRITTEN[0]),
        judge=[
            _verdict("revise", sub_question_coverage=[{"sq_id": "sq1", "status": "missing"}]),
            _verdict(),
        ],
    )
    detail = await _run(m5_env, _go_wiki(), script, question="Who designed Go?", mode="detailed")
    types = [e["event_type"] for e in await _events(m5_env, detail["run_id"])]
    assert types.count("answer.drafted") == 2
    assert types.count("citations.validated") == 2


def _real_gateway(env: dict[str, Any], script: _Script) -> ModelGateway:
    """The production gateway and ledger; only the provider call is scripted."""
    config = Path(__file__).resolve().parents[3] / "config"

    class _Model:
        def with_structured_output(self, schema: type[Any], **_kwargs: Any) -> Any:
            async def reply(messages: list[Any]) -> dict[str, Any]:
                stage = next(n for n, model in _STAGE_SCHEMAS.items() if model is schema)
                usage = {"input_tokens": 1000, "output_tokens": 1000, "total_tokens": 2000}
                return {
                    "raw": AIMessage(content="", usage_metadata=usage),
                    "parsed": schema.model_validate(script(stage, "", messages)),
                    "parsing_error": None,
                }

            return RunnableLambda(reply)

    return ModelGateway(
        presets=load_presets_config(config / "model-presets.yaml"),
        pricing=load_pricing_config(config / "pricing.yaml"),
        db_pool=env["app_pool"],
        model_builder=lambda *_a, **_k: _Model(),
    )


_STAGE_SCHEMAS: dict[str, type[Any]] = {
    "analyze": AnalyzeInitialOutput,
    "score": AmbiguityScoreOutput,
    "pick_articles": PickArticlesOutput,
    "write": AnswerDraft,
    "judge": JudgeVerdict,
}


async def test_shipped_fast_preset_serves_every_stage_the_graph_calls(
    m5_env: dict[str, Any],
) -> None:
    pages = [_page(600 + i, f"Go {i}", f"Go {i} is a thing.") for i in range(5)]
    wiki = _FakeWikimedia(
        search_candidates=[p[0] for p in pages],
        articles={600 + i: p[2] for i, p in enumerate(pages)},
    )
    script = _Script(
        analyze=_analysis(),
        pick_articles={"page_ids": [604], "reason": ""},
        write=_answer(("Go 4 is a thing.", "E1")),
    )
    runner = _make_runner(m5_env, wiki=wiki, gateway=_real_gateway(m5_env, script))  # type: ignore[arg-type]
    row = await _submit_and_admit(m5_env["app_pool"], m5_env["ctx"], question="Go?", mode="fast")
    await runner(_exec_ctx(m5_env, row))
    assert wiki.fetch_calls == [604]  # the model's choice, not the top three
    assert len(script.prompts["judge"]) == 1
    assert (await _detail(m5_env, row["id"]))["status"] == "completed"


async def test_replayed_llm_call_is_charged_again(m5_env: dict[str, Any]) -> None:
    gateway = _real_gateway(m5_env, _Script(analyze=_analysis()))
    row = await _submit_and_admit(m5_env["app_pool"], m5_env["ctx"], question="Go?", mode="fast")

    async def call() -> Decimal:
        res = await gateway.invoke_structured(
            stage="analyze",
            schema=AnalyzeInitialOutput,
            messages=[SystemMessage(content="s"), HumanMessage(content="q")],
            mode="fast",
            run_id=row["id"],
            call_key="analyze:init",
        )
        return res.cost_usd

    async def spent() -> Decimal:
        async with m5_env["app_pool"].connection() as conn:
            cur = await conn.execute("SELECT cost_usd FROM runs WHERE id = %s", (row["id"],))
            return Decimal((await cur.fetchone())["cost_usd"])

    cost = await call()
    assert await spent() == cost > 0
    await call()  # the worker died before the checkpoint, so the node runs again
    assert await spent() == 2 * cost

    async with m5_env["app_pool"].connection() as conn:  # died while the call was in flight
        await conn.execute(
            "INSERT INTO llm_usage (run_id, call_key, stage, provider, model, state, reserved_usd)"
            " VALUES (%s, 'write:0', 'write', 'openai', 'm', 'reserved', 0.01)",
            (row["id"],),
        )
        await conn.execute("UPDATE runs SET cost_usd = cost_usd + 0.01 WHERE id = %s", (row["id"],))
        await conn.commit()
    await gateway.invoke_structured(
        stage="analyze",
        schema=AnalyzeInitialOutput,
        messages=[SystemMessage(content="s"), HumanMessage(content="q")],
        mode="fast",
        run_id=row["id"],
        call_key="write:0",
    )
    assert await spent() == 3 * cost


async def test_failed_search_is_a_headline(m5_env: dict[str, Any]) -> None:
    wiki = _go_wiki()

    async def broken_search(_query: str, **_kwargs: Any) -> SearchResult:
        raise WikimediaError("timeout", "no answer")

    wiki.search = broken_search  # type: ignore[method-assign, assignment]
    script = _Script(analyze=_analysis(), write=_answer())
    detail = await _run(m5_env, wiki, script, question="Who designed Go?", mode="fast")
    assert detail["status"] == "completed_with_gaps"
    events = await _events(m5_env, detail["run_id"])
    assert [e["headline"] for e in events if e["event_type"] == "search.failed"] == [
        "Wikipedia search failed for 'first query'",
        "Wikipedia search failed for 'Go'",  # nothing found, so it looked once more
    ]


async def test_error_inside_the_graph_does_not_restart_a_resumed_run(
    m5_env: dict[str, Any],
) -> None:
    script = _Script(
        analyze=_analysis(ambiguity_suspected=True, subject_term="Apple"),
        score=_meanings(("Apple Inc.", 1, 0.6), ("Apple (fruit)", 2, 0.4)),
        write=ValueError("a bug, not an old checkpoint"),
    )
    wiki = _apple_wiki()
    paused = await _run(
        m5_env, wiki, script, question="Tell me about Apple", mode="fast", interactive=True
    )
    async with m5_env["app_pool"].connection() as conn:
        await run_clarifications.reply_clarification(
            conn, m5_env["ctx"], paused["run_id"], option_id="m2"
        )
        row = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert row is not None
    runner = _make_runner(
        m5_env,
        wiki=wiki,
        gateway=_FakeGateway(script),
        settings=_make_settings(FAST_LIGHT_JUDGE_ENABLED=False),
    )
    with pytest.raises(ValueError, match="a bug"):
        await runner(_exec_ctx(m5_env, row))
    assert len(script.prompts["analyze"]) == 1


_K2 = _page(11, "K2", "K2 is 8,611 metres tall.")
_EVEREST = _page(12, "Mount Everest", "Mount Everest is 8,849 metres tall.")
_HEIGHTS = "How tall are K2 and Mount Everest?"
_EVEREST_GAP = {
    "sub_question_id": "",
    "kind": "no_evidence",
    "detail": "Mount Everest: the passages do not give its height.",
}
_HALF_ANSWER = _answer(("K2 is 8,611 metres tall.", "E1"), gaps=[_EVEREST_GAP])
_FULL_ANSWER = _answer(
    ("K2 is 8,611 metres tall.", "E1"), ("Mount Everest is 8,849 metres tall.", "E2")
)


def _heights_wiki(**over: Any) -> _FakeWikimedia:
    """The first search finds K2 only; searching for "Mount Everest" finds Everest too."""
    return _FakeWikimedia(
        **(
            {
                "search_candidates": [_K2[0]],
                "results": {"Mount Everest": [_K2[0], _EVEREST[0]]},
                "articles": {11: _K2[2], 12: _EVEREST[2]},
            }
            | over
        )
    )


async def test_fast_mode_looks_for_another_article_when_the_draft_misses_a_part(
    m5_env: dict[str, Any],
) -> None:
    wiki = _heights_wiki()
    script = _Script(analyze=_analysis(), write=[_HALF_ANSWER, _FULL_ANSWER])
    detail = await _run(m5_env, wiki, script, question=_HEIGHTS, mode="fast")
    assert wiki.search_calls == ["first query", "Mount Everest"]
    assert wiki.fetch_calls == [11, 12]
    assert "8,849 metres" not in script.prompts["write"][0]
    assert "8,849 metres" in script.prompts["write"][1]
    assert detail["status"] == "completed"
    assert detail["answer"]["gaps"] == []


async def test_fast_mode_does_no_extra_work_when_the_first_draft_is_complete(
    m5_env: dict[str, Any],
) -> None:
    wiki = _heights_wiki()
    script = _Script(analyze=_analysis(), write=_answer(("K2 is 8,611 metres tall.", "E1")))
    await _run(m5_env, wiki, script, question="How tall is K2?", mode="fast")
    assert wiki.search_calls == ["first query"]
    assert {stage: len(p) for stage, p in script.prompts.items()} == {"analyze": 1, "write": 1}


async def test_fast_mode_searches_again_when_nothing_was_found(m5_env: dict[str, Any]) -> None:
    wiki = _heights_wiki(search_candidates=[])
    script = _Script(
        analyze=_analysis(),
        write=[
            _answer(gaps=[_EVEREST_GAP]),
            _answer(("Mount Everest is 8,849 metres tall.", "E2")),
        ],
    )
    await _run(m5_env, wiki, script, question="How tall is Mount Everest?", mode="fast")
    assert wiki.search_calls == ["first query", "Mount Everest"]
    assert 12 in wiki.fetch_calls


async def test_fast_mode_has_one_extra_round_at_most(m5_env: dict[str, Any]) -> None:
    others = [_page(13, "Lhotse", "Lhotse is tall."), _page(14, "Makalu", "Makalu is tall.")]
    wiki = _heights_wiki(
        results={"Mount Everest": [_EVEREST[0], *(p[0] for p in others)]},
        articles={11: _K2[2], 12: _EVEREST[2], 13: others[0][2], 14: others[1][2]},
    )
    script = _Script(
        analyze=_analysis(),
        write=_HALF_ANSWER,
        pick_articles=[{"page_ids": [12], "reason": ""}, {"page_ids": [13], "reason": ""}],
    )
    detail = await _run(m5_env, wiki, script, question=_HEIGHTS, mode="fast")
    assert wiki.fetch_calls == [11, 12]
    assert detail["budget"]["searches_used"] == 2
    assert len(script.prompts["write"]) == 2
    assert detail["status"] == "completed_with_gaps"


async def test_extra_round_never_picks_an_article_that_failed(m5_env: dict[str, Any]) -> None:
    summits = _page(13, "Eight-thousander", "Mount Everest is the tallest at 8,849 metres.")
    wiki = _heights_wiki(
        search_candidates=[_K2[0], _EVEREST[0]],
        results={"Mount Everest": [_EVEREST[0], summits[0]]},
        articles={11: _K2[2], 13: summits[2]},
        fail_page_ids={12},
    )
    script = _Script(analyze=_analysis(), write=[_HALF_ANSWER, _FULL_ANSWER])
    await _run(m5_env, wiki, script, question=_HEIGHTS, mode="fast")
    assert sorted(wiki.fetch_calls) == [11, 12, 13]


@pytest.mark.parametrize("problem", [{"results": {}}, {"fail_page_ids": {12}}])
async def test_first_draft_is_kept_when_the_extra_round_reads_nothing_new(
    m5_env: dict[str, Any], problem: dict[str, Any]
) -> None:
    wiki = _heights_wiki(**problem)
    script = _Script(analyze=_analysis(), write=[_HALF_ANSWER, ValueError("must not write again")])
    detail = await _run(m5_env, wiki, script, question=_HEIGHTS, mode="fast")
    assert len(wiki.search_calls) == 2
    assert detail["status"] == "completed_with_gaps"
    assert len(detail["answer"]["citations"]) == 1


async def test_extra_round_reads_nothing_when_no_candidate_fits(m5_env: dict[str, Any]) -> None:
    films = [_page(30 + i, f"K2 film {i}", f"K2 film {i} is a movie.") for i in range(4)]
    wiki = _heights_wiki(results={"Mount Everest": [f[0] for f in films]})
    script = _Script(
        analyze=_analysis(), write=_HALF_ANSWER, pick_articles={"page_ids": [], "reason": "none"}
    )
    await _run(m5_env, wiki, script, question=_HEIGHTS, mode="fast")
    assert wiki.fetch_calls == [11]
    assert "Mount Everest: the passages do not" in script.prompts["pick_articles"][0]


async def test_first_round_leaves_a_fetch_for_the_extra_round(m5_env: dict[str, Any]) -> None:
    pages = [_K2, _page(21, "K1", "K1 is a mountain."), _page(22, "K3", "K3 is a mountain.")]
    wiki = _heights_wiki(
        search_candidates=[p[0] for p in pages],
        articles={12: _EVEREST[2], **{p[0].page_id: p[2] for p in pages}},
        results={"Mount Everest": [_EVEREST[0]]},
    )
    script = _Script(
        analyze=_analysis(),
        write=[_HALF_ANSWER, _FULL_ANSWER],
        pick_articles=[
            {"page_ids": [11, 21, 22], "reason": "all of them"},
            {"page_ids": [12], "reason": "the missing part"},
        ],
    )
    await _run(m5_env, wiki, script, question=_HEIGHTS, mode="fast")
    assert sorted(wiki.fetch_calls[:2]) == [11, 21]
    assert wiki.fetch_calls[2:] == [12]


async def test_no_extra_round_without_fetches_left(m5_env: dict[str, Any]) -> None:
    pages = [_K2, _page(21, "K1", "K1 is a mountain."), _page(22, "K3", "K3 is a mountain.")]
    wiki = _heights_wiki(
        search_candidates=[p[0] for p in pages],
        lookup_entries=[p[1] for p in pages],
        articles={p[0].page_id: p[2] for p in pages},
    )
    script = _Script(
        analyze=_analysis(question_type="comparison", candidate_titles=["K2", "K1", "K3"]),
        write=_HALF_ANSWER,
    )
    await _run(m5_env, wiki, script, question=_HEIGHTS, mode="fast")
    assert sorted(wiki.fetch_calls) == [11, 21, 22]
    assert wiki.search_calls == ["first query"]


async def test_crash_in_the_extra_round_does_not_repeat_its_searches_or_fetches(
    m5_env: dict[str, Any],
) -> None:
    wiki = _heights_wiki()
    script = _Script(
        analyze=_analysis(), write=[_HALF_ANSWER, ValueError("worker died"), _FULL_ANSWER]
    )
    runner = _make_runner(
        m5_env,
        wiki=wiki,
        gateway=_FakeGateway(script),
        settings=_make_settings(FAST_LIGHT_JUDGE_ENABLED=False),
    )
    row = await _submit_and_admit(
        m5_env["app_pool"], m5_env["ctx"], question=_HEIGHTS, mode="fast", interactive=False
    )
    with pytest.raises(ValueError, match="worker died"):
        await runner(_exec_ctx(m5_env, row))
    async with m5_env["app_pool"].connection() as conn:
        await run_queue.requeue_run_on_drain(conn, run_id=row["id"], worker_id="w-test")
        again = await run_queue.admit_next_run(conn, worker_id="w-test")
        await conn.commit()
    assert again is not None
    await runner(_exec_ctx(m5_env, again))
    detail = await _detail(m5_env, row["id"])
    assert detail["status"] == "completed"
    assert wiki.search_calls == ["first query", "Mount Everest"]
    assert wiki.fetch_calls == [11, 12]
    assert (detail["budget"]["searches_used"], detail["budget"]["fetches_used"]) == (2, 2)


async def test_dropped_claims_of_a_replaced_draft_do_not_count(m5_env: dict[str, Any]) -> None:
    first = _answer(
        ("K2 is 8,611 metres tall.", "E1"),
        ("K2 is tall.", "E1"),
        ("K2 is high.", "E1"),
        ("K2 was climbed in 1954.", ""),
        gaps=[_EVEREST_GAP],
    )
    script = _Script(analyze=_analysis(), write=[first, _FULL_ANSWER])
    detail = await _run(m5_env, _heights_wiki(), script, question=_HEIGHTS, mode="fast")
    assert detail["status"] == "completed"


async def test_uncited_fact_is_dropped_even_if_the_writer_calls_it_immaterial(
    m5_env: dict[str, Any],
) -> None:
    answer = _answer(("Go was designed at Google.", "E1"), ("Go was released in 1995.", ""))
    answer["sections"][0]["claims"][1]["material"] = False
    answer["summary"] = "Go was designed at Google. It was released in 1995."
    script = _Script(analyze=_analysis(), write=answer)
    detail = await _run(m5_env, _go_wiki(), script, question="Who designed Go?", mode="fast")
    texts = [c["text"] for s in detail["answer"]["sections"] for c in s["claims"]]
    assert texts == ["Go was designed at Google."]
    assert detail["answer"]["summary"] == "Go was designed at Google."


async def test_unexpected_search_error_is_settled_and_the_run_goes_on(
    m5_env: dict[str, Any],
) -> None:
    wiki = _go_wiki()

    async def broken_search(_query: str, **_kwargs: Any) -> SearchResult:
        raise RuntimeError("bug in the client")

    wiki.search = broken_search  # type: ignore[method-assign, assignment]
    script = _Script(analyze=_analysis(), write=_answer())
    detail = await _run(m5_env, wiki, script, question="Who designed Go?", mode="fast")
    assert detail["status"] == "completed_with_gaps"
    async with m5_env["app_pool"].connection() as conn:
        cur = await conn.execute(
            "SELECT DISTINCT state FROM budget_ledger WHERE run_id = %s AND kind = 'search'",
            (detail["run_id"],),
        )
        assert [r["state"] for r in await cur.fetchall()] == ["failed"]


class _WatchedBackend(_DeterministicBackend):
    """Notes how many pooled connections are in use during a query embedding."""

    def __init__(self, pool: Any, *, broken: bool = False) -> None:
        super().__init__()
        self._pool = pool
        self._broken = broken
        self.connections_in_use: list[int] = []

    async def aembed_query(self, text: str, *_args: Any, **_kwargs: Any) -> list[float]:
        stats = self._pool.get_stats()
        self.connections_in_use.append(stats["pool_size"] - stats["pool_available"])
        if self._broken:
            raise ConnectionError("embedding provider down")
        return self._vec(text)


@pytest.mark.parametrize("broken", [False, True])
async def test_query_embedding_holds_no_connection_and_may_fail(
    m5_env: dict[str, Any], broken: bool
) -> None:
    script = _Script(analyze=_analysis(), write=_answer(("Go was designed at Google.", "E1")))
    runner = _make_runner(
        m5_env,
        wiki=_go_wiki(),
        gateway=_FakeGateway(script),
        settings=_make_settings(FAST_LIGHT_JUDGE_ENABLED=False),
    )
    backend = _WatchedBackend(m5_env["app_pool"], broken=broken)
    runner._deps.embeddings._backend = backend
    row = await _submit_and_admit(
        m5_env["app_pool"], m5_env["ctx"], question="Who designed Go?", mode="fast"
    )
    await runner(_exec_ctx(m5_env, row))
    assert backend.connections_in_use == [0]
    detail = await _detail(m5_env, row["id"])
    assert detail["status"] == "completed"
    assert len(detail["answer"]["citations"]) == 1


async def test_waiting_for_another_run_reading_the_article_is_shown(
    m5_env: dict[str, Any],
) -> None:
    deps = _make_runner(m5_env, wiki=_go_wiki(), gateway=_FakeGateway(_Script()))._deps
    row = await _submit_and_admit(
        m5_env["app_pool"], m5_env["ctx"], question="Who designed Go?", mode="fast"
    )

    class _BusyArticle:
        async def ensure_article(self, *, on_waiting: Any = None, **_kwargs: Any) -> Any:
            await on_waiting(501)
            raise RuntimeError("the rest does not matter here")

    deps.ingestion = _BusyArticle()  # type: ignore[assignment]
    candidate = {"page_id": 501, "title": "Go", "latest_rev_id": 501, "url": "u"}
    await fetch_article(
        deps, run_id=row["id"], page_id=501, title=None, candidates=[candidate]
    )
    waiting = [e for e in await _events(m5_env, row["id"]) if e["event_type"] == "article.waiting"]
    assert [(e["visibility"], e["headline"]) for e in waiting] == [
        ("detail", "Another research run is reading 'Go'")
    ]
