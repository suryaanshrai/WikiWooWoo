"""Calls the models: tries them in order, keeps to the cost caps and retries broken answers."""

from __future__ import annotations

import asyncio
import itertools
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from langchain_core.messages import BaseMessage, HumanMessage, convert_to_openai_messages
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from wikiwoowoo.core.config import SecretsBundle
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.metrics import (
    wk_llm_call_duration_seconds,
    wk_llm_calls_total,
    wk_llm_cost_usd_total,
    wk_llm_fallbacks_total,
    wk_llm_tokens_total,
)
from wikiwoowoo.db.repos.llm_costs import (
    abandon_llm_cost,
    reserve_llm_cost,
    settle_llm_cost,
)
from wikiwoowoo.llm.breaker import CircuitBreaker
from wikiwoowoo.llm.errors import (
    InvalidModelOutputError,
    ModelRefusalError,
    PromptTooLargeError,
    ProviderSafetyBlockError,
    ProviderUnavailableError,
)
from wikiwoowoo.llm.factory import (
    build_chat_model,
    message_char_count,
    prepare_messages_for_provider,
)
from wikiwoowoo.llm.presets import (
    ModelPresetsConfig,
    StageConfig,
    compute_answer_reserve_usd,
    parse_model_spec,
    provider_api_key,
    stage_worst_case_usd,
)
from wikiwoowoo.llm.pricing import PricingConfig, estimate_input_tokens
from wikiwoowoo.llm.responses import (
    check_response_safety_and_refusal,
    is_provider_rejection,
    is_sdk_parse_error,
    is_transient_provider_exception,
    parse_response,
    was_cut_off,
)
from wikiwoowoo.llm.tracing import observe, record_usage
from wikiwoowoo.llm.usage import TokenUsage, normalize_usage_metadata

logger = get_logger(__name__)

WRITER_STAGES: frozenset[str] = frozenset({"write", "rewrite"})
MAX_CALL_SECONDS = 300.0

ModelBuilder = Callable[..., Any]


@dataclass(frozen=True, slots=True)
class GatewayResult[T: BaseModel]:
    """The parsed answer, which model gave it and what it cost."""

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


@dataclass(frozen=True, slots=True)
class _Request:
    """What stays the same while the models of a stage are tried one after another."""

    stage: str
    config: StageConfig
    mode: str
    run_id: UUID | None
    cost_cap_usd: Decimal | None


@dataclass(frozen=True, slots=True)
class _Response[T: BaseModel]:
    """``parsed`` is None when the answer does not fit the schema; it is billed all the same."""

    raw: Any
    parsed: T | None
    parse_error: Exception | None
    tokens: TokenUsage
    cost_usd: Decimal
    pricing_version: str
    latency_ms: int


class ModelGateway:
    def __init__(
        self,
        *,
        presets: ModelPresetsConfig,
        pricing: PricingConfig,
        secrets: SecretsBundle | None = None,
        db_pool: AsyncConnectionPool[Any] | None = None,
        model_builder: ModelBuilder | None = None,
        max_concurrency_anthropic: int = 15,
        max_concurrency_openai: int = 20,
        max_concurrency_google: int = 15,
        global_daily_cap_usd: Decimal | None = None,
    ) -> None:
        self._presets = presets
        self._pricing = pricing
        self._secrets = secrets
        self._db_pool = db_pool
        self._breaker = CircuitBreaker()
        self._model_builder: ModelBuilder = model_builder or build_chat_model
        self._global_daily_cap_usd = global_daily_cap_usd
        self._semaphores: dict[str, asyncio.Semaphore] = {
            "anthropic": asyncio.Semaphore(max_concurrency_anthropic),
            "openai": asyncio.Semaphore(max_concurrency_openai),
            "google_genai": asyncio.Semaphore(max_concurrency_google),
        }

    def worst_case_usd(self, *, stage: str, mode: str) -> Decimal:
        """The most one call of a stage can cost."""
        _, preset = self._presets.get_active_preset(mode)
        return stage_worst_case_usd(preset.stages[stage], self._pricing)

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
    ) -> GatewayResult[T]:
        """Ask the models of a stage in order until one gives an answer that fits ``schema``.

        A model that fails is followed by the next one, and so is a model that answers in the
        wrong form or too long twice.
        """
        preset = self._presets.presets.get(preset_id or "")
        if preset is None:  # Not given, or renamed in the file since the run was submitted.
            preset_id, preset = self._presets.get_active_preset(mode)
        config = preset.stages.get(stage)
        if config is None:
            raise ValueError(f"Stage {stage!r} is not defined in preset {preset_id!r}")

        if is_pre_write and cost_cap_usd is not None:
            answer_reserve = compute_answer_reserve_usd(preset, self._pricing)
            cost_cap_usd = max(Decimal("0"), cost_cap_usd - answer_reserve)
        request = _Request(stage, config, mode, run_id, cost_cap_usd)

        models = self._breaker.select_chain(config.chain)
        failed_model: str | None = None
        last_error: Exception | None = None
        wrong_form: InvalidModelOutputError | None = None

        for position, model_spec in enumerate(models):
            provider, model_name = parse_model_spec(model_spec)
            fallback_from = failed_model
            if fallback_from is None and model_spec != config.chain[0]:
                fallback_from = config.chain[0]
            key = await self._reserve(
                request,
                model_spec,
                call_key if position == 0 else f"{call_key}:fb{position}",
                messages,
                fallback_from,
            )
            if fallback_from is not None and position == 0:
                _count_fallback(stage, fallback_from, model_spec, "circuit_open")

            async with self._semaphores[provider]:
                attempts = position + 1
                try:
                    response = await self._call_model(
                        request, model_spec, schema, messages, fallback_from=fallback_from
                    )
                except Exception as exc:
                    await self._abandon(run_id, key)
                    reason = _fallback_reason(exc)
                    if reason is None:
                        raise
                    self._record_failure(request, model_spec, reason, exc)
                    failed_model, last_error = model_spec, exc
                    if position + 1 < len(models):
                        _count_fallback(stage, model_spec, models[position + 1], reason)
                    continue

                await self._settle(request, key, response)
                if response.parsed is None:
                    attempts += 1
                    try:
                        response = await self._retry_wrong_form(
                            request, model_spec, key, schema, messages, response, fallback_from
                        )
                    except InvalidModelOutputError as exc:
                        failed_model, last_error, wrong_form = model_spec, exc, exc
                        if position + 1 < len(models):
                            _count_fallback(
                                stage, model_spec, models[position + 1], "invalid_output"
                            )
                        continue

            assert response.parsed is not None
            self._record_success(request, model_spec, response)
            _log_call(
                stage,
                model_spec,
                response.tokens,
                response.cost_usd,
                response.latency_ms,
                attempts=attempts,
                fallback_from=fallback_from,
            )
            return GatewayResult(
                parsed=response.parsed,
                model_spec=model_spec,
                provider=provider,
                model_name=model_name,
                fallback_from=fallback_from,
                tokens=response.tokens,
                cost_usd=response.cost_usd,
                pricing_version=response.pricing_version,
                latency_ms=response.latency_ms,
                attempts=attempts,
            )

        if wrong_form is not None:
            raise wrong_form
        raise ProviderUnavailableError(
            f"All models failed for stage {stage!r} in preset {preset_id!r}",
            details={
                "stage": stage,
                "preset_id": preset_id,
                "last_error": type(last_error).__name__ if last_error else "unknown",
            },
        )

    async def _retry_wrong_form[T: BaseModel](
        self,
        request: _Request,
        model_spec: str,
        first_key: str,
        schema: type[T],
        messages: Sequence[BaseMessage],
        first: _Response[T],
        fallback_from: str | None,
    ) -> _Response[T]:
        """Ask the same model once more, telling it what was wrong with its answer."""
        metadata = getattr(first.raw, "response_metadata", None) or {}
        logger.warning(
            "llm_parse_error",
            stage=request.stage,
            model=model_spec,
            stop_reason=metadata.get("stop_reason") or metadata.get("finish_reason"),
            error=f"{type(first.parse_error).__name__}: {str(first.parse_error)[:400]}",
            cost_usd=float(first.cost_usd),
        )
        _count_call(request.stage, model_spec, "parse_error")

        messages = [*messages, _wrong_form_hint(first, request.config.max_output_tokens)]
        if was_cut_off(first.raw, first.parse_error):
            # Thinking counts toward the output limit and may have left no room for the answer.
            config = request.config.model_copy(
                update={
                    "max_output_tokens": request.config.max_output_tokens * 2,
                    "effort": "none",
                }
            )
            request = replace(request, config=config)
        key = await self._reserve(
            request, model_spec, f"{first_key}:parse_retry", messages, fallback_from
        )
        try:
            response = await self._call_model(
                request, model_spec, schema, messages, fallback_from=fallback_from, repair=True
            )
        except Exception as exc:
            await self._abandon(request.run_id, key)
            raise InvalidModelOutputError(
                f"Parse retry failed for stage {request.stage!r} on {model_spec}: "
                f"{type(exc).__name__}"
            ) from exc
        await self._settle(request, key, response)
        if response.parsed is None:
            _count_call(request.stage, model_spec, "invalid_model_output")
            raise InvalidModelOutputError(
                f"Model {model_spec} returned invalid structured output twice "
                f"for stage {request.stage!r}"
            )
        return response

    async def _call_model[T: BaseModel](
        self,
        request: _Request,
        model_spec: str,
        schema: type[T],
        messages: Sequence[BaseMessage],
        *,
        fallback_from: str | None,
        repair: bool = False,
    ) -> _Response[T]:
        """Make one call and show it in the trace of the run."""
        with observe(
            request.stage,
            "generation",
            model=parse_model_spec(model_spec)[1],
            model_parameters={"max_tokens": request.config.max_output_tokens},
            input=convert_to_openai_messages(messages),
            metadata={"model_spec": model_spec, "fallback_from": fallback_from, "repair": repair},
        ) as step:
            response = await self._ask_model(request, model_spec, schema, messages)
            raw = response.raw
            if raw is not None:
                extra = {k: v for k, v in raw.additional_kwargs.items() if k != "parsed"}
                step.update(output={"role": "assistant", "content": raw.content, **extra})
            if response.parsed is None:
                step.update(level="WARNING", status_message=str(response.parse_error))
            record_usage(parse_model_spec(model_spec)[1], response.tokens, response.cost_usd)
            return response

    async def _ask_model[T: BaseModel](
        self,
        request: _Request,
        model_spec: str,
        schema: type[T],
        messages: Sequence[BaseMessage],
    ) -> _Response[T]:
        provider, model_name = parse_model_spec(model_spec)
        config = request.config
        prepared = prepare_messages_for_provider(
            messages,
            provider=provider,
            model_name=model_name,
            prompt_cache=config.prompt_cache,
        )
        model = self._model_builder(
            model_spec,
            max_output_tokens=config.max_output_tokens,
            timeout_seconds=config.timeout_seconds,
            max_retries=2 if request.stage in WRITER_STAGES else 1,
            api_key=provider_api_key(self._secrets, provider) or None,
            effort=config.effort,
        )
        runnable = model.with_structured_output(schema, method="json_schema", include_raw=True)
        # The SDK retries on its own, so allow for three tries of the stage's own timeout.
        time_limit = min(MAX_CALL_SECONDS, max(config.timeout_seconds * 3, 60.0))
        start = time.monotonic()
        async with asyncio.timeout(time_limit):
            try:
                # Without callbacks: the trace already has this call, with our own cost.
                answer = await runnable.ainvoke(prepared, {"callbacks": []})
            except Exception as exc:
                if not is_sdk_parse_error(exc):
                    raise
                answer = {"raw": None, "parsed": None, "parsing_error": exc}
        latency_ms = int((time.monotonic() - start) * 1000)

        raw = answer["raw"]
        check_response_safety_and_refusal(provider, raw)
        parsed, parse_error = parse_response(answer, schema)
        if raw is None:
            # The provider billed this call but the SDK dropped the usage: assume the worst case.
            tokens = TokenUsage(
                input_tokens=estimate_input_tokens(message_char_count(messages), provider),
                output_tokens=config.max_output_tokens,
            )
        else:
            tokens = normalize_usage_metadata(
                provider,
                getattr(raw, "usage_metadata", None),
                getattr(raw, "response_metadata", None),
            )
        cost_usd, pricing_version = self._pricing.compute_actual_cost_usd(model_spec, tokens)
        return _Response(raw, parsed, parse_error, tokens, cost_usd, pricing_version, latency_ms)

    async def _reserve(
        self,
        request: _Request,
        model_spec: str,
        call_key: str,
        messages: Sequence[BaseMessage],
        fallback_from: str | None,
    ) -> str:
        """Reserve the call and return its ``llm_usage`` key.

        A node that runs again after a crash calls the model again, so it needs its own row:
        reusing the old one would skip the cap check and lose the second charge.
        """
        provider, model_name = parse_model_spec(model_spec)
        reserved_usd = self._pricing.estimate_reservation_from_chars(
            model_spec,
            char_count=message_char_count(messages),
            max_output_tokens=request.config.max_output_tokens,
            prompt_cache=request.config.prompt_cache,
        )
        if self._db_pool is None or request.run_id is None:
            return call_key
        key = call_key
        async with self._db_pool.connection() as conn:
            for repeat in itertools.count(1):
                reservation = await reserve_llm_cost(
                    conn,
                    run_id=request.run_id,
                    call_key=key,
                    stage=request.stage,
                    provider=provider,
                    model=model_name,
                    reserved_usd=reserved_usd,
                    fallback_from=fallback_from,
                    effective_cap_usd=request.cost_cap_usd,
                )
                if not reservation.is_replay:
                    break
                if reservation.state == "reserved":
                    await abandon_llm_cost(
                        conn,
                        run_id=request.run_id,
                        call_key=key,
                        global_daily_cap_usd=self._global_daily_cap_usd,
                    )
                key = f"{call_key}:r{repeat}"
        return key

    async def _settle(self, request: _Request, call_key: str, response: _Response[Any]) -> None:
        if self._db_pool is None or request.run_id is None:
            return
        async with self._db_pool.connection() as conn:
            await settle_llm_cost(
                conn,
                run_id=request.run_id,
                call_key=call_key,
                actual_usd=response.cost_usd,
                tokens=response.tokens,
                pricing_version=response.pricing_version,
                latency_ms=response.latency_ms,
                global_daily_cap_usd=self._global_daily_cap_usd,
            )

    async def _abandon(self, run_id: UUID | None, call_key: str) -> None:
        if self._db_pool is None or run_id is None:
            return
        async with self._db_pool.connection() as conn:
            await abandon_llm_cost(
                conn,
                run_id=run_id,
                call_key=call_key,
                global_daily_cap_usd=self._global_daily_cap_usd,
            )

    def _record_failure(
        self, request: _Request, model_spec: str, reason: str, exc: Exception
    ) -> None:
        # A refusal or an oversized prompt says nothing about the health of the model.
        if reason in ("transient_error", "safety_block", "rejected"):
            self._breaker.record_failure(model_spec)
        _count_call(request.stage, model_spec, reason)
        # A rejection needs the operator: a wrong key, an unknown model or no credit.
        log = logger.error if reason == "rejected" else logger.warning
        log(
            "llm_call_failed",
            run_id=str(request.run_id) if request.run_id else None,
            stage=request.stage,
            model=model_spec,
            reason=reason,
            error=f"{type(exc).__name__}: {str(exc)[:400]}",
            status_code=getattr(exc, "status_code", None),
        )

    def _record_success(self, request: _Request, model_spec: str, response: _Response[Any]) -> None:
        self._breaker.record_success(model_spec)
        _count_call(request.stage, model_spec, "ok")
        provider, model_name = parse_model_spec(model_spec)
        labels = {"provider": provider, "model": model_name, "stage": request.stage}
        wk_llm_call_duration_seconds.labels(**labels).observe(response.latency_ms / 1000.0)
        for kind, count in response.tokens.as_metrics_dict().items():
            if count > 0:
                wk_llm_tokens_total.labels(**labels, token_kind=kind).inc(count)
        wk_llm_cost_usd_total.labels(**labels, mode=request.mode).inc(float(response.cost_usd))


def _fallback_reason(exc: Exception) -> str | None:
    """Why the next model should be tried, or None when that would not help."""
    if isinstance(exc, PromptTooLargeError):
        return "prompt_too_large"
    if isinstance(exc, ProviderSafetyBlockError):
        return "safety_block"
    if isinstance(exc, ModelRefusalError):
        return "refusal"
    if is_transient_provider_exception(exc):
        return "transient_error"
    return "rejected" if is_provider_rejection(exc) else None


def _wrong_form_hint(response: _Response[Any], max_output_tokens: int) -> HumanMessage:
    if was_cut_off(response.raw, response.parse_error):
        problem = (
            "Your previous response was cut off at the output limit of "
            f"{max_output_tokens} tokens, so it was unusable. Return a "
            "complete but much shorter response, at most half that length: keep "
            "only the most important items."
        )
    else:
        problem = (
            "Your previous response did not match the required JSON schema. "
            f"Validation error: {type(response.parse_error).__name__}."
        )
    return HumanMessage(
        content=f"{problem} Return valid JSON strictly matching the schema "
        "with all required fields."
    )


def _log_call(
    stage: str,
    model_spec: str,
    tokens: TokenUsage,
    cost_usd: Decimal,
    latency_ms: int,
    **details: Any,
) -> None:
    logger.info(
        "llm_call",
        stage=stage,
        model=model_spec,
        tokens=tokens.as_metrics_dict(),
        cost_usd=float(cost_usd),
        latency_ms=latency_ms,
        **details,
    )


def _count_call(stage: str, model_spec: str, outcome: str) -> None:
    provider, model_name = parse_model_spec(model_spec)
    wk_llm_calls_total.labels(
        provider=provider, model=model_name, stage=stage, outcome=outcome
    ).inc()


def _count_fallback(stage: str, from_model: str, to_model: str, reason: str) -> None:
    wk_llm_fallbacks_total.labels(
        stage=stage, from_model=from_model, to_model=to_model, reason=reason
    ).inc()


def make_embedding_usage_recorder(
    *,
    db_pool: AsyncConnectionPool[Any],
    pricing: PricingConfig,
    global_daily_cap_usd: Decimal | None = None,
) -> Callable[..., Awaitable[None]]:
    """Return the callback with which ``EmbeddingClient`` books the cost of its calls."""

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
        record_usage(model, tokens, actual_usd)
        _log_call(stage, model_spec, tokens, actual_usd, latency_ms)

    return _record
