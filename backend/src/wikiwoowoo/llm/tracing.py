"""Sends each run to Langfuse as one trace; without the two Langfuse keys it does nothing."""

from __future__ import annotations

import inspect
import logging
import threading
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from decimal import Decimal
from functools import wraps
from typing import Any

from wikiwoowoo.core.config import Settings, reveal
from wikiwoowoo.core.logging import get_logger, redact_text
from wikiwoowoo.llm.usage import TokenUsage

logger = get_logger(__name__)

# For one request, and for sending the rest when the worker stops.
TIMEOUT_SECONDS = 5


class _NoStep:
    def update(self, **_fields: Any) -> None:
        """Tracing is off."""


class _WarnOnce(logging.Filter):
    """The SDK complains about every batch it cannot send; the first time is enough."""

    warned = False

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.WARNING and not self.warned:
            self.warned = True
            logger.warning("langfuse_unavailable", error=record.getMessage())
        return record.levelno < logging.WARNING


_client: Any = None
_step: ContextVar[Any] = ContextVar("langfuse_step")
_warn_once = _WarnOnce()


def start(settings: Settings, *, span_exporter: Any = None) -> None:
    global _client
    public_key = reveal(settings.secrets.langfuse_public_key)
    secret_key = reveal(settings.secrets.langfuse_secret_key)
    if not (public_key and secret_key):
        return
    # Imported here: it takes a second or more, also for those who have no keys.
    from langfuse import Langfuse
    from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
    from opentelemetry.trace import Status

    class RedactStatus(SpanProcessor):
        """The SDK copies error messages into the status, which its own mask cannot change."""

        def on_end(self, span: ReadableSpan) -> None:
            if span.status.description:
                text = redact_text(span.status.description)
                span._status = Status(span.status.status_code, text)

    # Our own provider, so that no other library adds its spans.
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(RedactStatus())

    _warn_once.warned = False
    # A filter does not apply to child loggers, so each one needs it.
    exporter = "opentelemetry.exporter.otlp.proto.http.trace_exporter"
    for name in ("langfuse", exporter, "opentelemetry.sdk._shared_internal"):
        logging.getLogger(name).addFilter(_warn_once)
    _client = Langfuse(
        public_key=public_key,
        secret_key=secret_key,
        base_url=settings.LANGFUSE_BASE_URL,
        timeout=TIMEOUT_SECONDS,
        tracer_provider=provider,
        should_export_span=_is_step,
        mask_otel_spans=_redact_spans,
        span_exporter=span_exporter,
    )


def stop() -> None:
    """Send what is left, but never hold up the worker for a Langfuse that does not answer."""
    global _client
    client, _client = _client, None
    if client is not None:
        sender = threading.Thread(target=client.shutdown, daemon=True)
        sender.start()
        sender.join(TIMEOUT_SECONDS)


def _is_step(span: Any) -> bool:
    from langfuse.span_filter import is_langfuse_span

    # The routing functions of the graphs only repeat which node comes next.
    return is_langfuse_span(span) and not span.name.startswith("route_after_")


def _redact_spans(*, params: Any) -> Any:
    from langfuse.types import MaskOtelSpansResult, OtelSpanPatch

    patches = {}
    for span_id, span in params.spans.items():
        texts = {k: redact_text(v) for k, v in span.attributes.items() if isinstance(v, str)}
        patches[span_id] = OtelSpanPatch(set_attributes=texts)
    return MaskOtelSpansResult(span_patches=patches)


@contextmanager
def observe(name: str, as_type: str, **fields: Any) -> Iterator[Any]:
    """Record a step of the run; add its output with ``update`` on what this returns."""
    if _client is None:
        yield _NoStep()
        return
    error: BaseException | None = None
    with _client.start_as_current_observation(name=name, as_type=as_type, **fields) as step:
        token = _step.set(step)
        try:
            yield step
        except BaseException as exc:
            step.update(level="ERROR", status_message=f"{type(exc).__name__}: {exc}")
            error = exc
        finally:
            _step.reset(token)
    # Raised out here: the SDK would add the message as an event, which is not redacted.
    if error is not None:
        raise error


def traced[**P, T](
    name: str, as_type: str, *shown: str, output: bool = True
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    """Record every call of a function as a step, with the arguments named in ``shown``."""

    def decorate(func: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        signature = inspect.signature(func)

        @wraps(func)
        async def call(*args: P.args, **kwargs: P.kwargs) -> T:
            given = signature.bind(*args, **kwargs).arguments
            with observe(name, as_type, input={key: given.get(key) for key in shown}) as step:
                result = await func(*args, **kwargs)
                if output:
                    step.update(output=result)
                return result

        return call

    return decorate


def record_usage(model: str, tokens: TokenUsage, cost_usd: Decimal) -> None:
    """Add what the model call cost to the current step."""
    usage = {kind: count for kind, count in tokens.as_metrics_dict().items() if count}
    _step.get(_NoStep()).update(
        model=model, usage_details=usage, cost_details={"total": float(cost_usd)}
    )


def graph_callbacks() -> list[Any]:
    """The callback that records the nodes of a LangGraph graph."""
    if _client is None:
        return []
    from langfuse.langchain import CallbackHandler

    handler = CallbackHandler()
    # LangChain would call it in a thread, and our own steps would not hang under their node.
    handler.run_inline = True
    return [handler]


@asynccontextmanager
async def trace_run(pool: Any, run_row: dict[str, Any]) -> AsyncIterator[None]:
    """Record one attempt of a run; all attempts share the trace that has the id of the run."""
    if _client is None:
        yield
        return
    from langfuse import propagate_attributes

    run_id: uuid.UUID = run_row["id"]
    about_trace = propagate_attributes(
        trace_name="answer_question",
        user_id=str(run_row["user_id"]),
        session_id=str(run_row["chat_id"]),
        tags=[run_row["mode"], run_row["preset_id"]],
    )
    attempt = {"attempt": run_row["attempts"], "reason": run_row["previous_queued_reason"]}
    root_step = observe(
        "answer_question",
        "agent",
        input=run_row["question"],
        metadata=attempt,
        trace_context={"trace_id": run_id.hex},
    )
    with about_trace, root_step as root:
        try:
            yield
        finally:
            try:
                await _record_outcome(pool, run_id, root)
            except Exception as exc:
                logger.warning("trace_outcome_failed", error=f"{type(exc).__name__}: {exc}")


async def _record_outcome(pool: Any, run_id: uuid.UUID, root: Any) -> None:
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT r.status, r.end_reason, r.error, r.cost_usd, r.finished_at,
                   a.summary, a.body, a.gaps, a.judge_verdict, c.prompt, c.options,
                   (SELECT count(*) FROM answer_claims WHERE run_id = r.id) AS claims
            FROM runs r
            LEFT JOIN answers a ON a.run_id = r.id
            LEFT JOIN clarifications c ON c.run_id = r.id AND c.status = 'open'
            WHERE r.id = %s
            """,
            (run_id,),
        )
        run = await cur.fetchone()
    details = {key: run[key] for key in ("status", "end_reason", "error", "options")}
    root.update(output=_outcome_text(run), metadata=details)
    if run["error"]:
        root.update(level="ERROR", status_message=run["error"].get("message"))
    if run["finished_at"] is None:
        return
    scores: dict[str, Any] = {"status": run["status"], "cost_usd": float(run["cost_usd"])}
    if run["gaps"] is not None:
        scores |= {"claims": float(run["claims"]), "gaps": float(len(run["gaps"]))}
    if verdict := run["judge_verdict"]:
        scores["judge_verdict"] = verdict["verdict"]
        if judged := [claim["verdict"] for claim in verdict["claim_judgments"]]:
            scores["claims_supported"] = judged.count("supported") / len(judged)
    for name, value in scores.items():
        kind = "CATEGORICAL" if isinstance(value, str) else "NUMERIC"
        # With its own id, a later attempt replaces the score.
        own_id = f"{run_id.hex}-{name}"
        _client.create_score(
            trace_id=run_id.hex, name=name, value=value, data_type=kind, score_id=own_id
        )


def _outcome_text(run: dict[str, Any]) -> str:
    """What the user got: the answer with its gaps, the question back, or the error."""
    if run["summary"] is None:
        return str(run["prompt"] or (run["error"] or {}).get("message") or run["status"])
    lines = [run["summary"]]
    for section in run["body"]["sections"]:
        lines += ["", f"## {section['heading']}", *(f"- {c['text']}" for c in section["claims"])]
    if run["gaps"]:
        lines += ["", "## Gaps", *(f"- {gap['detail']} ({gap['kind']})" for gap in run["gaps"])]
    return "\n".join(lines)


def trace_url(run_id: uuid.UUID) -> str | None:
    return _client.get_trace_url(trace_id=run_id.hex) if _client is not None else None
