"""ModelGateway: cross-provider fallback, circuit breaker, cost reservation, and metrics."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import count
from typing import Any
from uuid import UUID, uuid4

from langchain_core.messages import BaseMessage, HumanMessage
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, ValidationError

from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.metrics import (
    wk_llm_call_duration_seconds,
    wk_llm_calls_total,
    wk_llm_cost_usd_total,
    wk_llm_fallbacks_total,
    wk_llm_tokens_total,
)
from wikiwoowoo.db.repos.ledger import (
    abandon_llm_cost,
    reserve_llm_cost,
    settle_llm_cost,
)
from wikiwoowoo.llm.breaker import CircuitBreaker
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    ModelRefusalError,
    PromptTooLargeError,
    ProviderSafetyBlockError,
    ProviderUnavailableError,
    TransientProviderError,
)
from wikiwoowoo.llm.factory import (
    build_chat_model,
    check_response_safety_and_refusal,
    message_char_count,
    parse_model_spec,
    prepare_messages_for_provider,
)
from wikiwoowoo.llm.presets import (
    ModelPresetsConfig,
    PresetConfig,
    StageConfig,
    compute_answer_reserve_usd,
)
from wikiwoowoo.llm.pricing import PricingConfig, estimate_input_tokens
from wikiwoowoo.llm.usage import TokenUsage, normalize_usage_metadata

logger = get_logger(__name__)

WRITER_STAGES: frozenset[str] = frozenset({"write", "rewrite"})
NODE_TIMEOUT_BACKSTOP_SECONDS = 300.0

ModelBuilder = Callable[..., Any]
EventEmitter = Callable[[str, dict[str, Any]], Awaitable[None]]

_TRANSIENT_HTTP_STATUSES: frozenset[int] = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


def _extract_secret(secrets: object | None, provider: str) -> str | None:
    if secrets is None:
        return None
    field_map = {
        "anthropic": "anthropic_api_key",
        "openai": "openai_api_key",
        "google_genai": "gemini_api_key",
    }
    secret = getattr(secrets, field_map.get(provider, ""), None)
    if secret is None:
        return None
    val = secret.get_secret_value()
    return str(val) if val else None


def is_transient_provider_exception(exc: BaseException) -> bool:
    """Classify retryable/fallback-eligible provider exceptions (429, 5xx, timeout, conn)."""
    if isinstance(exc, (TransientProviderError, TimeoutError, asyncio.TimeoutError)):
        return True
    if isinstance(exc, (ConnectionError, OSError)):
        return True
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if isinstance(status_code, int) and status_code in _TRANSIENT_HTTP_STATUSES:
        return True
    name = type(exc).__name__.lower()
    if any(
        token in name
        for token in (
            "ratelimit",
            "timeout",
            "connection",
            "apiconnection",
            "internalserver",
            "serviceunavailable",
            "overloaded",
            "resourceexhausted",
            "deadlineexceeded",
        )
    ):
        return True
    return False


def _is_sdk_parse_error(exc: Exception) -> bool:
    """OpenAI's SDK raises on unparseable output instead of returning the raw message."""
    return isinstance(exc, ValidationError) or type(exc).__name__ == "LengthFinishReasonError"


def _was_cut_off(raw: Any, parse_err: Exception | None) -> bool:
    """True when the response stopped at the output token limit."""
    meta = getattr(raw, "response_metadata", None) or {}
    details = meta.get("incomplete_details") or {}
    reasons = {
        str(meta.get("stop_reason")).lower(),
        str(meta.get("finish_reason")).lower(),
        str(details.get("reason") if isinstance(details, dict) else "").lower(),
    }
    return (
        bool(reasons & {"max_tokens", "length", "max_output_tokens"})
        or type(parse_err).__name__ == "LengthFinishReasonError"
        or "EOF while parsing" in str(parse_err)
    )


def _extract_raw_and_parsed[T: BaseModel](
    response: Any, schema: type[T]
) -> tuple[Any, T | None, Exception | None]:
    if isinstance(response, dict) and ("raw" in response or "parsed" in response):
        raw = response.get("raw")
        parsed = response.get("parsed")
        parse_err = response.get("parsing_error")
        if parse_err is not None:
            err = parse_err if isinstance(parse_err, Exception) else ValueError(str(parse_err))
            return raw, None, err
        if parsed is None:
            return raw, None, ValueError("Structured output returned parsed=None")
        if isinstance(parsed, schema):
            return raw, parsed, None
        try:
            return raw, schema.model_validate(parsed), None
        except Exception as exc:
            return raw, None, exc
    if isinstance(response, schema):
        return response, response, None
    return (
        response,
        None,
        ValueError(f"Unexpected structured output payload type: {type(response).__name__}"),
    )


@dataclass(frozen=True, slots=True)
class GatewayResult[T: BaseModel]:
    """Successful structured LLM call output with accounting and fallback metadata."""

    parsed: T
    model_spec: str
    provider: str
    model_name: str
    fallback_from: str | None
    tokens: TokenUsage
    cost_usd: Decimal
    pricing_version: str
    latency_ms: int
    attempts: int


class ModelGateway:
    """Orchestrates structured LLM calls with per-model reservations, breaker, and fallback."""

    def __init__(
        self,
        *,
        presets: ModelPresetsConfig,
        pricing: PricingConfig,
        secrets: object | None = None,
        db_pool: AsyncConnectionPool[Any] | None = None,
        breaker: CircuitBreaker | None = None,
        model_builder: ModelBuilder | None = None,
        max_concurrency_anthropic: int = 15,
        max_concurrency_openai: int = 20,
        max_concurrency_google: int = 15,
        worker_count: int = 1,
        global_daily_cap_usd: Decimal | None = None,
        event_emitter: EventEmitter | None = None,
    ) -> None:
        self._presets = presets
        self._pricing = pricing
        self._secrets = secrets
        self._db_pool = db_pool
        self._breaker = breaker or CircuitBreaker()
        self._model_builder: ModelBuilder = model_builder or build_chat_model
        self._global_daily_cap_usd = global_daily_cap_usd
        self._event_emitter = event_emitter
        wc = max(1, worker_count)
        self._semaphores: dict[str, asyncio.Semaphore] = {
            "anthropic": asyncio.Semaphore(max(1, max_concurrency_anthropic // wc)),
            "openai": asyncio.Semaphore(max(1, max_concurrency_openai // wc)),
            "google_genai": asyncio.Semaphore(max(1, max_concurrency_google // wc)),
        }

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker

    def _resolve_preset(
        self, *, mode: str, preset_id: str | None
    ) -> tuple[str, PresetConfig]:
        if preset_id is not None:
            return preset_id, self._presets.get_preset(preset_id)
        return self._presets.get_active_preset(mode)

    @staticmethod
    def _sdk_max_retries(stage: str) -> int:
        # D-78: SDK max_retries=1 on non-writer stages, 2 on writer/rewrite.
        return 2 if stage in WRITER_STAGES else 1

    async def _emit_fallback(
        self, *, stage: str, from_model: str, to_model: str, reason: str
    ) -> None:
        wk_llm_fallbacks_total.labels(
            stage=stage, from_model=from_model, to_model=to_model, reason=reason
        ).inc()
        if self._event_emitter is not None:
            await self._event_emitter(
                "model.fallback",
                {
                    "stage": stage,
                    "from_model": from_model,
                    "to_model": to_model,
                    "reason": reason,
                },
            )

    def _record_success_metrics(
        self,
        *,
        provider: str,
        model_name: str,
        stage: str,
        mode: str,
        latency_ms: int,
        tokens: TokenUsage,
        cost_usd: Decimal,
    ) -> None:
        wk_llm_calls_total.labels(
            provider=provider, model=model_name, stage=stage, outcome="ok"
        ).inc()
        wk_llm_call_duration_seconds.labels(
            provider=provider, model=model_name, stage=stage
        ).observe(latency_ms / 1000.0)
        for kind, count in tokens.as_metrics_dict().items():
            if count > 0:
                wk_llm_tokens_total.labels(
                    provider=provider, model=model_name, stage=stage, token_kind=kind
                ).inc(count)
        wk_llm_cost_usd_total.labels(
            provider=provider, model=model_name, stage=stage, mode=mode
        ).inc(float(cost_usd))

    async def _reserve_if_db(
        self,
        *,
        run_id: UUID | None,
        call_key: str,
        stage: str,
        provider: str,
        model_name: str,
        reserved_usd: Decimal,
        fallback_from: str | None,
        effective_cap_usd: Decimal | None,
    ) -> str:
        """Reserve the call and return its ``llm_usage`` key.

        A node that runs again after a crash calls the model again, so it needs its own row:
        reusing the old one would skip the cap check and lose the second charge.
        """
        if self._db_pool is None or run_id is None:
            return call_key
        async with self._db_pool.connection() as conn:
            async with conn.transaction():
                key = call_key
                for attempt in count(1):
                    res = await reserve_llm_cost(
                        conn,
                        run_id=run_id,
                        call_key=key,
                        stage=stage,
                        provider=provider,
                        model=model_name,
                        reserved_usd=reserved_usd,
                        fallback_from=fallback_from,
                        effective_cap_usd=effective_cap_usd,
                    )
                    if not res.is_replay:
                        break
                    if res.state == "reserved":
                        await abandon_llm_cost(
                            conn,
                            run_id=run_id,
                            call_key=key,
                            global_daily_cap_usd=self._global_daily_cap_usd,
                        )
                    key = f"{call_key}:r{attempt}"
                return key

    async def _settle_if_db(
        self,
        *,
        run_id: UUID | None,
        call_key: str,
        actual_usd: Decimal,
        tokens: TokenUsage,
        pricing_version: str,
        latency_ms: int,
        trace_id: str | None,
    ) -> None:
        if self._db_pool is None or run_id is None:
            return
        async with self._db_pool.connection() as conn:
            async with conn.transaction():
                await settle_llm_cost(
                    conn,
                    run_id=run_id,
                    call_key=call_key,
                    actual_usd=actual_usd,
                    tokens=tokens,
                    pricing_version=pricing_version,
                    latency_ms=latency_ms,
                    trace_id=trace_id,
                    global_daily_cap_usd=self._global_daily_cap_usd,
                )

    async def _abandon_if_db(self, *, run_id: UUID | None, call_key: str) -> None:
        if self._db_pool is None or run_id is None:
            return
        async with self._db_pool.connection() as conn:
            async with conn.transaction():
                await abandon_llm_cost(
                    conn,
                    run_id=run_id,
                    call_key=call_key,
                    global_daily_cap_usd=self._global_daily_cap_usd,
                )

    async def _invoke_once[T: BaseModel](
        self,
        *,
        model_spec: str,
        provider: str,
        model_name: str,
        stage_name: str,
        stage_cfg: StageConfig,
        schema: type[T],
        messages: Sequence[BaseMessage],
    ) -> tuple[Any, T | None, Exception | None, TokenUsage, Decimal, str, int]:
        prepared = prepare_messages_for_provider(
            messages,
            provider=provider,
            model_name=model_name,
            prompt_cache=stage_cfg.prompt_cache,
        )
        model = self._model_builder(
            model_spec,
            max_output_tokens=stage_cfg.max_output_tokens,
            timeout_seconds=stage_cfg.timeout_seconds,
            max_retries=self._sdk_max_retries(stage_name),
            api_key=_extract_secret(self._secrets, provider),
        )
        runnable = model.with_structured_output(
            schema, method="json_schema", include_raw=True
        )
        backstop = min(NODE_TIMEOUT_BACKSTOP_SECONDS, max(stage_cfg.timeout_seconds * 3, 60.0))
        start = time.monotonic()
        async with asyncio.timeout(backstop):
            try:
                response = await runnable.ainvoke(prepared)
            except Exception as exc:
                if not _is_sdk_parse_error(exc):
                    raise
                response = {"raw": None, "parsed": None, "parsing_error": exc}
        latency_ms = int((time.monotonic() - start) * 1000)

        raw, parsed, parse_err = _extract_raw_and_parsed(response, schema)
        check_response_safety_and_refusal(provider, raw)

        usage_meta = getattr(raw, "usage_metadata", None) if raw is not None else None
        resp_meta = getattr(raw, "response_metadata", None) if raw is not None else None
        tokens = normalize_usage_metadata(provider, usage_meta, resp_meta)
        if raw is None:
            # The provider billed this call but the SDK dropped the usage: assume the worst case.
            tokens = TokenUsage(
                input_tokens=estimate_input_tokens(message_char_count(messages), provider),
                output_tokens=stage_cfg.max_output_tokens,
            )
        actual_usd, pricing_version = self._pricing.compute_actual_cost_usd(model_spec, tokens)
        return raw, parsed, parse_err, tokens, actual_usd, pricing_version, latency_ms

    async def invoke_structured[T: BaseModel](
        self,
        *,
        stage: str,
        schema: type[T],
        messages: Sequence[BaseMessage],
        mode: str,
        run_id: UUID | None = None,
        call_key: str = "call-0",
        preset_id: str | None = None,
        is_pre_write: bool = False,
        cost_cap_usd: Decimal | None = None,
        answer_reserve_usd: Decimal | None = None,
        trace_id: str | None = None,
    ) -> GatewayResult[T]:
        """Execute a structured-output stage through the explicit fallback chain."""
        resolved_preset_id, preset = self._resolve_preset(mode=mode, preset_id=preset_id)
        stage_cfg = preset.stages.get(stage)
        if stage_cfg is None:
            raise ValueError(f"Stage {stage!r} is not defined in preset {resolved_preset_id!r}")

        effective_cap_usd: Decimal | None = None
        if is_pre_write and cost_cap_usd is not None:
            reserve = (
                answer_reserve_usd
                if answer_reserve_usd is not None
                else compute_answer_reserve_usd(preset, self._pricing)
            )
            effective_cap_usd = max(Decimal("0"), cost_cap_usd - reserve)
        elif cost_cap_usd is not None:
            effective_cap_usd = cost_cap_usd

        candidates = self._breaker.select_chain(stage_cfg.chain)
        primary_spec = stage_cfg.chain[0]
        last_failed_spec: str | None = None
        last_error: Exception | None = None
        total_attempts = 0
        char_count = message_char_count(messages)

        for idx, model_spec in enumerate(candidates):
            provider, model_name = parse_model_spec(model_spec)
            fallback_from = last_failed_spec or (
                primary_spec if model_spec != primary_spec else None
            )
            attempt_key = call_key if idx == 0 else f"{call_key}:fb{idx}"
            reserved_usd = self._pricing.estimate_reservation_from_chars(
                model_spec,
                char_count=char_count,
                max_output_tokens=stage_cfg.max_output_tokens,
                prompt_cache=stage_cfg.prompt_cache,
            )

            attempt_key = await self._reserve_if_db(
                run_id=run_id,
                call_key=attempt_key,
                stage=stage,
                provider=provider,
                model_name=model_name,
                reserved_usd=reserved_usd,
                fallback_from=fallback_from,
                effective_cap_usd=effective_cap_usd,
            )

            if fallback_from is not None and idx == 0:
                await self._emit_fallback(
                    stage=stage,
                    from_model=fallback_from,
                    to_model=model_spec,
                    reason="circuit_open",
                )

            sem = self._semaphores[provider]
            async with sem:
                total_attempts += 1
                try:
                    (
                        _raw,
                        parsed,
                        parse_err,
                        tokens,
                        actual_usd,
                        pricing_version,
                        latency_ms,
                    ) = await self._invoke_once(
                        model_spec=model_spec,
                        provider=provider,
                        model_name=model_name,
                        stage_name=stage,
                        stage_cfg=stage_cfg,
                        schema=schema,
                        messages=messages,
                    )
                except CostReserveReachedError:
                    await self._abandon_if_db(run_id=run_id, call_key=attempt_key)
                    raise
                except PromptTooLargeError as exc:
                    await self._abandon_if_db(run_id=run_id, call_key=attempt_key)
                    wk_llm_calls_total.labels(
                        provider=provider, model=model_name, stage=stage, outcome="prompt_too_large"
                    ).inc()
                    last_failed_spec = model_spec
                    last_error = exc
                    if idx + 1 < len(candidates):
                        await self._emit_fallback(
                            stage=stage,
                            from_model=model_spec,
                            to_model=candidates[idx + 1],
                            reason="prompt_too_large",
                        )
                    continue
                except (ProviderSafetyBlockError, ModelRefusalError) as exc:
                    await self._abandon_if_db(run_id=run_id, call_key=attempt_key)
                    reason = (
                        "safety_block"
                        if isinstance(exc, ProviderSafetyBlockError)
                        else "refusal"
                    )
                    if isinstance(exc, ProviderSafetyBlockError):
                        self._breaker.record_failure(model_spec)
                    wk_llm_calls_total.labels(
                        provider=provider, model=model_name, stage=stage, outcome=reason
                    ).inc()
                    logger.warning(
                        "llm_model_blocked_or_refused",
                        run_id=str(run_id) if run_id else None,
                        stage=stage,
                        provider=provider,
                        model=model_name,
                        reason=reason,
                    )
                    last_failed_spec = model_spec
                    last_error = exc
                    if idx + 1 < len(candidates):
                        await self._emit_fallback(
                            stage=stage,
                            from_model=model_spec,
                            to_model=candidates[idx + 1],
                            reason=reason,
                        )
                    continue
                except Exception as exc:
                    if not is_transient_provider_exception(exc):
                        await self._abandon_if_db(run_id=run_id, call_key=attempt_key)
                        raise
                    await self._abandon_if_db(run_id=run_id, call_key=attempt_key)
                    self._breaker.record_failure(model_spec)
                    wk_llm_calls_total.labels(
                        provider=provider, model=model_name, stage=stage, outcome="transient_error"
                    ).inc()
                    logger.warning(
                        "llm_transient_failure",
                        run_id=str(run_id) if run_id else None,
                        stage=stage,
                        provider=provider,
                        model=model_name,
                        error_type=type(exc).__name__,
                    )
                    last_failed_spec = model_spec
                    last_error = exc
                    if idx + 1 < len(candidates):
                        await self._emit_fallback(
                            stage=stage,
                            from_model=model_spec,
                            to_model=candidates[idx + 1],
                            reason="transient_error",
                        )
                    continue

                # Non-transient response received: settle billing (even if JSON parse failed!).
                await self._settle_if_db(
                    run_id=run_id,
                    call_key=attempt_key,
                    actual_usd=actual_usd,
                    tokens=tokens,
                    pricing_version=pricing_version,
                    latency_ms=latency_ms,
                    trace_id=trace_id,
                )

                if parse_err is None and parsed is not None:
                    self._breaker.record_success(model_spec)
                    self._record_success_metrics(
                        provider=provider,
                        model_name=model_name,
                        stage=stage,
                        mode=mode,
                        latency_ms=latency_ms,
                        tokens=tokens,
                        cost_usd=actual_usd,
                    )
                    return GatewayResult(
                        parsed=parsed,
                        model_spec=model_spec,
                        provider=provider,
                        model_name=model_name,
                        fallback_from=fallback_from,
                        tokens=tokens,
                        cost_usd=actual_usd,
                        pricing_version=pricing_version,
                        latency_ms=latency_ms,
                        attempts=total_attempts,
                    )

                _meta = getattr(_raw, "response_metadata", None) or {}
                logger.warning(
                    "llm_parse_error",
                    stage=stage,
                    model=model_spec,
                    stop_reason=_meta.get("stop_reason") or _meta.get("finish_reason"),
                    error=f"{type(parse_err).__name__}: {str(parse_err)[:400]}",
                )
                # Parse error: retry SAME model ONCE with error hint; never fall back.
                hint = (
                    (
                        "Your previous response was cut off at the output limit of "
                        f"{stage_cfg.max_output_tokens} tokens, so it was unusable. Return a "
                        "complete but much shorter response, at most half that length: keep "
                        "only the most important items."
                    )
                    if _was_cut_off(_raw, parse_err)
                    else (
                        "Your previous response did not match the required JSON schema. "
                        f"Validation error: {type(parse_err).__name__}."
                    )
                )
                wk_llm_calls_total.labels(
                    provider=provider, model=model_name, stage=stage, outcome="parse_error"
                ).inc()
                retry_key = f"{attempt_key}:parse_retry"
                retry_messages = [
                    *messages,
                    HumanMessage(
                        content=f"{hint} Return valid JSON strictly matching the schema "
                        "with all required fields."
                    ),
                ]
                retry_reserved = self._pricing.estimate_reservation_from_chars(
                    model_spec,
                    char_count=message_char_count(retry_messages),
                    max_output_tokens=stage_cfg.max_output_tokens,
                    prompt_cache=stage_cfg.prompt_cache,
                )
                retry_key = await self._reserve_if_db(
                    run_id=run_id,
                    call_key=retry_key,
                    stage=stage,
                    provider=provider,
                    model_name=model_name,
                    reserved_usd=retry_reserved,
                    fallback_from=fallback_from,
                    effective_cap_usd=effective_cap_usd,
                )
                total_attempts += 1
                try:
                    (
                        _r_raw,
                        r_parsed,
                        r_parse_err,
                        r_tokens,
                        r_actual_usd,
                        r_pricing_version,
                        r_latency_ms,
                    ) = await self._invoke_once(
                        model_spec=model_spec,
                        provider=provider,
                        model_name=model_name,
                        stage_name=stage,
                        stage_cfg=stage_cfg,
                        schema=schema,
                        messages=retry_messages,
                    )
                except CostReserveReachedError:
                    await self._abandon_if_db(run_id=run_id, call_key=retry_key)
                    raise
                except Exception as exc:
                    await self._abandon_if_db(run_id=run_id, call_key=retry_key)
                    raise InvalidModelOutputError(
                        f"Parse retry failed for stage {stage!r} on {model_spec}: "
                        f"{type(exc).__name__}"
                    ) from exc

                await self._settle_if_db(
                    run_id=run_id,
                    call_key=retry_key,
                    actual_usd=r_actual_usd,
                    tokens=r_tokens,
                    pricing_version=r_pricing_version,
                    latency_ms=r_latency_ms,
                    trace_id=trace_id,
                )
                if r_parse_err is None and r_parsed is not None:
                    self._breaker.record_success(model_spec)
                    self._record_success_metrics(
                        provider=provider,
                        model_name=model_name,
                        stage=stage,
                        mode=mode,
                        latency_ms=r_latency_ms,
                        tokens=r_tokens,
                        cost_usd=r_actual_usd,
                    )
                    return GatewayResult(
                        parsed=r_parsed,
                        model_spec=model_spec,
                        provider=provider,
                        model_name=model_name,
                        fallback_from=fallback_from,
                        tokens=r_tokens,
                        cost_usd=r_actual_usd,
                        pricing_version=r_pricing_version,
                        latency_ms=r_latency_ms,
                        attempts=total_attempts,
                    )
                wk_llm_calls_total.labels(
                    provider=provider,
                    model=model_name,
                    stage=stage,
                    outcome="invalid_model_output",
                ).inc()
                raise InvalidModelOutputError(
                    f"Model {model_spec} returned invalid structured output twice "
                    f"for stage {stage!r}"
                )

        raise ProviderUnavailableError(
            f"All models failed for stage {stage!r} in preset {resolved_preset_id!r}",
            details={
                "stage": stage,
                "preset_id": resolved_preset_id,
                "last_error": type(last_error).__name__ if last_error else "unknown",
            },
        )


def make_embedding_usage_recorder(
    *,
    db_pool: AsyncConnectionPool[Any],
    pricing: PricingConfig,
    global_daily_cap_usd: Decimal | None = None,
) -> Callable[..., Awaitable[None]]:
    """Build a ``UsageRecorder`` callback wiring M2 ``EmbeddingClient`` to ``llm_usage``."""
    async def _record(
        *,
        run_id: UUID | None,
        stage: str,
        provider: str,
        model: str,
        input_count: int,
        char_count: int,
        latency_ms: int,
    ) -> None:
        if run_id is None:
            return
        norm_prov = "google_genai" if provider in ("google", "gemini") else provider
        model_spec = f"{norm_prov}:{model}"
        est_tokens = max(1, estimate_input_tokens(char_count, norm_prov)) if char_count > 0 else 0
        tokens = TokenUsage(input_tokens=est_tokens)
        actual_usd, pricing_version = pricing.compute_actual_cost_usd(model_spec, tokens)
        # Unique across worker restarts: a repeated key would silently record no spend.
        call_key = f"{stage}:{uuid4().hex}:{input_count}"
        async with db_pool.connection() as conn:
            async with conn.transaction():
                await reserve_llm_cost(
                    conn,
                    run_id=run_id,
                    call_key=call_key,
                    stage=stage,
                    provider=norm_prov,
                    model=model,
                    reserved_usd=actual_usd,
                )
                await settle_llm_cost(
                    conn,
                    run_id=run_id,
                    call_key=call_key,
                    actual_usd=actual_usd,
                    tokens=tokens,
                    pricing_version=pricing_version,
                    latency_ms=latency_ms,
                    global_daily_cap_usd=global_daily_cap_usd,
                )

    return _record
