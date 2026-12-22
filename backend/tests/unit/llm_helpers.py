"""Shared setup: provider keys and a scripted chat model."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import SecretStr

from wikiwoowoo.core.config import SecretsBundle
from wikiwoowoo.llm.schemas import StrictLLMOutput

REPO_ROOT = Path(__file__).resolve().parents[3]
PRESETS_PATH = REPO_ROOT / "config" / "model-presets.yaml"
PRICING_PATH = REPO_ROOT / "config" / "pricing.yaml"


class SampleAnswer(StrictLLMOutput):
    summary: str
    confidence: str


def all_provider_secrets() -> SecretsBundle:
    return SecretsBundle(
        anthropic_api_key=SecretStr("sk-ant-test-placeholder"),
        openai_api_key=SecretStr("sk-openai-test-placeholder"),
        gemini_api_key=SecretStr("AIzaTestPlaceholderKey0000000000"),
    )


class FakeRunnable:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    async def ainvoke(self, messages: Any, _config: Any = None) -> Any:
        return await self._handler(messages)


class FakeChatModel:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def with_structured_output(self, schema: Any, **kwargs: Any) -> FakeRunnable:
        assert kwargs.get("method") == "json_schema"
        assert kwargs.get("include_raw") is True
        return FakeRunnable(self._handler)
