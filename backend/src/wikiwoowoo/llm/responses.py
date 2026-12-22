"""Reads what a provider sent back: the parsed answer, refusals and errors."""

from __future__ import annotations

from typing import Any

from langchain_core.exceptions import ModelError
from pydantic import BaseModel, ValidationError

from wikiwoowoo.core.text import strip_control_chars
from wikiwoowoo.llm.errors import (
    ModelRefusalError,
    ProviderSafetyBlockError,
    TransientProviderError,
)

_TRANSIENT_HTTP_STATUSES = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
# Each SDK has its own exception classes, so their names are compared in lower case.
_TRANSIENT_ERROR_NAMES = (
    "ratelimit",
    "timeout",
    "connection",
    "internalserver",
    "serviceunavailable",
    "overloaded",
    "resourceexhausted",
    "deadlineexceeded",
)
_GEMINI_SAFETY_FINISH_REASONS = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"}
)


def is_transient_provider_exception(exc: BaseException) -> bool:
    """Whether another model may still answer: rate limit, server error, timeout, no connection."""
    if isinstance(exc, (TransientProviderError, OSError)):
        return True
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if isinstance(status_code, int) and status_code in _TRANSIENT_HTTP_STATUSES:
        return True
    name = type(exc).__name__.lower()
    return any(token in name for token in _TRANSIENT_ERROR_NAMES)


def is_provider_rejection(exc: Exception) -> bool:
    """Whether the provider refused the request: wrong key, unknown model, no credit."""
    # Errors from Google have no status code, and some from OpenAI and Anthropic are no ModelError.
    return isinstance(exc, ModelError) or isinstance(getattr(exc, "status_code", None), int)


def is_sdk_parse_error(exc: Exception) -> bool:
    """OpenAI's SDK raises on unparseable output instead of returning the raw message."""
    return isinstance(exc, ValidationError) or type(exc).__name__ == "LengthFinishReasonError"


def _clean(value: Any) -> Any:
    """Remove the characters that cannot be stored from every text of an answer."""
    if isinstance(value, str):
        return strip_control_chars(value)
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    return value


def parse_response[T: BaseModel](
    response: dict[str, Any], schema: type[T]
) -> tuple[T | None, Exception | None]:
    """Return the answer or the reason why it does not fit the schema."""
    error = response.get("parsing_error")
    if error is not None:
        return None, error
    parsed = response.get("parsed")
    if isinstance(parsed, BaseModel):
        parsed = parsed.model_dump()
    try:
        return schema.model_validate(_clean(parsed)), None
    except ValidationError as exc:
        return None, exc


def was_cut_off(raw: Any, parse_error: Exception | None) -> bool:
    """Whether the answer stopped at the output token limit."""
    metadata = getattr(raw, "response_metadata", None) or {}
    details = metadata.get("incomplete_details") or {}
    reasons = {
        str(metadata.get("stop_reason")).lower(),
        str(metadata.get("finish_reason")).lower(),
        str(details.get("reason") if isinstance(details, dict) else "").lower(),
    }
    return (
        bool(reasons & {"max_tokens", "length", "max_output_tokens"})
        or type(parse_error).__name__ == "LengthFinishReasonError"
        or "EOF while parsing" in str(parse_error)
    )


def check_response_safety_and_refusal(provider: str, raw_message: Any) -> None:
    """Raise if the answer is a safety block or a refusal; the SDKs return those as normal."""
    if raw_message is None:
        return
    prov = provider.strip().lower()
    resp_meta = getattr(raw_message, "response_metadata", None)
    meta = resp_meta if isinstance(resp_meta, dict) else {}

    if prov == "google_genai":
        prompt_fb = meta.get("prompt_feedback")
        if isinstance(prompt_fb, dict) and prompt_fb.get("block_reason"):
            raise ProviderSafetyBlockError(
                f"Gemini prompt blocked: {prompt_fb.get('block_reason')}"
            )
        finish_reason = str(meta.get("finish_reason") or "").upper()
        if finish_reason in _GEMINI_SAFETY_FINISH_REASONS:
            raise ProviderSafetyBlockError(
                f"Gemini response blocked with finish_reason={finish_reason}"
            )
        return

    if prov == "anthropic":
        stop_reason = str(meta.get("stop_reason") or "").lower()
        if stop_reason == "refusal":
            raise ModelRefusalError("Anthropic model returned stop_reason='refusal'")
        return

    if prov == "openai":
        refusal = meta.get("refusal")
        if refusal:
            raise ModelRefusalError("OpenAI model refused the request")
        additional = getattr(raw_message, "additional_kwargs", None)
        if isinstance(additional, dict) and additional.get("refusal"):
            raise ModelRefusalError("OpenAI model refused the request")
        content = getattr(raw_message, "content", None)
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "refusal":
                    raise ModelRefusalError("OpenAI model emitted a refusal content block")
