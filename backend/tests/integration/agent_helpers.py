"""Shared setup: a run of the research graph with scripted model answers and Wikipedia pages."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.runner import AgentRunner
from wikiwoowoo.core.config import Settings
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import run_queue, run_submission
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.llm.gateway import GatewayResult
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


class HashEmbeddingBackend:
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


class FakeWikimedia:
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


class FakeGateway:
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


def make_article(page_id: int, title: str, rev_id: int, text: str) -> ExtractedArticle:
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


def make_agent_settings(**overrides: Any) -> Settings:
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


def make_page(page_id: int, title: str, text: str) -> tuple[SearchCandidate, LookupEntry, Any]:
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
    return hit, entry, make_article(page_id, title, page_id, text)


def make_analysis(**over: Any) -> dict[str, Any]:
    return {
        "question_type": "simple",
        "ambiguity_suspected": False,
        "subject_term": "",
        "candidate_titles": [],
        "first_query": "first query",
        "out_of_scope": False,
        "out_of_scope_reason": "",
    } | over


def make_decision(action: str, **over: Any) -> dict[str, Any]:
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


def make_answer(*claims: tuple[str, str], **over: Any) -> dict[str, Any]:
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


def make_verdict(verdict: str = "pass", *claim_verdicts: str, **over: Any) -> dict[str, Any]:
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


ONE_SUB_QUESTION = {"sub_questions": [{"sq_id": "sq1", "text": "Sub question", "queries": []}]}


class ScriptedModel:
    """Gateway handler: per call key (or stage) a payload, an exception, or a list of them."""

    def __init__(self, **replies: Any) -> None:
        self._replies = {"decompose": ONE_SUB_QUESTION, "judge": make_verdict()} | replies
        self.prompts: dict[str, list[str]] = {}

    def __call__(self, stage: str, call_key: str, msgs: list[Any]) -> Any:
        name = "score" if call_key == "analyze:score" else stage
        self.prompts.setdefault(name, []).append(str(msgs[1].content))
        reply = self._replies[name]
        if isinstance(reply, list):
            return reply.pop(0) if len(reply) > 1 else reply[0]
        return reply


async def run_question(
    env: dict[str, Any],
    wiki: FakeWikimedia,
    script: ScriptedModel,
    *,
    question: str,
    mode: str,
    interactive: bool = False,
    **settings: Any,
) -> dict[str, Any]:
    """Run one question to its end (or its clarification pause) and return the run detail."""
    runner = make_runner(
        env,
        wiki=wiki,
        gateway=FakeGateway(script),
        settings=make_agent_settings(**({"FAST_LIGHT_JUDGE_ENABLED": False} | settings)),
    )
    row = await submit_and_admit(
        env["app_pool"], env["ctx"], question=question, mode=mode, interactive=interactive
    )
    await runner(execution_context(env, row))
    return await load_detail(env, row["id"])


async def load_detail(env: dict[str, Any], run_id: Any) -> dict[str, Any]:
    async with env["app_pool"].connection() as conn:
        detail: dict[str, Any] = await runs_repo.get_run_detail(conn, env["ctx"], run_id)
    return detail


async def load_events(env: dict[str, Any], run_id: Any) -> list[dict[str, Any]]:
    async with env["app_pool"].connection() as conn:
        cur = await conn.execute(
            "SELECT type AS event_type, visibility, headline, payload FROM run_events "
            "WHERE run_id = %s ORDER BY seq",
            (run_id,),
        )
        return [dict(r) for r in await cur.fetchall()]


async def submit_and_admit(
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


def make_runner(
    env: dict[str, Any],
    *,
    wiki: FakeWikimedia,
    gateway: FakeGateway,
    settings: Settings | None = None,
) -> AgentRunner:
    cfg = settings or make_agent_settings()
    embeddings = EmbeddingClient(backend=HashEmbeddingBackend(1536))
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


def execution_context(
    env: dict[str, Any], run_row: dict[str, Any], worker_id: str = "w-test"
) -> RunExecutionContext:
    import asyncio

    return RunExecutionContext(
        run_id=run_row["id"],
        worker_id=worker_id,
        run_row=run_row,
        pool=env["app_pool"],
        settings=make_agent_settings(),
        cancel_event=asyncio.Event(),
    )


COMPANY = make_page(1, "Apple Inc.", "Apple Inc. is a technology company founded in 1976.")
FRUIT = make_page(2, "Apple", "An apple is an edible fruit grown on trees.")


def apple_wiki() -> FakeWikimedia:
    # The search only finds the company; the fruit is known from the title lookup alone.
    return FakeWikimedia(
        search_candidates=[COMPANY[0]],
        lookup_entries=[COMPANY[1], FRUIT[1]],
        articles={1: COMPANY[2], 2: FRUIT[2]},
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


GO = make_page(501, "Go", "Go is a programming language designed at Google in 2009.")


def go_wiki(**over: Any) -> FakeWikimedia:
    return FakeWikimedia(**({"search_candidates": [GO[0]], "articles": {501: GO[2]}} | over))


WRITTEN = (("Go was designed at Google.", "E1"), ("Go is from 1995.", "E1"))
