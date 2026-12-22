"""Runs one admitted run through its graph and records how it ended."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from decimal import Decimal
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.detailed_graph import build_detailed_graph
from wikiwoowoo.agent.fast_graph import build_fast_graph
from wikiwoowoo.agent.state import FLOW_VERSION
from wikiwoowoo.core.config import Settings, reveal
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.text import one_line
from wikiwoowoo.db.repos import run_clarifications, run_endings
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.llm import tracing
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.llm.errors import InvalidModelOutputError, ProviderUnavailableError
from wikiwoowoo.llm.factory import load_provider_libraries
from wikiwoowoo.llm.gateway import ModelGateway, make_embedding_usage_recorder
from wikiwoowoo.llm.presets import drop_models_without_key, load_presets_config
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.retrieval.strategies import build_retriever
from wikiwoowoo.sources.limiter import WikiLimiter
from wikiwoowoo.sources.wikimedia import WikimediaClient
from wikiwoowoo.worker.runner import RunExecutionContext

logger = get_logger(__name__)

RECURSION_LIMIT = 60

# Earlier questions of the chat: the newest with answer and gaps, older ones with a summary only.
HISTORY_QUESTIONS = 10
HISTORY_FULL_ANSWERS = 2


def _build_initial_state(
    run_row: dict[str, Any],
    *,
    history: list[dict[str, str]],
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
        "history": history,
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
    """Whether the saved state was written by an older version that this one cannot read."""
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
    def __init__(
        self,
        deps: AgentDeps,
        *,
        checkpointer: Any,
    ) -> None:
        self._deps = deps
        self._checkpointer = checkpointer
        self._deps.checkpointer = checkpointer
        self._fast_graph = build_fast_graph(deps, checkpointer=checkpointer)
        self._detailed_graph = build_detailed_graph(deps, checkpointer=checkpointer)

    @property
    def gateway(self) -> ModelGateway:
        return self._deps.gateway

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

    async def _load_history(self, run_id: uuid.UUID) -> list[dict[str, str]]:
        """What was asked and answered earlier in the chat, oldest first and cut to fit a prompt."""
        async with self._deps.pool.connection() as conn:
            rows = await runs_repo.list_earlier_answers(conn, run_id, limit=HISTORY_QUESTIONS)
        history = []
        for i, row in enumerate(rows):
            answer = gaps = ""
            if i < HISTORY_FULL_ANSWERS:
                sections = row["body"].get("sections", [])
                answer = " ".join(claim["text"] for sec in sections for claim in sec["claims"])
                gaps = "\n".join(f"- {one_line(gap['detail'])[:300]}" for gap in row["gaps"][:5])
            answer = answer[:1500] or row["summary"][:400]
            history.append({"question": row["question"][:300], "answer": answer, "gaps": gaps})
        return history[::-1]

    async def _load_resumable_snapshot(
        self, graph: Any, config: dict[str, Any], run_id: uuid.UUID
    ) -> Any | None:
        """The saved graph state, or None when this version of the code cannot continue it."""
        try:
            snap = await graph.aget_state(config)
        except Exception as exc:
            if not _is_checkpoint_compat_error(exc):
                raise
            logger.warning(
                "resume_checkpoint_incompatible",
                run_id=str(run_id),
                error_type=type(exc).__name__,
            )
            return None
        if not snap.next or snap.values.get("flow_version", FLOW_VERSION) != FLOW_VERSION:
            logger.warning("resume_checkpoint_missing_or_outdated", run_id=str(run_id))
            return None
        return snap

    async def _delete_thread(self, run_id: uuid.UUID) -> None:
        if hasattr(self._checkpointer, "adelete_thread"):
            with suppress(Exception):
                await self._checkpointer.adelete_thread(str(run_id))
                return
        async with self._deps.pool.connection() as conn:
            await run_endings.delete_checkpoint_thread(conn, run_id)

    async def _stream_graph(
        self,
        graph: Any,
        graph_input: Any,
        config: dict[str, Any],
        ctx: RunExecutionContext,
    ) -> bool:
        """Run the graph until it finishes or pauses; true if it paused."""
        question: dict[str, Any] | None = None
        async for part in graph.astream(
            graph_input,
            config,
            stream_mode="values",
            durability="sync",
            version="v2",
        ):
            if ctx.cancel_event.is_set():
                raise asyncio.CancelledError()
            question = question or _extract_interrupt_payload(part)
        # Only now: leaving the stream early would show the pause as an error in the trace.
        if question is None:
            return False
        async with self._deps.pool.connection() as conn:
            await run_clarifications.pause_for_clarification(
                conn,
                run_id=ctx.run_id,
                worker_id=ctx.worker_id,
                prompt=str(question.get("prompt") or "Please clarify your question."),
                options=list(question.get("options") or []),
                allow_free_text=bool(question.get("allow_free_text", True)),
                ttl=self._deps.settings.CLARIFICATION_TTL,
            )
        return True

    async def _safe_fail(
        self,
        ctx: RunExecutionContext,
        *,
        end_reason: str,
        code: str,
        message: str,
    ) -> None:
        async with self._deps.pool.connection() as conn:
            await run_endings.fail_run(
                conn,
                run_id=ctx.run_id,
                end_reason=end_reason,  # type: ignore[arg-type]
                error_payload={"code": code, "message": message},
                worker_id=ctx.worker_id,
                browser_ack_seconds=self._deps.settings.BROWSER_ACK_SECONDS,
            )

    async def __call__(self, ctx: RunExecutionContext) -> None:
        mode = str(ctx.run_row.get("mode") or "fast")
        prev_reason = str(
            ctx.run_row.get("previous_queued_reason") or ctx.run_row.get("queued_reason") or "new"
        )
        graph = self._select_graph(mode)

        # LangGraph ignores recursion_limit anywhere but at the top level.
        config: dict[str, Any] = {
            "configurable": {"thread_id": str(ctx.run_id), "worker_id": ctx.worker_id},
            "recursion_limit": RECURSION_LIMIT,
            "run_name": f"research_{mode}",
            "callbacks": tracing.graph_callbacks(),
        }

        try:
            graph_input: Any = None
            reply: dict[str, Any] | None = None
            interp: str | None = None
            snap: Any = None
            if prev_reason in ("resume_clarification", "resume_crash", "resume_drain"):
                clar = await self._load_clarification_row(ctx.run_id)
                if clar is not None and clar["status"] == "answered":
                    reply, interp = _extract_clarification_reply(clar["answer"], clar["options"])
                snap = await self._load_resumable_snapshot(graph, config, ctx.run_id)
                if snap is None:
                    await self._delete_thread(ctx.run_id)
                elif snap.interrupts and reply is not None:
                    # Also after a crash: the user already answered, so never ask again.
                    graph_input = Command(resume=reply)
            if snap is None:
                # A new thread has nothing to resume, so it needs a state and not a Command.
                graph_input = _build_initial_state(
                    ctx.run_row,
                    history=await self._load_history(ctx.run_id),
                    clarification_answer=reply,
                    interpretation=interp,
                )
            await self._stream_graph(graph, graph_input, config, ctx)
        except ProviderUnavailableError:
            await self._safe_fail(
                ctx,
                end_reason="provider_unavailable",
                code="provider_unavailable",
                message="None of the AI models could answer right now. Please try again later. "
                "If this keeps happening, tell the operator of this site.",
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


def build_default_agent_runner(
    *,
    app_pool: Any,
    cp_pool: Any,
    db_url: str,
    settings: Settings,
) -> tuple[AgentRunner, WikimediaClient]:
    presets = drop_models_without_key(
        load_presets_config(settings.MODEL_PRESETS_PATH), settings.secrets
    )
    # Now, because later it would delay the first question and block every other task.
    load_provider_libraries(
        spec
        for preset in presets.presets.values()
        for stage in preset.stages.values()
        for spec in stage.chain
    )
    pricing = load_pricing_config(settings.PRICING_CONFIG_PATH)

    limiter = WikiLimiter(
        app_pool,
        db_url=db_url,
        rate_per_min=settings.WIKIMEDIA_RATE_PER_MIN,
    )
    wikimedia = WikimediaClient(
        user_agent_contact=settings.WIKIMEDIA_USER_AGENT_CONTACT,
        limiter=limiter,
        search_candidates=settings.SEARCH_CANDIDATES,
        overview_chars=settings.OVERVIEW_CHARS,
        max_wikitext_bytes=settings.MAX_ARTICLE_WIKITEXT_BYTES,
        max_html_bytes=settings.MAX_ARTICLE_HTML_BYTES,
    )

    embedding_provider = settings.EMBEDDING_MODEL.partition(":")[0]
    embedding_key = (
        settings.secrets.gemini_api_key
        if embedding_provider in ("google", "google_genai", "gemini")
        else settings.secrets.openai_api_key
    )
    embeddings = EmbeddingClient(
        model_id=settings.EMBEDDING_MODEL,
        dimensions=settings.EMBEDDING_DIMENSIONS,
        api_key=reveal(embedding_key),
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
        checkpointer=checkpointer,
    )
    return AgentRunner(deps, checkpointer=checkpointer), wikimedia
