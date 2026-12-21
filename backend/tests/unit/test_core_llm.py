"""Gateway rules the research core depends on: truncation, breaker recovery, preset stages."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import ValidationError

from tests.unit.test_m3_llm_gateway import (
    PRESETS_PATH,
    PRICING_PATH,
    _all_provider_secrets,
    _FakeChatModel,
    _SampleAnswer,
)
from wikiwoowoo.core.errors import ConfigError
from wikiwoowoo.llm.breaker import CircuitBreaker
from wikiwoowoo.llm.gateway import ModelGateway
from wikiwoowoo.llm.presets import load_presets_config, validate_presets_startup
from wikiwoowoo.llm.pricing import load_pricing_config

pytestmark = pytest.mark.unit


def _cut_off_anthropic() -> Any:
    raw = AIMessage(
        content='{"summary": "very long',
        response_metadata={"stop_reason": "max_tokens"},
        usage_metadata={"input_tokens": 50, "output_tokens": 4000, "total_tokens": 4050},
    )
    return {"raw": raw, "parsed": None, "parsing_error": ValueError("missing fields")}


def _cut_off_openai_chat() -> Any:
    # The OpenAI SDK raises instead of returning the partial message.
    class LengthFinishReasonError(Exception):
        pass

    raise LengthFinishReasonError("length limit was reached")


def _cut_off_openai_responses() -> Any:
    # The Responses API parser validates the cut JSON and raises a pydantic error.
    return _SampleAnswer.model_validate_json('{"summary": "very long')


@pytest.mark.parametrize(
    "cut_off", [_cut_off_anthropic, _cut_off_openai_chat, _cut_off_openai_responses]
)
async def test_answer_cut_off_at_output_cap_is_retried_with_a_shorter_request(
    cut_off: Callable[[], Any],
) -> None:
    prompts: list[str] = []

    def _builder(_spec: str, **_kwargs: Any) -> _FakeChatModel:
        async def _handler(messages: Any) -> Any:
            prompts.append(str(messages[-1].content))
            if len(prompts) == 1:
                return cut_off()
            return {
                "raw": AIMessage(content="ok"),
                "parsed": _SampleAnswer(summary="Short", confidence="high"),
                "parsing_error": None,
            }

        return _FakeChatModel(_handler)

    gateway = ModelGateway(
        presets=load_presets_config(PRESETS_PATH),
        pricing=load_pricing_config(PRICING_PATH),
        secrets=_all_provider_secrets(),
        model_builder=_builder,
    )
    res = await gateway.invoke_structured(
        stage="write", schema=_SampleAnswer, messages=[HumanMessage(content="Q")], mode="fast"
    )
    assert res.parsed.summary == "Short"
    assert len(prompts) == 2
    assert "cut off" in prompts[1]
    assert "shorter" in prompts[1]


async def test_plain_schema_error_is_not_reported_as_cut_off() -> None:
    prompts: list[str] = []

    def _builder(_spec: str, **_kwargs: Any) -> _FakeChatModel:
        async def _handler(messages: Any) -> Any:
            prompts.append(str(messages[-1].content))
            raise ValidationError.from_exception_data("X", [])

        return _FakeChatModel(_handler)

    gateway = ModelGateway(
        presets=load_presets_config(PRESETS_PATH),
        pricing=load_pricing_config(PRICING_PATH),
        secrets=_all_provider_secrets(),
        model_builder=_builder,
    )
    with pytest.raises(Exception, match="invalid structured output twice"):
        await gateway.invoke_structured(
            stage="write", schema=_SampleAnswer, messages=[HumanMessage(content="Q")], mode="fast"
        )
    assert "cut off" not in prompts[1]


def test_breaker_offers_a_model_again_when_its_probe_was_never_used() -> None:
    now = [0.0]
    breaker = CircuitBreaker(clock=lambda: now[0])
    chain = ["anthropic:a", "openai:b"]
    for _ in range(3):
        breaker.record_failure("openai:b")

    now[0] = 61.0
    assert breaker.select_chain(chain) == chain
    breaker.record_success("anthropic:a")  # primary answered, so b was never called

    now[0] = 200.0
    assert breaker.select_chain(chain) == chain


def test_breaker_reopens_after_one_failed_probe() -> None:
    now = [0.0]
    breaker = CircuitBreaker(clock=lambda: now[0])
    for _ in range(3):
        breaker.record_failure("openai:b")
    now[0] = 61.0
    assert breaker.allow_attempt("openai:b") is True
    now[0] = 100.0
    assert breaker.record_failure("openai:b") is True
    now[0] = 159.0
    assert breaker.allow_attempt("openai:b") is False
    now[0] = 161.0
    assert breaker.allow_attempt("openai:b") is True


def test_startup_refuses_a_preset_without_a_stage_the_graph_calls() -> None:
    presets = load_presets_config(PRESETS_PATH)
    del presets.presets[presets.active_presets["fast"]].stages["pick_articles"]
    with pytest.raises(ConfigError, match="pick_articles"):
        validate_presets_startup(
            presets,
            load_pricing_config(PRICING_PATH),
            secrets=_all_provider_secrets(),
            embedding_model="openai:text-embedding-3-small",
            run_cost_cap_usd=Decimal("0.50"),
        )
