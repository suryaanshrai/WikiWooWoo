"""Builds chat models and hides the differences between the providers."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage

from wikiwoowoo.llm.errors import PromptTooLargeError
from wikiwoowoo.llm.presets import Effort, parse_model_spec
from wikiwoowoo.llm.pricing import estimate_input_tokens

HAIKU_5_5_TOKEN_HARD_LIMIT = 95_000
_REASONING_EFFORT_PREFIXES: tuple[str, ...] = ("gpt-6.2-sol", "o1", "o3", "o4", "gpt-5")


def is_reasoning_mandatory_model(model_name: str) -> bool:
    """Whether an OpenAI model needs a ``reasoning`` setting."""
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
    effort: Effort | None = None,
) -> dict[str, Any]:
    prov = provider.strip().lower()
    kwargs: dict[str, Any] = {
        "timeout": timeout_seconds,
        "max_retries": max_retries,
    }

    if prov == "anthropic":
        # Claude 4.7 and later answer temperature, top_p or top_k with HTTP 400.
        kwargs["max_tokens"] = max_output_tokens
        if effort == "none":
            # Sonnet 5.5 has its own word for it and refuses "disabled".
            off = "between_tools" if "sonnet-5-5" in model_name else "disabled"
            kwargs["thinking"] = {"type": off}
        elif effort:
            kwargs["output_config"] = {"effort": effort}
        if api_key:
            kwargs["api_key"] = api_key
        return kwargs

    if prov == "openai":
        kwargs["max_completion_tokens"] = max_output_tokens
        kwargs["stream_usage"] = True
        if is_reasoning_mandatory_model(model_name):
            # These models cannot answer without thinking.
            kwargs["reasoning"] = {"effort": effort if effort and effort != "none" else "low"}
        if api_key:
            kwargs["api_key"] = api_key
        return kwargs

    if prov == "google_genai":
        kwargs["max_output_tokens"] = max_output_tokens
        if api_key:
            kwargs["google_api_key"] = api_key
        return kwargs

    raise ValueError(f"Unsupported LLM provider: {provider!r}")


def message_char_count(messages: Sequence[BaseMessage]) -> int:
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
    """Anthropic refuses requests without a user message, and long prompts on Haiku."""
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
    # The first message holds the fixed instructions, which are the same in every call.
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
    """Mark the prompt for caching on Anthropic; other providers reject that mark."""
    prov = provider.strip().lower()
    if prov == "anthropic":
        validate_anthropic_messages(messages, model_name)
        if prompt_cache:
            return _attach_anthropic_cache_control(messages)
        return [_clone_without_cache_control(m) for m in messages]
    return [_clone_without_cache_control(m) for m in messages]


def build_chat_model(
    model_spec: str,
    *,
    max_output_tokens: int,
    timeout_seconds: float,
    max_retries: int,
    api_key: str | None = None,
    effort: Effort | None = None,
) -> Any:
    from langchain.chat_models import init_chat_model

    provider, model_name = parse_model_spec(model_spec)
    kwargs = build_provider_kwargs(
        provider,
        model_name,
        max_output_tokens=max_output_tokens,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        api_key=api_key,
        effort=effort,
    )
    return init_chat_model(model_spec, **kwargs)


def load_provider_libraries(model_specs: Iterable[str]) -> None:
    """Import the client library of each provider, which takes seconds the first time."""
    one_per_provider = {parse_model_spec(spec)[0]: spec for spec in model_specs}
    for spec in one_per_provider.values():
        build_chat_model(
            spec, max_output_tokens=1, timeout_seconds=1, max_retries=0, api_key="unused"
        )
