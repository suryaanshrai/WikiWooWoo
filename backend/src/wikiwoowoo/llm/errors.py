"""Errors of the model gateway."""

from __future__ import annotations

from wikiwoowoo.core.errors import AppError


class LLMError(AppError):
    http_status = 502
    default_code = "llm_error"


class TransientProviderError(LLMError):
    """The provider is busy or unreachable; another model may answer."""

    default_code = "provider_transient_error"


class ProviderSafetyBlockError(LLMError):
    """Gemini blocked the prompt or the answer."""

    default_code = "provider_safety_block"


class ModelRefusalError(LLMError):
    """The model refused to answer."""

    default_code = "model_refusal"


class OutputParseError(LLMError):
    """Structured output parsing/validation error on a single provider response."""

    default_code = "output_parse_error"


class InvalidModelOutputError(LLMError):
    """The answer did not fit the schema, twice."""

    default_code = "invalid_model_output"


class ProviderUnavailableError(LLMError):
    """Every model of the stage failed."""

    http_status = 503
    default_code = "provider_unavailable"


class CostReserveReachedError(LLMError):
    """The call could cost more than the run may still spend."""

    http_status = 409
    default_code = "cost_cap"


class PromptTooLargeError(LLMError):
    """The prompt is over the model's input limit."""

    http_status = 400
    default_code = "prompt_too_large"
