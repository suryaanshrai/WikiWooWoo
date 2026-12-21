"""Chat model factory and per-provider quirk adapter (llm-providers.md §3)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage

from wikiwoowoo.llm.errors import (
    ModelRefusalError,
    PromptTooLargeError,
    ProviderSafetyBlockError,
)
from wikiwoowoo.llm.presets import SUPPORTED_PROVIDERS
from wikiwoowoo.llm.pricing import estimate_input_tokens

HAIKU_5_5_TOKEN_HARD_LIMIT = 95_000
_REASONING_EFFORT_PREFIXES: tuple[str, ...] = ("gpt-6.2-sol", "o1", "o3", "o4", "gpt-5")
_GEMINI_SAFETY_FINISH_REASONS: frozenset[str] = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"}
)


def parse_model_spec(model_spec: str) -> tuple[str, str]:
    """Parse ``provider:model`` spec and validate provider support."""
    raw = model_spec.strip()
    if ":" not in raw:
        raise ValueError(f"Model spec must be 'provider:model', got {model_spec!r}")
    provider, model_name = raw.split(":", 1)
    prov = provider.strip().lower()
    name = model_name.strip()
    if prov not in SUPPORTED_PROVIDERS:
        raise ValueError(
            f"Unsupported provider {provider!r}; expected one of {sorted(SUPPORTED_PROVIDERS)}"
        )
    if not name:
        raise ValueError(f"Empty model name in {model_spec!r}")
    return prov, name


def is_reasoning_mandatory_model(model_name: str) -> bool:
    """Return True if an OpenAI model requires ``reasoning={'effort': ...}``."""
    lowered = model_name.strip().lower()
    return any(lowered.startswith(prefix) for prefix in _REASONING_EFFORT_PREFIXES)


def build_provider_kwargs(
    provider: str,
    model_name: str,
    *,
    max_output_tokens: int,
    timeout_seconds: float,
    max_retries: int,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Build per-provider kwargs isolating SDK quirks (llm-providers.md §3)."""
    prov = provider.strip().lower()
    kwargs: dict[str, Any] = {
        "timeout": timeout_seconds,
        "max_retries": max_retries,
    }

    if prov == "anthropic":
        # NEVER pass temperature, top_p, or top_k to Claude 4.7+/5.x (HTTP 400).
        kwargs["max_tokens"] = max_output_tokens
        if api_key:
            kwargs["api_key"] = api_key
        return kwargs

    if prov == "openai":
        kwargs["max_completion_tokens"] = max_output_tokens
        kwargs["stream_usage"] = True
        if is_reasoning_mandatory_model(model_name):
            kwargs["reasoning"] = {"effort": "low"}
        if api_key:
            kwargs["api_key"] = api_key
        return kwargs

    if prov == "google_genai":
        # Override SDK default max_retries=6 explicitly.
        kwargs["max_output_tokens"] = max_output_tokens
        if api_key:
            kwargs["google_api_key"] = api_key
        return kwargs

    raise ValueError(f"Unsupported LLM provider: {provider!r}")


def message_char_count(messages: Sequence[BaseMessage]) -> int:
    """Count total text characters across messages for conservative token estimation."""
    total = 0
    for msg in messages:
        content = msg.content
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, str):
                    total += len(block)
                elif isinstance(block, dict):
                    text = block.get("text")
                    if isinstance(text, str):
                        total += len(text)
    return total


def validate_anthropic_messages(messages: Sequence[BaseMessage], model_name: str) -> None:
    """Enforce Anthropic non-empty HumanMessage and Haiku 5.5 95k-token guard."""
    has_non_empty_human = False
    for msg in messages:
        if isinstance(msg, HumanMessage):
            if isinstance(msg.content, str) and msg.content.strip():
                has_non_empty_human = True
            elif isinstance(msg.content, list):
                for block in msg.content:
                    if isinstance(block, str) and block.strip():
                        has_non_empty_human = True
                    elif isinstance(block, dict) and str(block.get("text", "")).strip():
                        has_non_empty_human = True
    if not has_non_empty_human:
        raise ValueError("Anthropic requests require at least one non-empty HumanMessage")

    if "haiku-5-5" in model_name.lower() or "haiku-5.5" in model_name.lower():
        est = estimate_input_tokens(message_char_count(messages), "anthropic")
        if est > HAIKU_5_5_TOKEN_HARD_LIMIT:
            raise PromptTooLargeError(
                f"Prompt ({est} est tokens) exceeds Haiku 5.5 safe limit "
                f"({HAIKU_5_5_TOKEN_HARD_LIMIT})"
            )


def _clone_without_cache_control(msg: BaseMessage) -> BaseMessage:
    content = msg.content
    if not isinstance(content, list):
        return msg
    cleaned: list[str | dict[Any, Any]] = []
    changed = False
    for block in content:
        if isinstance(block, dict) and "cache_control" in block:
            copied = {k: v for k, v in block.items() if k != "cache_control"}
            cleaned.append(copied)
            changed = True
        else:
            cleaned.append(block)
    if not changed:
        return msg
    return msg.model_copy(update={"content": cleaned})


def _attach_anthropic_cache_control(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    result = list(messages)
    if not result:
        return result
    # Cache the static prefix (first system message or first message if present).
    target_idx = 0
    msg = result[target_idx]
    content = msg.content
    if isinstance(content, str):
        if content:
            result[target_idx] = msg.model_copy(
                update={
                    "content": [
                        {
                            "type": "text",
                            "text": content,
                            "cache_control": {"type": "ephemeral"},
                        }
                    ]
                }
            )
    elif isinstance(content, list) and content:
        last_block = content[-1]
        if isinstance(last_block, dict) and "cache_control" not in last_block:
            updated_blocks = list(content)
            updated_blocks[-1] = {**last_block, "cache_control": {"type": "ephemeral"}}
            result[target_idx] = msg.model_copy(update={"content": updated_blocks})
    return result


def prepare_messages_for_provider(
    messages: Sequence[BaseMessage],
    *,
    provider: str,
    model_name: str,
    prompt_cache: bool,
) -> list[BaseMessage]:
    """Attach Anthropic ``cache_control`` only for Anthropic cached stages; strip elsewhere."""
    prov = provider.strip().lower()
    if prov == "anthropic":
        validate_anthropic_messages(messages, model_name)
        if prompt_cache:
            return _attach_anthropic_cache_control(messages)
        return [_clone_without_cache_control(m) for m in messages]
    return [_clone_without_cache_control(m) for m in messages]


def check_response_safety_and_refusal(provider: str, raw_message: Any) -> None:
    """Convert non-raising safety blocks and refusals into typed LLM errors."""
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


def build_chat_model(
    model_spec: str,
    *,
    max_output_tokens: int,
    timeout_seconds: float,
    max_retries: int,
    api_key: str | None = None,
) -> Any:
    """Instantiate a chat model via ``langchain.chat_models.init_chat_model``."""
    from langchain.chat_models import init_chat_model

    provider, model_name = parse_model_spec(model_spec)
    kwargs = build_provider_kwargs(
        provider,
        model_name,
        max_output_tokens=max_output_tokens,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        api_key=api_key,
    )
    return init_chat_model(model_spec, **kwargs)
