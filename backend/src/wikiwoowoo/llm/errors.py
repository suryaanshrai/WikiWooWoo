"""Domain exceptions for LLM gateway, providers, structured output, and cost caps."""

from __future__ import annotations

from wikiwoowoo.core.errors import AppError


class LLMError(AppError):
    """Base error for LLM gateway operations."""

    http_status = 502
    default_code = "llm_error"


class TransientProviderError(LLMError):
    """Retryable/fallback-eligible error (429, 5xx, timeout, connection failure)."""

    default_code = "provider_transient_error"


class ProviderSafetyBlockError(LLMError):
    """Gemini prompt/response safety block (converted from non-raising response metadata)."""

    default_code = "provider_safety_block"


class ModelRefusalError(LLMError):
    """Explicit model refusal (non-retryable on same model; may fall back once)."""

    default_code = "model_refusal"


class OutputParseError(LLMError):
    """Structured output parsing/validation error on a single provider response."""

    default_code = "output_parse_error"


class InvalidModelOutputError(LLMError):
    """Structured output remained invalid after the allowed single retry."""

    default_code = "invalid_model_output"


class ProviderUnavailableError(LLMError):
    """Every model in the stage's fallback chain failed."""

    http_status = 503
    default_code = "provider_unavailable"


class CostReserveReachedError(LLMError):
    """Reservation would exceed per-run cap or pre-write research budget."""

    http_status = 409
    default_code = "cost_cap"


class PromptTooLargeError(LLMError):
    """Prompt exceeds a hard model token cliff (e.g. Haiku 5.5 > 95k tokens)."""

    http_status = 400
    default_code = "prompt_too_large"
