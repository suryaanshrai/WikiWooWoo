"""AgentRunner bridging M4 RunWorker and compiled LangGraph graphs (M5)."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from decimal import Decimal
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from wikiwoowoo.agent.graphs import build_detailed_graph, build_fast_graph
from wikiwoowoo.agent.state import FLOW_VERSION
from wikiwoowoo.agent.tools import AgentDeps
from wikiwoowoo.core.config import Settings
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.llm.errors import InvalidModelOutputError, ProviderUnavailableError
from wikiwoowoo.llm.gateway import ModelGateway, make_embedding_usage_recorder
from wikiwoowoo.llm.presets import load_presets_config
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.llm.tracing import LangfuseTracer
from wikiwoowoo.retrieval.strategies import build_retriever
from wikiwoowoo.sources.limiter import WikiLimiter
from wikiwoowoo.sources.tavily import TavilySearchClient, reserve_tavily_credit
from wikiwoowoo.sources.wikimedia import WikimediaClient
from wikiwoowoo.worker.runner import RunExecutionContext

logger = get_logger(__name__)

RECURSION_LIMIT = 60


def _build_initial_state(
    run_row: dict[str, Any],
    *,
    clarification_answer: dict[str, Any] | None = None,
    interpretation: str | None = None,
) -> dict[str, Any]:
    state: dict[str, Any] = {
        "run_id": str(run_row["id"]),
        "user_id": str(run_row["user_id"]),
        "chat_id": str(run_row["chat_id"]),
        "mode": str(run_row["mode"]),
        "flow_version": FLOW_VERSION,
        "question": str(run_row["question"]),
        "interactive": bool(run_row["interactive"]),
        "preset_id": str(run_row["preset_id"]),
        "models": dict(run_row["models"]) if isinstance(run_row.get("models"), dict) else {},
        "candidates": [],
        "article_outcomes": [],
        "evidence_labels": [],
    }
    if clarification_answer is not None:
        state["clarification_answer"] = clarification_answer
    if interpretation:
        state["interpretation"] = interpretation
    return state


def _extract_clarification_reply(
    raw_answer: Any, raw_options: Any
) -> tuple[dict[str, Any], str | None]:
    ans = raw_answer if isinstance(raw_answer, dict) else {}
    opt_id = ans.get("option_id")
    free_text = ans.get("free_text")
    label = ans.get("label")
    reply: dict[str, Any] = {
        "option_id": str(opt_id) if opt_id is not None else None,
        "free_text": str(free_text) if free_text is not None else None,
    }
    interp: str | None = str(label) if label else None
    if interp is None and opt_id and isinstance(raw_options, dict):
        for item in raw_options.get("items") or []:
            if isinstance(item, dict) and str(item.get("option_id")) == str(opt_id):
                interp = str(item.get("label") or opt_id)
                break
    if interp is None and free_text:
        interp = str(free_text).strip()
    return reply, interp


def _extract_interrupt_payload(part: Any) -> dict[str, Any] | None:
    if not isinstance(part, dict):
        return None
    interrupts = part.get("interrupts")
    if not interrupts:
        return None
    first = interrupts[0]
    val = getattr(first, "value", None)
    if isinstance(val, dict):
        return val
    if isinstance(first, dict) and isinstance(first.get("value"), dict):
        return dict(first["value"])
    return None


def _is_checkpoint_compat_error(exc: BaseException) -> bool:
    """Detect deserialization/schema errors when resuming across deploys."""
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if any(
        token in name
        for token in ("msgpack", "unpickl", "deserial", "typed", "decode", "valueerror")
    ):
        return True
    if any(
        token in msg
        for token in ("not allowed", "strict msgpack", "checkpoint", "flow_version", "missing key")
    ):
        return True
    return False


class AgentRunner:
    """Executes queued/resumed runs through compiled fast and detailed LangGraph graphs."""

    def __init__(
        self,
        deps: AgentDeps,
        *,
        checkpointer: Any,
        recursion_limit: int = RECURSION_LIMIT,
    ) -> None:
        self._deps = deps
        self._checkpointer = checkpointer
        self._recursion_limit = recursion_limit
        self._deps.checkpointer = checkpointer
        self._fast_graph = build_fast_graph(deps, checkpointer=checkpointer)
        self._detailed_graph = build_detailed_graph(deps, checkpointer=checkpointer)

    def _select_graph(self, mode: str) -> Any:
        return self._detailed_graph if mode == "detailed" else self._fast_graph

    async def _load_clarification_row(self, run_id: uuid.UUID) -> dict[str, Any] | None:
        async with self._deps.pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT status, options, answer
                FROM clarifications
                WHERE run_id = %s
                """,
                (run_id,),
            )
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    async def _delete_thread(self, run_id: uuid.UUID) -> None:
        if hasattr(self._checkpointer, "adelete_thread"):
            with suppress(Exception):
                await self._checkpointer.adelete_thread(str(run_id))
                return
        async with self._deps.pool.connection() as conn:
            await runs_repo.delete_checkpoint_thread(conn, run_id)
            await conn.commit()

    def _build_run_config(
        self,
        ctx: RunExecutionContext,
        *,
        trace_handler: Any | None,
    ) -> dict[str, Any]:
        # recursion_limit MUST be a top-level key (pitfalls.md 5.7).
        cfg: dict[str, Any] = {
            "configurable": {
                "thread_id": str(ctx.run_id),
                "worker_id": ctx.worker_id,
            },
            "recursion_limit": self._recursion_limit,
        }
        if self._deps.tracer is not None:
            cfg["metadata"] = self._deps.tracer.trace_metadata(
                run_id=ctx.run_id,
                chat_id=uuid.UUID(str(ctx.run_row["chat_id"])),
                user_id=uuid.UUID(str(ctx.run_row["user_id"])),
                mode=str(ctx.run_row["mode"]),
                preset_id=str(ctx.run_row["preset_id"]),
                flow_version=FLOW_VERSION,
            )
        if trace_handler is not None:
            cfg["callbacks"] = [trace_handler]
        return cfg

    async def _stream_graph(
        self,
        graph: Any,
        graph_input: Any,
        config: dict[str, Any],
        ctx: RunExecutionContext,
    ) -> bool:
        """Stream graph until completion or interrupt. Returns True if paused."""
        async for part in graph.astream(
            graph_input,
            config,
            stream_mode="values",
            durability="sync",
            version="v2",
        ):
            if ctx.cancel_event.is_set():
                raise asyncio.CancelledError()
            intr = _extract_interrupt_payload(part)
            if intr is not None:
                async with self._deps.pool.connection() as conn:
                    await runs_repo.pause_for_clarification(
                        conn,
                        run_id=ctx.run_id,
                        worker_id=ctx.worker_id,
                        prompt=str(intr.get("prompt") or "Please clarify your question."),
                        options=list(intr.get("options") or []),
                        allow_free_text=bool(intr.get("allow_free_text", True)),
                        ttl=self._deps.settings.CLARIFICATION_TTL,
                    )
                    await conn.commit()
                return True
        return False

    async def _safe_fail(
        self,
        ctx: RunExecutionContext,
        *,
        end_reason: str,
        code: str,
        message: str,
    ) -> None:
        async with self._deps.pool.connection() as conn:
            await runs_repo.fail_run(
                conn,
                run_id=ctx.run_id,
                end_reason=end_reason,  # type: ignore[arg-type]
                error_payload={"code": code, "message": message},
                worker_id=ctx.worker_id,
                browser_ack_seconds=self._deps.settings.BROWSER_ACK_SECONDS,
            )
            await conn.commit()

    async def __call__(self, ctx: RunExecutionContext) -> None:
        """Execute a run admitted by ``RunWorker``."""
        mode = str(ctx.run_row.get("mode") or "fast")
        prev_reason = str(
            ctx.run_row.get("previous_queued_reason") or ctx.run_row.get("queued_reason") or "new"
        )
        graph = self._select_graph(mode)

        trace_handler: Any | None = None
        if self._deps.tracer is not None:
            trace_handler = self._deps.tracer.create_callback_handler(
                run_id=ctx.run_id,
                chat_id=uuid.UUID(str(ctx.run_row["chat_id"])),
                user_id=uuid.UUID(str(ctx.run_row["user_id"])),
                mode=mode,
                preset_id=str(ctx.run_row["preset_id"]),
                flow_version=FLOW_VERSION,
            )
        config = self._build_run_config(ctx, trace_handler=trace_handler)

        try:
            if prev_reason == "resume_clarification":
                clar = await self._load_clarification_row(ctx.run_id)
                reply, interp = _extract_clarification_reply(
                    clar.get("answer") if clar else None,
                    clar.get("options") if clar else None,
                )
                try:
                    snap = await graph.aget_state(config)
                    vals = getattr(snap, "values", None) or {}
                    cp_flow = vals.get("flow_version")
                    if not getattr(snap, "next", None) or (
                        cp_flow is not None and int(cp_flow) != FLOW_VERSION
                    ):
                        raise ValueError(
                            "Incompatible or missing checkpoint for clarification resume"
                        )
                    await self._stream_graph(graph, Command(resume=reply), config, ctx)
                except Exception as exc:
                    if not _is_checkpoint_compat_error(exc):
                        raise
                    logger.warning(
                        "clarification_resume_deploy_fallback",
                        run_id=str(ctx.run_id),
                        error_type=type(exc).__name__,
                    )
                    await self._delete_thread(ctx.run_id)
                    fresh = _build_initial_state(
                        ctx.run_row,
                        clarification_answer=reply,
                        interpretation=interp,
                    )
                    await self._stream_graph(graph, fresh, config, ctx)
            elif prev_reason in ("resume_crash", "resume_drain"):
                resumed = False
                try:
                    snap = await graph.aget_state(config)
                    vals = getattr(snap, "values", None) or {}
                    cp_flow = vals.get("flow_version")
                    if getattr(snap, "next", None) and (
                        cp_flow is None or int(cp_flow) == FLOW_VERSION
                    ):
                        await self._stream_graph(graph, None, config, ctx)
                        resumed = True
                except Exception as exc:
                    if not _is_checkpoint_compat_error(exc):
                        raise
                    logger.warning(
                        "crash_resume_checkpoint_incompatible",
                        run_id=str(ctx.run_id),
                        error_type=type(exc).__name__,
                    )
                if not resumed:
                    await self._delete_thread(ctx.run_id)
                    fresh = _build_initial_state(ctx.run_row)
                    await self._stream_graph(graph, fresh, config, ctx)
            else:
                # Fresh run: always pass a state dict, never Command (pitfalls.md 6.10).
                fresh = _build_initial_state(ctx.run_row)
                await self._stream_graph(graph, fresh, config, ctx)
        except asyncio.CancelledError:
            raise
        except ProviderUnavailableError as exc:
            await self._safe_fail(
                ctx,
                end_reason="provider_unavailable",
                code="provider_unavailable",
                message=str(exc) or "All configured AI providers are unavailable.",
            )
        except InvalidModelOutputError as exc:
            await self._safe_fail(
                ctx,
                end_reason="invalid_model_output",
                code="invalid_model_output",
                message=str(exc) or "Model returned invalid structured output.",
            )
        except GraphRecursionError:
            await self._safe_fail(
                ctx,
                end_reason="internal_error",
                code="recursion_limit_exceeded",
                message="Research exceeded the maximum step limit.",
            )
        finally:
            if self._deps.tracer is not None:
                self._deps.tracer.flush_safely()


def build_default_agent_runner(
    *,
    app_pool: Any,
    cp_pool: Any,
    db_url: str,
    settings: Settings,
) -> tuple[AgentRunner, WikimediaClient]:
    """Assemble production ``AgentRunner`` wired to Postgres, Wikimedia, Gateway, Langfuse."""
    presets = load_presets_config(settings.MODEL_PRESETS_PATH)
    pricing = load_pricing_config(settings.PRICING_CONFIG_PATH)

    tavily_key = (
        settings.secrets.tavily_api_key.get_secret_value()
        if settings.secrets.tavily_api_key is not None
        else None
    )
    tavily_client: TavilySearchClient | None = None
    tavily_credit_check = None
    if settings.TAVILY_FALLBACK_ENABLED and tavily_key:
        tavily_client = TavilySearchClient(
            api_key=tavily_key,
            daily_credit_cap=settings.TAVILY_DAILY_CREDIT_CAP,
        )

        async def _check_tavily_credit() -> bool:
            async with app_pool.connection() as conn:
                allowed = await reserve_tavily_credit(
                    conn, daily_cap=settings.TAVILY_DAILY_CREDIT_CAP
                )
                await conn.commit()
                return allowed

        tavily_credit_check = _check_tavily_credit

    limiter = WikiLimiter(
        app_pool,
        db_url=db_url,
        rate_per_min=settings.WIKIMEDIA_RATE_PER_MIN,
    )
    wikimedia = WikimediaClient(
        user_agent_contact=settings.WIKIMEDIA_USER_AGENT_CONTACT,
        limiter=limiter,
        tavily_client=tavily_client,
        tavily_credit_check=tavily_credit_check,
        search_candidates=settings.SEARCH_CANDIDATES,
        overview_chars=settings.OVERVIEW_CHARS,
        max_wikitext_bytes=settings.MAX_ARTICLE_WIKITEXT_BYTES,
        max_html_bytes=settings.MAX_ARTICLE_HTML_BYTES,
        tavily_fallback_wait_seconds=float(settings.TAVILY_FALLBACK_WAIT_SECONDS),
    )

    emb_provider = (
        settings.EMBEDDING_MODEL.split(":", 1)[0] if ":" in settings.EMBEDDING_MODEL else "openai"
    )
    emb_key_secret = (
        settings.secrets.gemini_api_key
        if emb_provider in ("google", "google_genai", "gemini")
        else settings.secrets.openai_api_key
    )
    emb_key = emb_key_secret.get_secret_value() if emb_key_secret is not None else ""
    embeddings = EmbeddingClient(
        model_id=settings.EMBEDDING_MODEL,
        dimensions=settings.EMBEDDING_DIMENSIONS,
        api_key=emb_key,
        usage_recorder=make_embedding_usage_recorder(
            db_pool=app_pool,
            pricing=pricing,
            global_daily_cap_usd=Decimal(str(settings.GLOBAL_DAILY_SPEND_CAP_USD)),
        ),
    )

    ingestion = IngestionPipeline(
        pool=app_pool,
        wikimedia=wikimedia,
        embeddings=embeddings,
        db_url=db_url,
        index_ttl=settings.INDEX_TTL,
    )

    retriever_fast = build_retriever(settings.RETRIEVAL_STRATEGY_FAST, embeddings)
    retriever_detailed = build_retriever(settings.RETRIEVAL_STRATEGY_DETAILED, embeddings)

    gateway = ModelGateway(
        presets=presets,
        pricing=pricing,
        secrets=settings.secrets,
        db_pool=app_pool,
        max_concurrency_anthropic=settings.LLM_MAX_CONCURRENCY_ANTHROPIC,
        max_concurrency_openai=settings.LLM_MAX_CONCURRENCY_OPENAI,
        max_concurrency_google=settings.LLM_MAX_CONCURRENCY_GOOGLE,
        global_daily_cap_usd=Decimal(str(settings.GLOBAL_DAILY_SPEND_CAP_USD)),
    )

    lf_pub = (
        settings.secrets.langfuse_public_key.get_secret_value()
        if settings.secrets.langfuse_public_key is not None
        else None
    )
    lf_sec = (
        settings.secrets.langfuse_secret_key.get_secret_value()
        if settings.secrets.langfuse_secret_key is not None
        else None
    )
    tracer = LangfuseTracer(
        enabled=settings.LANGFUSE_ENABLED,
        host=settings.LANGFUSE_HOST,
        public_key=lf_pub,
        secret_key=lf_sec,
    )

    checkpointer = AsyncPostgresSaver(cp_pool)
    deps = AgentDeps(
        pool=app_pool,
        wikimedia=wikimedia,
        ingestion=ingestion,
        embeddings=embeddings,
        retriever_fast=retriever_fast,
        retriever_detailed=retriever_detailed,
        gateway=gateway,
        settings=settings,
        tracer=tracer,
        checkpointer=checkpointer,
    )
    return AgentRunner(deps, checkpointer=checkpointer), wikimedia
