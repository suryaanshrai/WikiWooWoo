"""LLM gateway, presets, pricing, usage normalization, circuit breaker, and tracing."""

from typing import TYPE_CHECKING, Any

from wikiwoowoo.llm.breaker import CircuitBreaker
from wikiwoowoo.llm.embeddings import EmbeddingClient, EmbeddingError
from wikiwoowoo.llm.errors import (
    CostReserveReachedError,
    InvalidModelOutputError,
    LLMError,
    ModelRefusalError,
    OutputParseError,
    PromptTooLargeError,
    ProviderSafetyBlockError,
    ProviderUnavailableError,
    TransientProviderError,
)
from wikiwoowoo.llm.factory import (
    build_chat_model,
    build_provider_kwargs,
    check_response_safety_and_refusal,
    parse_model_spec,
    prepare_messages_for_provider,
)

if TYPE_CHECKING:
    from wikiwoowoo.llm.gateway import (
        GatewayResult,
        ModelGateway,
        make_embedding_usage_recorder,
    )
from wikiwoowoo.llm.presets import (
    ModelPresetsConfig,
    PresetConfig,
    StageConfig,
    compute_answer_reserve_usd,
    load_presets_config,
    validate_presets_startup,
)
from wikiwoowoo.llm.pricing import (
    PricingConfig,
    PricingRate,
    estimate_input_tokens,
    load_pricing_config,
    quantize_usd,
)
from wikiwoowoo.llm.schemas import StrictLLMOutput, validate_structured_schema
from wikiwoowoo.llm.tracing import LangfuseTracer, redact_trace_data, redact_trace_string
from wikiwoowoo.llm.usage import TokenUsage, normalize_usage_metadata

__all__ = [
    "CircuitBreaker",
    "CostReserveReachedError",
    "EmbeddingClient",
    "EmbeddingError",
    "GatewayResult",
    "InvalidModelOutputError",
    "LLMError",
    "LangfuseTracer",
    "ModelGateway",
    "ModelPresetsConfig",
    "ModelRefusalError",
    "OutputParseError",
    "PresetConfig",
    "PricingConfig",
    "PricingRate",
    "PromptTooLargeError",
    "ProviderSafetyBlockError",
    "ProviderUnavailableError",
    "StageConfig",
    "StrictLLMOutput",
    "TokenUsage",
    "TransientProviderError",
    "build_chat_model",
    "build_provider_kwargs",
    "check_response_safety_and_refusal",
    "compute_answer_reserve_usd",
    "estimate_input_tokens",
    "load_presets_config",
    "load_pricing_config",
    "make_embedding_usage_recorder",
    "normalize_usage_metadata",
    "parse_model_spec",
    "prepare_messages_for_provider",
    "quantize_usd",
    "redact_trace_data",
    "redact_trace_string",
    "validate_presets_startup",
    "validate_structured_schema",
]


def __getattr__(name: str) -> Any:
    """Lazy-load gateway symbols to avoid circular imports with ``db.repos.ledger``."""
    if name in ("GatewayResult", "ModelGateway", "make_embedding_usage_recorder"):
        from wikiwoowoo.llm import gateway

        return getattr(gateway, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
