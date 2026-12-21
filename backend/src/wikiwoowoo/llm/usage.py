"""Mutually exclusive 5-bucket LLM token accounting (cost-guardrails.md §5)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Five mutually exclusive token counts matching ``llm_usage`` columns.

    - ``input_tokens``: uncached standard input tokens (1.0x)
    - ``cache_read_tokens``: cached input tokens (0.05x-0.10x)
    - ``cache_write_tokens``: cache-write input tokens (1.25x)
    - ``output_tokens``: visible output tokens (1.0x output)
    - ``reasoning_tokens``: hidden thinking/reasoning tokens (1.0x output)
    """

    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0

    def __post_init__(self) -> None:
        for field_name in (
            "input_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "output_tokens",
            "reasoning_tokens",
        ):
            val = getattr(self, field_name)
            if val < 0:
                raise ValueError(f"{field_name} must be non-negative, got {val}")

    @property
    def total_input(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens

    @property
    def total_output(self) -> int:
        return self.output_tokens + self.reasoning_tokens

    def as_metrics_dict(self) -> dict[str, int]:
        return {
            "input": self.input_tokens,
            "cache_read": self.cache_read_tokens,
            "cache_write": self.cache_write_tokens,
            "output": self.output_tokens,
            "reasoning": self.reasoning_tokens,
        }


def _as_non_neg_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, parsed)


def _submap(mapping: Mapping[str, Any] | None, key: str) -> Mapping[str, Any]:
    if not mapping:
        return {}
    val = mapping.get(key)
    return val if isinstance(val, Mapping) else {}


def normalize_usage_metadata(
    provider: str,
    usage_metadata: Mapping[str, Any] | None,
    response_metadata: Mapping[str, Any] | None = None,
) -> TokenUsage:
    """Normalize raw LangChain ``usage_metadata`` into 5 mutually exclusive buckets.

    Prevents double-counting of cached input tokens and reasoning/thinking tokens
    across Anthropic, OpenAI, and Google Gemini.
    """
    prov = provider.strip().lower()
    if prov in ("google", "gemini"):
        prov = "google_genai"

    usage = usage_metadata or {}
    resp = response_metadata or {}
    in_details = _submap(usage, "input_token_details")
    out_details = _submap(usage, "output_token_details")

    total_in = _as_non_neg_int(usage.get("input_tokens"))
    total_out = _as_non_neg_int(usage.get("output_tokens"))

    if prov == "anthropic":
        # Anthropic input_tokens is already exclusive of cache_read & cache_creation.
        # Extended thinking (if reported in output_token_details.reasoning) is inside
        # output_tokens on Anthropic API, so subtract when present and <= total_out.
        cache_read = _as_non_neg_int(
            in_details.get("cache_read")
            if "cache_read" in in_details
            else resp.get("usage", {}).get("cache_read_input_tokens")
            if isinstance(resp.get("usage"), Mapping)
            else 0
        )
        cache_write = _as_non_neg_int(
            in_details.get("cache_creation")
            if "cache_creation" in in_details
            else resp.get("usage", {}).get("cache_creation_input_tokens")
            if isinstance(resp.get("usage"), Mapping)
            else 0
        )
        reasoning = _as_non_neg_int(out_details.get("reasoning"))
        visible_out = max(0, total_out - reasoning)
        return TokenUsage(
            input_tokens=total_in,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            output_tokens=visible_out,
            reasoning_tokens=reasoning,
        )

    if prov == "openai":
        # OpenAI input_tokens includes cached & cache_creation; output_tokens includes reasoning.
        cache_read = _as_non_neg_int(in_details.get("cache_read"))
        cache_write = _as_non_neg_int(
            in_details.get("cache_creation") or in_details.get("cache_write")
        )
        uncached_in = max(0, total_in - cache_read - cache_write)
        reasoning = _as_non_neg_int(out_details.get("reasoning"))
        visible_out = max(0, total_out - reasoning)
        return TokenUsage(
            input_tokens=uncached_in,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            output_tokens=visible_out,
            reasoning_tokens=reasoning,
        )

    if prov == "google_genai":
        # Gemini prompt_token_count (LangChain input_tokens) is inclusive of cache_read.
        # In LangChain google-genai, output_token_details.reasoning holds thoughts_token_count
        # and output_tokens may include reasoning; check response_metadata when available.
        resp_usage = _submap(resp, "usage_metadata")
        cache_read = _as_non_neg_int(
            in_details.get("cache_read")
            if "cache_read" in in_details
            else resp_usage.get("cached_content_token_count")
        )
        cache_write = _as_non_neg_int(
            in_details.get("cache_creation") or in_details.get("cache_write")
        )
        if total_in == 0 and "prompt_token_count" in resp_usage:
            total_in = _as_non_neg_int(resp_usage.get("prompt_token_count"))
        uncached_in = max(0, total_in - cache_read - cache_write)

        reasoning = _as_non_neg_int(
            out_details.get("reasoning")
            if "reasoning" in out_details
            else resp_usage.get("thoughts_token_count")
        )
        if "candidates_token_count" in resp_usage:
            visible_out = _as_non_neg_int(resp_usage.get("candidates_token_count"))
        else:
            visible_out = max(0, total_out - reasoning)
        return TokenUsage(
            input_tokens=uncached_in,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            output_tokens=visible_out,
            reasoning_tokens=reasoning,
        )

    raise ValueError(f"Unsupported LLM provider for usage normalization: {provider!r}")
