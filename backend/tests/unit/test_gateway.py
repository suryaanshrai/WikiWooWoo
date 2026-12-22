"""The model gateway: retries, fallbacks, breaker and message rules."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import anthropic
import httpx
import openai
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_google_genai.chat_models import GoogleInvalidRequestError
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from structlog.testing import capture_logs

from tests.unit.llm_helpers import (
    PRESETS_PATH,
    PRICING_PATH,
    FakeChatModel,
    SampleAnswer,
    all_provider_secrets,
)
from wikiwoowoo.core.logging import redact_text
from wikiwoowoo.llm.breaker import CircuitBreaker
from wikiwoowoo.llm.errors import (
    InvalidModelOutputError,
    ModelRefusalError,
    PromptTooLargeError,
    ProviderSafetyBlockError,
    ProviderUnavailableError,
    TransientProviderError,
)
from wikiwoowoo.llm.factory import (
    build_provider_kwargs,
    load_provider_libraries,
    prepare_messages_for_provider,
)
from wikiwoowoo.llm.gateway import ModelGateway
from wikiwoowoo.llm.presets import Effort, compute_answer_reserve_usd, load_presets_config
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.llm.responses import check_response_safety_and_refusal
from wikiwoowoo.llm.schemas import validate_structured_schema

pytestmark = pytest.mark.unit


def test_model_schemas_must_be_strict() -> None:
    assert validate_structured_schema(SampleAnswer) == []

    class _NoForbid(BaseModel):
        a: str

    class _WithDefault(BaseModel):
        model_config = ConfigDict(extra="forbid")
        a: str
        b: str = "x"

    class _WithUnion(BaseModel):
        model_config = ConfigDict(extra="forbid")
        a: str | None = Field(...)

    assert any("extra='forbid'" in p for p in validate_structured_schema(_NoForbid))
    assert any("missing from 'required'" in p for p in validate_structured_schema(_WithDefault))
    assert any("anyOf" in p for p in validate_structured_schema(_WithUnion))


def test_each_model_gets_the_thinking_level_in_its_own_words() -> None:
    def options(provider: str, model: str, effort: Effort | None) -> dict[str, Any]:
        limits: dict[str, Any] = {"max_output_tokens": 9, "timeout_seconds": 9, "max_retries": 0}
        return build_provider_kwargs(provider, model, effort=effort, **limits)

    assert "thinking" not in options("anthropic", "claude-haiku-5-5", None)
    haiku = options("anthropic", "claude-haiku-5-5", "none")
    assert haiku["thinking"] == {"type": "disabled"}
    sonnet = options("anthropic", "claude-sonnet-5-5", "none")
    assert sonnet["thinking"] == {"type": "between_tools"}
    low = options("anthropic", "claude-sonnet-5-5", "low")
    assert low["output_config"] == {"effort": "low"}
    assert options("openai", "gpt-6.2-sol", "none")["reasoning"] == {"effort": "low"}
    assert "reasoning" not in options("openai", "gpt-6-luna", "low")


def test_messages_fit_the_rules_of_each_provider() -> None:
    ant_kw = build_provider_kwargs(
        "anthropic", "claude-sonnet-5-5", max_output_tokens=1000, timeout_seconds=90, max_retries=2
    )
    assert "temperature" not in ant_kw
    assert "top_p" not in ant_kw
    assert "top_k" not in ant_kw
    assert ant_kw["max_tokens"] == 1000

    oai_kw = build_provider_kwargs(
        "openai", "gpt-6.2-sol", max_output_tokens=2000, timeout_seconds=90, max_retries=2
    )
    assert oai_kw["max_completion_tokens"] == 2000
    assert oai_kw["stream_usage"] is True
    assert oai_kw["reasoning"] == {"effort": "low"}

    gem_kw = build_provider_kwargs(
        "google_genai",
        "gemini-4-hydrogen",
        max_output_tokens=2000,
        timeout_seconds=90,
        max_retries=1,
    )
    assert gem_kw["max_retries"] == 1
    assert gem_kw["max_output_tokens"] == 2000

    msgs = [SystemMessage(content="Static system"), HumanMessage(content="Question")]
    ant_cached = prepare_messages_for_provider(
        msgs, provider="anthropic", model_name="claude-haiku-5-5", prompt_cache=True
    )
    assert isinstance(ant_cached[0].content, list)
    assert "cache_control" in ant_cached[0].content[0]

    # Other providers do not know cache_control.
    oai_clean = prepare_messages_for_provider(
        ant_cached, provider="openai", model_name="gpt-6-luna", prompt_cache=True
    )
    assert isinstance(oai_clean[0].content, list)
    assert "cache_control" not in oai_clean[0].content[0]

    with pytest.raises(PromptTooLargeError):
        prepare_messages_for_provider(
            [HumanMessage(content="x" * 260_000)],
            provider="anthropic",
            model_name="claude-haiku-5-5",
            prompt_cache=False,
        )

    with pytest.raises(ValueError, match="non-empty HumanMessage"):
        prepare_messages_for_provider(
            [SystemMessage(content="sys"), HumanMessage(content="   ")],
            provider="anthropic",
            model_name="claude-sonnet-5-5",
            prompt_cache=False,
        )

    with pytest.raises(ProviderSafetyBlockError):
        check_response_safety_and_refusal(
            "google_genai", AIMessage(content="", response_metadata={"finish_reason": "SAFETY"})
        )
    with pytest.raises(ModelRefusalError):
        check_response_safety_and_refusal(
            "anthropic", AIMessage(content="", response_metadata={"stop_reason": "refusal"})
        )
    with pytest.raises(ModelRefusalError):
        check_response_safety_and_refusal(
            "openai",
            AIMessage(content=[{"type": "refusal", "refusal": "nope"}], response_metadata={}),
        )


def test_breaker_skips_a_failing_model_until_a_probe_succeeds() -> None:
    now = [100.0]
    cb = CircuitBreaker(
        failure_threshold=3,
        window_seconds=60.0,
        open_seconds=60.0,
        clock=lambda: now[0],
    )
    chain = ["anthropic:m1", "openai:m2"]

    assert cb.record_failure("anthropic:m1") is False
    assert cb.record_failure("anthropic:m1") is False
    assert cb.record_failure("anthropic:m1") is True
    assert cb.is_open("anthropic:m1") is True
    assert cb.select_chain(chain) == ["openai:m2"]

    # With every model blocked, all are tried again rather than none.
    for _ in range(3):
        cb.record_failure("openai:m2")
    assert cb.select_chain(chain) == chain

    # After 60 s one probe is allowed.
    now[0] = 161.0
    assert cb.allow_attempt("anthropic:m1") is True
    assert cb.allow_attempt("anthropic:m1") is False
    cb.record_success("anthropic:m1")
    assert cb.is_open("anthropic:m1") is False


async def test_failed_calls_use_the_next_model_and_bad_output_is_retried() -> None:
    presets = load_presets_config(PRESETS_PATH)
    pricing = load_pricing_config(PRICING_PATH)
    seen_retries: dict[str, int] = {}

    def _builder(model_spec: str, **kwargs: Any) -> FakeChatModel:
        seen_retries[model_spec] = kwargs["max_retries"]

        async def _handler(_messages: Any) -> Any:
            if model_spec.startswith("anthropic:"):
                raise TransientProviderError("429 rate limited")
            raw = AIMessage(
                content="ok",
                usage_metadata={"input_tokens": 100, "output_tokens": 40, "total_tokens": 140},
            )
            return {
                "raw": raw,
                "parsed": SampleAnswer(summary="Fallback worked", confidence="high"),
                "parsing_error": None,
            }

        return FakeChatModel(_handler)

    gw = ModelGateway(
        presets=presets,
        pricing=pricing,
        secrets=all_provider_secrets(),
        model_builder=_builder,
    )
    res = await gw.invoke_structured(
        stage="analyze",
        schema=SampleAnswer,
        messages=[HumanMessage(content="Test question")],
        mode="fast",
    )
    assert res.provider == "openai"
    assert res.fallback_from == "anthropic:claude-haiku-5-5"
    assert seen_retries["anthropic:claude-haiku-5-5"] == 1

    # Unusable output is retried once with the same model.
    parse_calls = 0

    def _parse_fail_builder(model_spec: str, **kwargs: Any) -> FakeChatModel:
        seen_retries[f"write:{model_spec}"] = kwargs["max_retries"]

        async def _handler(_messages: Any) -> Any:
            nonlocal parse_calls
            parse_calls += 1
            return {
                "raw": AIMessage(
                    content="bad",
                    usage_metadata={"input_tokens": 50, "output_tokens": 10, "total_tokens": 60},
                ),
                "parsed": None,
                "parsing_error": ValueError("invalid json"),
            }

        return FakeChatModel(_handler)

    gw_parse = ModelGateway(
        presets=presets,
        pricing=pricing,
        secrets=all_provider_secrets(),
        model_builder=_parse_fail_builder,
    )
    with pytest.raises(InvalidModelOutputError):
        await gw_parse.invoke_structured(
            stage="write",
            schema=SampleAnswer,
            messages=[HumanMessage(content="Write")],
            mode="fast",
        )
    assert parse_calls == 6  # each of the three models gets two tries
    assert seen_retries["write:anthropic:claude-haiku-5-5"] == 2

    def _all_fail_builder(model_spec: str, **kwargs: Any) -> FakeChatModel:
        async def _handler(_messages: Any) -> Any:
            raise TimeoutError("timed out")

        return FakeChatModel(_handler)

    gw_fail = ModelGateway(
        presets=presets,
        pricing=pricing,
        secrets=all_provider_secrets(),
        model_builder=_all_fail_builder,
    )
    with pytest.raises(ProviderUnavailableError):
        await gw_fail.invoke_structured(
            stage="analyze",
            schema=SampleAnswer,
            messages=[HumanMessage(content="Fail all")],
            mode="fast",
        )


def _http_error(error_class: Any, status: int) -> Exception:
    response = httpx.Response(status, request=httpx.Request("POST", "https://provider.test"))
    message = "refused key sk-proj-0123456789abcdef"
    error: Exception = error_class(message, response=response, body=None)
    return error


REJECTIONS = [
    _http_error(anthropic.AuthenticationError, 401),
    _http_error(anthropic.PermissionDeniedError, 403),
    _http_error(anthropic.NotFoundError, 404),
    _http_error(anthropic.BadRequestError, 400),  # no credit left
    _http_error(openai.AuthenticationError, 401),
    GoogleInvalidRequestError("400 API key not valid"),
]


def _rejecting_gateway(error: Exception, rejected_providers: tuple[str, ...]) -> ModelGateway:
    def _builder(model_spec: str, **_kwargs: Any) -> FakeChatModel:
        async def _handler(_messages: Any) -> Any:
            if model_spec.startswith(rejected_providers):
                raise error
            answer = SampleAnswer(summary="ok", confidence="high")
            return {"raw": AIMessage(content="ok"), "parsed": answer, "parsing_error": None}

        return FakeChatModel(_handler)

    return ModelGateway(
        presets=load_presets_config(PRESETS_PATH),
        pricing=load_pricing_config(PRICING_PATH),
        secrets=all_provider_secrets(),
        model_builder=_builder,
    )


async def _ask(gateway: ModelGateway, preset_id: str | None = None) -> str:
    res = await gateway.invoke_structured(
        stage="analyze",
        schema=SampleAnswer,
        messages=[HumanMessage(content="Q")],
        mode="fast",
        preset_id=preset_id,
    )
    return res.provider


@pytest.mark.parametrize("error", REJECTIONS, ids=lambda e: type(e).__name__)
async def test_a_rejected_key_or_model_is_followed_by_the_next_model(error: Exception) -> None:
    with capture_logs() as logs:
        assert await _ask(_rejecting_gateway(error, ("anthropic",))) == "openai"
    failure = next(entry for entry in logs if entry["event"] == "llm_call_failed")
    assert failure["log_level"] == "error"
    assert failure["model"] == "anthropic:claude-haiku-5-5"
    assert str(error) in failure["error"]
    assert "sk-proj" not in redact_text(failure["error"])

    with pytest.raises(ProviderUnavailableError):
        await _ask(_rejecting_gateway(error, ("anthropic", "openai", "google_genai")))


async def test_a_run_with_a_renamed_preset_uses_the_active_one() -> None:
    gateway = _rejecting_gateway(REJECTIONS[0], ("nobody",))
    assert await _ask(gateway, preset_id="fast-of-last-week") == "anthropic"


def test_the_answer_reserve_of_the_detailed_preset_is_not_zero() -> None:
    presets = load_presets_config(PRESETS_PATH)
    pricing = load_pricing_config(PRICING_PATH)
    assert compute_answer_reserve_usd(presets.presets["detailed-p6-v1"], pricing) > Decimal("0")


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
    return SampleAnswer.model_validate_json('{"summary": "very long')


@pytest.mark.parametrize(
    "cut_off", [_cut_off_anthropic, _cut_off_openai_chat, _cut_off_openai_responses]
)
async def test_answer_cut_off_at_output_cap_is_retried_with_a_shorter_request(
    cut_off: Callable[[], Any],
) -> None:
    prompts: list[str] = []
    options: list[tuple[int, str | None]] = []

    def _builder(_spec: str, **kwargs: Any) -> FakeChatModel:
        options.append((kwargs["max_output_tokens"], kwargs["effort"]))

        async def _handler(messages: Any) -> Any:
            prompts.append(str(messages[-1].content))
            if len(prompts) == 1:
                return cut_off()
            return {
                "raw": AIMessage(content="ok"),
                "parsed": SampleAnswer(summary="Short", confidence="high"),
                "parsing_error": None,
            }

        return FakeChatModel(_handler)

    gateway = ModelGateway(
        presets=load_presets_config(PRESETS_PATH),
        pricing=load_pricing_config(PRICING_PATH),
        secrets=all_provider_secrets(),
        model_builder=_builder,
    )
    res = await gateway.invoke_structured(
        stage="write", schema=SampleAnswer, messages=[HumanMessage(content="Q")], mode="fast"
    )
    assert res.parsed.summary == "Short"
    assert len(prompts) == 2
    assert "cut off" in prompts[1]
    assert "shorter" in prompts[1]
    assert options == [(4000, "low"), (8000, "none")]


async def test_a_model_that_answers_too_long_twice_is_followed_by_the_next_model() -> None:
    def _builder(spec: str, **_kwargs: Any) -> FakeChatModel:
        async def _handler(_messages: Any) -> Any:
            if spec.startswith("anthropic"):
                return _cut_off_anthropic()
            answer = SampleAnswer(summary="Half \ud83d of an emoji\x00", confidence="high")
            return {"raw": AIMessage(content="ok"), "parsed": answer, "parsing_error": None}

        return FakeChatModel(_handler)

    gateway = ModelGateway(
        presets=load_presets_config(PRESETS_PATH),
        pricing=load_pricing_config(PRICING_PATH),
        secrets=all_provider_secrets(),
        model_builder=_builder,
    )
    res = await gateway.invoke_structured(
        stage="overview", schema=SampleAnswer, messages=[HumanMessage(content="Q")], mode="fast"
    )
    assert res.provider == "openai"
    assert res.fallback_from == "anthropic:claude-haiku-5-5"
    assert res.parsed.summary == "Half  of an emoji"


async def test_plain_schema_error_is_not_reported_as_cut_off() -> None:
    prompts: list[str] = []

    def _builder(_spec: str, **_kwargs: Any) -> FakeChatModel:
        async def _handler(messages: Any) -> Any:
            prompts.append(str(messages[-1].content))
            raise ValidationError.from_exception_data("X", [])

        return FakeChatModel(_handler)

    gateway = ModelGateway(
        presets=load_presets_config(PRESETS_PATH),
        pricing=load_pricing_config(PRICING_PATH),
        secrets=all_provider_secrets(),
        model_builder=_builder,
    )
    with pytest.raises(Exception, match="invalid structured output twice"):
        await gateway.invoke_structured(
            stage="write", schema=SampleAnswer, messages=[HumanMessage(content="Q")], mode="fast"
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


@pytest.mark.unit
def test_worker_start_loads_each_provider_once(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[str] = []
    monkeypatch.setattr(
        "wikiwoowoo.llm.factory.build_chat_model", lambda spec, **_kw: built.append(spec)
    )
    load_provider_libraries(["anthropic:a", "openai:b", "anthropic:c"])
    assert sorted(spec.partition(":")[0] for spec in built) == ["anthropic", "openai"]
