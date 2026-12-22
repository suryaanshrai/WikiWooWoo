"""Scripted Wikipedia, models and embeddings around the real agent, for evals and tests."""

from __future__ import annotations

import hashlib
import inspect
import re
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.overview import OverviewOutput
from wikiwoowoo.agent.runner import AgentRunner
from wikiwoowoo.agent.schemas import (
    AmbiguityScoreOutput,
    AnalyzeInitialOutput,
    AnswerDraft,
    DecideActionOutput,
    DecomposeOutput,
    JudgeVerdict,
)
from wikiwoowoo.core.config import Settings
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.llm.embeddings import DEFAULT_EMBEDDING_DIMENSIONS, EmbeddingClient, l2_normalize
from wikiwoowoo.llm.gateway import GatewayResult, ModelGateway
from wikiwoowoo.llm.presets import load_presets_config
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.llm.usage import TokenUsage
from wikiwoowoo.retrieval.strategies import HybridRrfRetriever
from wikiwoowoo.sources.extractor import ExtractedArticle, ExtractedSection
from wikiwoowoo.sources.wiki_http import WikimediaError
from wikiwoowoo.sources.wikimedia import FetchResult, LookupEntry, SearchCandidate, SearchResult

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"


class FakeEmbeddings:
    """Texts that share words get similar vectors, without calling a provider."""

    def _vec(self, text: str) -> list[float]:
        vec = [0.0] * DEFAULT_EMBEDDING_DIMENSIONS
        for word in re.findall(r"[a-z0-9]+", text.lower()) or ["empty"]:
            digest = hashlib.sha256(word.encode("utf-8")).digest()
            vec[int.from_bytes(digest[:4], "big") % len(vec)] += 1.0
        return l2_normalize(vec)

    async def aembed_documents(
        self, texts: list[str], *_args: Any, **_kwargs: Any
    ) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    async def aembed_query(self, text: str, *_args: Any, **_kwargs: Any) -> list[float]:
        return self._vec(text)


class FakeWikimedia:
    """Knows only its script; ``unscripted`` lists the other things it was asked for.

    The agent treats a failed search or fetch as a normal outcome, so an error is not enough.
    """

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
        self.unscripted: list[str] = []
        self._candidates = search_candidates
        self._lookup_entries = lookup_entries or []
        self._articles = articles or {}
        self._fail_page_ids = fail_page_ids or set()

    async def search(self, query: str, **_kwargs: Any) -> SearchResult:
        self.search_calls.append(query)
        found = self._results.get(query, self._candidates)
        if found is None:
            self.unscripted.append(f"search {query!r}")
            found = []
        return SearchResult(query=query, route="action", candidates=tuple(found))

    async def lookup_titles(self, titles: list[str], **_kwargs: Any) -> list[LookupEntry]:
        self.lookup_calls.append(list(titles))
        found = [e for e in self._lookup_entries if e.requested_title in titles]
        unknown = set(titles) - {e.requested_title for e in found}
        self.unscripted += [f"title {title!r}" for title in sorted(unknown)]
        return found

    async def fetch_article(self, *, page_id: int, **_kwargs: Any) -> FetchResult:
        self.fetch_calls.append(page_id)
        if page_id in self._fail_page_ids:
            raise WikimediaError("upstream_error", f"Simulated failure for {page_id}")
        if page_id not in self._articles:
            self.unscripted.append(f"article {page_id}")
        return FetchResult(article=self._articles[page_id], raw_html=b"<html></html>")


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
        "parts": [],
        "standalone_question": "",
        "out_of_scope": False,
        "out_of_scope_reason": "",
    } | over


def make_meanings(*meanings: tuple[str, int, float], resolved: bool = False) -> dict[str, Any]:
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


def make_decision(action: str, **over: Any) -> dict[str, Any]:
    return {
        "action": action,
        "query": "",
        "page_ids": [],
        "coverage": [],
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


def cite_by_title(*claims: tuple[str, str], **over: Any) -> Callable[[str], dict[str, Any]]:
    """Like ``make_answer`` with ``(text, article title)``: the labels depend on the lookup."""

    def reply(prompt: str) -> dict[str, Any]:
        passages = re.findall(r'<passage label="(E\d+)" title="([^"]+)"', prompt)
        labels = {title: label for label, title in reversed(passages)}
        return make_answer(*((text, labels[title]) for text, title in claims), **over)

    return reply


ONE_SUB_QUESTION = {"sub_questions": [{"sq_id": "sq1", "text": "Sub question", "queries": []}]}


class ScriptedModel:
    """Gateway handler: per call key (or stage) a payload, an exception, or a list of them.

    A payload can also be a function of the prompt. A stage without a reply is an error.
    """

    def __init__(self, **replies: Any) -> None:
        self._replies = {"decompose": ONE_SUB_QUESTION, "judge": make_verdict()} | replies
        self.prompts: dict[str, list[str]] = {}

    def __call__(self, stage: str, call_key: str, msgs: list[Any]) -> Any:
        name = "score" if call_key == "analyze:score" else stage
        self.prompts.setdefault(name, []).append(str(msgs[1].content))
        reply = self._replies[name]
        if isinstance(reply, list):
            reply = reply.pop(0) if len(reply) > 1 else reply[0]
        if isinstance(reply, Exception):
            raise reply
        return reply(self.prompts[name][-1]) if callable(reply) else reply


_STAGE_OF_SCHEMA: dict[type[Any], str] = {
    AnalyzeInitialOutput: "analyze",
    AmbiguityScoreOutput: "score",
    DecomposeOutput: "decompose",
    DecideActionOutput: "decide",
    AnswerDraft: "write",
    JudgeVerdict: "judge",
    OverviewOutput: "overview",
}


def scripted_provider_gateway(
    app_pool: Any, script: Callable[[str, str, list[Any]], Any]
) -> ModelGateway:
    """The production gateway and its cost ledger; only the provider call is scripted."""

    class _Model:
        def with_structured_output(self, schema: type[Any], **_kwargs: Any) -> Any:
            async def reply(messages: list[Any]) -> dict[str, Any]:
                usage = {"input_tokens": 1000, "output_tokens": 1000, "total_tokens": 2000}
                payload = script(_STAGE_OF_SCHEMA[schema], "", messages)
                if inspect.isawaitable(payload):  # a scripted reply may take its time
                    payload = await payload
                parsed = schema.model_validate(payload)
                return {
                    "raw": AIMessage(content=parsed.model_dump_json(), usage_metadata=usage),
                    "parsed": parsed,
                    "parsing_error": None,
                }

            return RunnableLambda(reply)

    return ModelGateway(
        presets=load_presets_config(CONFIG_DIR / "model-presets.yaml"),
        pricing=load_pricing_config(CONFIG_DIR / "pricing.yaml"),
        db_pool=app_pool,
        model_builder=lambda *_a, **_k: _Model(),
    )


def make_runner(
    env: dict[str, Any],
    *,
    wiki: FakeWikimedia,
    gateway: FakeGateway | ModelGateway,
    settings: Settings | None = None,
) -> AgentRunner:
    cfg = settings or make_agent_settings()
    embeddings = EmbeddingClient(backend=FakeEmbeddings())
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
