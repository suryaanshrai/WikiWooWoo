"""Unit tests for M3: presets, pricing, 5-bucket usage, schemas, breaker, gateway, redaction."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from wikiwoowoo.core.config import SecretsBundle, load_settings
from wikiwoowoo.core.errors import ConfigError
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
    check_response_safety_and_refusal,
    prepare_messages_for_provider,
)
from wikiwoowoo.llm.gateway import ModelGateway
from wikiwoowoo.llm.presets import (
    compute_answer_reserve_usd,
    load_presets_config,
    validate_presets_startup,
)
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.llm.schemas import StrictLLMOutput, validate_structured_schema
from wikiwoowoo.llm.tracing import LangfuseTracer, redact_trace_data
from wikiwoowoo.llm.usage import TokenUsage, normalize_usage_metadata

REPO_ROOT = Path(__file__).resolve().parents[3]
PRESETS_PATH = REPO_ROOT / "config" / "model-presets.yaml"
PRICING_PATH = REPO_ROOT / "config" / "pricing.yaml"


class _SampleAnswer(StrictLLMOutput):
    summary: str
    confidence: str


def _all_provider_secrets() -> SecretsBundle:
    return SecretsBundle(
        anthropic_api_key=SecretStr("sk-ant-test-placeholder"),
        openai_api_key=SecretStr("sk-openai-test-placeholder"),
        gemini_api_key=SecretStr("AIzaTestPlaceholderKey0000000000"),
    )


@pytest.mark.unit
def test_presets_and_pricing_startup_validation() -> None:
    presets = load_presets_config(PRESETS_PATH)
    pricing = load_pricing_config(PRICING_PATH)

    reserves = validate_presets_startup(
        presets,
        pricing,
        secrets=_all_provider_secrets(),
        embedding_model="openai:text-embedding-3-small",
        run_cost_cap_usd=Decimal("0.50"),
        require_keys=True,
    )
    assert "fast" in reserves and "detailed" in reserves
    assert reserves["fast"] < Decimal("0.25")
    assert reserves["detailed"] < Decimal("0.25")

    # Missing provider key fails fast.
    with pytest.raises(ConfigError, match="anthropic_api_key"):
        validate_presets_startup(
            presets,
            pricing,
            secrets=SecretsBundle(
                openai_api_key=SecretStr("sk-test"),
                gemini_api_key=SecretStr("AIzaTest"),
            ),
            embedding_model="openai:text-embedding-3-small",
            run_cost_cap_usd=Decimal("0.50"),
        )

    # Missing embedding model in pricing fails fast.
    with pytest.raises(ConfigError, match="missing from pricing.yaml"):
        validate_presets_startup(
            presets,
            pricing,
            secrets=_all_provider_secrets(),
            embedding_model="openai:nonexistent-embedding",
            run_cost_cap_usd=Decimal("0.50"),
        )

    # ANSWER_RESERVE_USD >= 50% of cap fails fast.
    with pytest.raises(ConfigError, match="ANSWER_RESERVE_USD"):
        validate_presets_startup(
            presets,
            pricing,
            secrets=_all_provider_secrets(),
            embedding_model="openai:text-embedding-3-small",
            run_cost_cap_usd=Decimal("0.10"),
        )


@pytest.mark.unit
def test_pricing_effective_dates_roll_over() -> None:
    pricing = load_pricing_config(PRICING_PATH)

    before = pricing.get_rate(
        "google_genai:gemini-3.8-flash", at=datetime(2026, 12, 31, 23, 59, tzinfo=UTC)
    )
    after = pricing.get_rate(
        "google_genai:gemini-3.8-flash", at=datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    )
    assert before.input_per_1m == Decimal("0.75")
    assert after.input_per_1m == Decimal("1.50")
    assert after.output_per_1m == Decimal("7.50")

    h_before = pricing.get_rate(
        "google_genai:gemini-4-hydrogen", at=datetime(2027, 1, 11, 23, 59, tzinfo=UTC)
    )
    h_after = pricing.get_rate(
        "google_genai:gemini-4-hydrogen", at=datetime(2027, 1, 12, 0, 0, tzinfo=UTC)
    )
    assert h_before.cache_write_per_1m == Decimal("1.50")
    assert h_after.cache_write_per_1m == Decimal("1.875")


@pytest.mark.unit
def test_settings_config_check_validates_real_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://research.example.com")
    monkeypatch.setenv("GLOBAL_DAILY_SPEND_CAP_USD", "10.00")
    monkeypatch.setenv("WIKIMEDIA_USER_AGENT_CONTACT", "ops@example.com")
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", "1025")
    monkeypatch.setenv("SMTP_FROM", "noreply@example.com")
    monkeypatch.setenv("MODEL_PRESETS_PATH", str(PRESETS_PATH))
    monkeypatch.setenv("PRICING_CONFIG_PATH", str(PRICING_PATH))
    monkeypatch.setenv("TAVILY_FALLBACK_ENABLED", "false")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    monkeypatch.setenv("CAPTCHA_ENABLED", "false")

    for name, val in (
        ("db_app_url", "postgresql://wk:pw@localhost/wk"),
        ("jwt_signing_key", "jwt-key"),
        ("token_pepper", "pepper"),
        ("selftest_key", "self"),
        ("anthropic_api_key", "sk-ant-placeholder"),
        ("openai_api_key", "sk-openai-placeholder"),
        ("gemini_api_key", "AIzaPlaceholder"),
    ):
        (tmp_path / name).write_text(val, encoding="utf-8")

    settings = load_settings(secrets_dir=tmp_path, enforce_secret_permissions=False)
    warnings = settings.validate_for_role("api", check_llm_yaml=True)
    assert warnings == []


@pytest.mark.unit
def test_five_bucket_usage_normalization_and_cost() -> None:
    # Anthropic: input_tokens is exclusive of cache_read and cache_creation.
    ant = normalize_usage_metadata(
        "anthropic",
        {
            "input_tokens": 1000,
            "output_tokens": 500,
            "input_token_details": {"cache_read": 400, "cache_creation": 200},
            "output_token_details": {"reasoning": 150},
        },
    )
    assert ant == TokenUsage(1000, 400, 200, 350, 150)
    assert ant.total_input == 1600
    assert ant.total_output == 500

    # OpenAI: input_tokens includes cached; output_tokens includes reasoning.
    oai = normalize_usage_metadata(
        "openai",
        {
            "input_tokens": 1000,
            "output_tokens": 500,
            "input_token_details": {"cache_read": 300, "cache_creation": 100},
            "output_token_details": {"reasoning": 200},
        },
    )
    assert oai == TokenUsage(600, 300, 100, 300, 200)
    assert oai.total_input == 1000
    assert oai.total_output == 500

    # Gemini: prompt_token_count includes cached; candidates_token_count is visible output.
    gem = normalize_usage_metadata(
        "google_genai",
        {"input_tokens": 1200, "output_tokens": 700},
        {
            "usage_metadata": {
                "cached_content_token_count": 200,
                "candidates_token_count": 400,
                "thoughts_token_count": 300,
            }
        },
    )
    assert gem == TokenUsage(1000, 200, 0, 400, 300)
    assert gem.total_input == 1200
    assert gem.total_output == 700

    pricing = load_pricing_config(PRICING_PATH)
    cost, version = pricing.compute_actual_cost_usd(
        "anthropic:claude-sonnet-5-5",
        TokenUsage(1000, 400, 200, 350, 150),
        at=datetime(2026, 6, 1, tzinfo=UTC),
    )
    # (1000*2 + 400*0.2 + 200*2.5 + 500*10) / 1e6 = 7580 / 1e6 = 0.007580
    assert cost == Decimal("0.007580")
    assert version == "2026-01-01T00:00:00Z"


@pytest.mark.unit
def test_structured_output_schema_validator() -> None:
    assert validate_structured_schema(_SampleAnswer) == []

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


@pytest.mark.unit
def test_provider_quirks_cache_hygiene_and_safety() -> None:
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

    # Stripped when routed to OpenAI/Gemini!
    oai_clean = prepare_messages_for_provider(
        ant_cached, provider="openai", model_name="gpt-6-luna", prompt_cache=True
    )
    assert isinstance(oai_clean[0].content, list)
    assert "cache_control" not in oai_clean[0].content[0]

    # Haiku 5.5 > 95k est tokens hard-rejected.
    with pytest.raises(PromptTooLargeError):
        prepare_messages_for_provider(
            [HumanMessage(content="x" * 260_000)],
            provider="anthropic",
            model_name="claude-haiku-5-5",
            prompt_cache=False,
        )

    # Empty HumanMessage rejected for Anthropic.
    with pytest.raises(ValueError, match="non-empty HumanMessage"):
        prepare_messages_for_provider(
            [SystemMessage(content="sys"), HumanMessage(content="   ")],
            provider="anthropic",
            model_name="claude-sonnet-5-5",
            prompt_cache=False,
        )

    # Safety & refusal conversion.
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


@pytest.mark.unit
def test_circuit_breaker_open_half_open_and_bypass() -> None:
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

    # If ALL models open, bypass so chain cannot self-lock.
    for _ in range(3):
        cb.record_failure("openai:m2")
    assert cb.select_chain(chain) == chain

    # After 60s, half-open allows one probe; success closes.
    now[0] = 161.0
    assert cb.allow_attempt("anthropic:m1") is True
    assert cb.allow_attempt("anthropic:m1") is False
    cb.record_success("anthropic:m1")
    assert cb.is_open("anthropic:m1") is False


class _FakeRunnable:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    async def ainvoke(self, messages: Any) -> Any:
        return await self._handler(messages)


class _FakeChatModel:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def with_structured_output(self, schema: Any, **kwargs: Any) -> _FakeRunnable:
        assert kwargs.get("method") == "json_schema"
        assert kwargs.get("include_raw") is True
        return _FakeRunnable(self._handler)


@pytest.mark.unit
async def test_gateway_fallback_parse_retry_and_exhaustion() -> None:
    presets = load_presets_config(PRESETS_PATH)
    pricing = load_pricing_config(PRICING_PATH)
    emitted: list[tuple[str, dict[str, Any]]] = []
    seen_retries: dict[str, int] = {}

    async def _emitter(event_type: str, payload: dict[str, Any]) -> None:
        emitted.append((event_type, payload))

    def _builder(model_spec: str, **kwargs: Any) -> _FakeChatModel:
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
                "parsed": _SampleAnswer(summary="Fallback worked", confidence="high"),
                "parsing_error": None,
            }

        return _FakeChatModel(_handler)

    gw = ModelGateway(
        presets=presets,
        pricing=pricing,
        secrets=_all_provider_secrets(),
        model_builder=_builder,
        event_emitter=_emitter,
    )
    res = await gw.invoke_structured(
        stage="analyze",
        schema=_SampleAnswer,
        messages=[HumanMessage(content="Test question")],
        mode="fast",
    )
    assert res.provider == "openai"
    assert res.fallback_from == "anthropic:claude-haiku-5-5"
    assert seen_retries["anthropic:claude-haiku-5-5"] == 1  # non-writer D-78
    assert emitted and emitted[0][0] == "model.fallback"

    # Writer gets max_retries=2 and parse errors retry SAME model once -> invalid_model_output.
    parse_calls = 0

    def _parse_fail_builder(model_spec: str, **kwargs: Any) -> _FakeChatModel:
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

        return _FakeChatModel(_handler)

    gw_parse = ModelGateway(
        presets=presets,
        pricing=pricing,
        secrets=_all_provider_secrets(),
        model_builder=_parse_fail_builder,
    )
    with pytest.raises(InvalidModelOutputError):
        await gw_parse.invoke_structured(
            stage="write",
            schema=_SampleAnswer,
            messages=[HumanMessage(content="Write")],
            mode="fast",
        )
    assert parse_calls == 2
    assert seen_retries["write:anthropic:claude-sonnet-5-5"] == 2

    # All models failing -> ProviderUnavailableError.
    def _all_fail_builder(model_spec: str, **kwargs: Any) -> _FakeChatModel:
        async def _handler(_messages: Any) -> Any:
            raise TimeoutError("timed out")

        return _FakeChatModel(_handler)

    gw_fail = ModelGateway(
        presets=presets,
        pricing=pricing,
        secrets=_all_provider_secrets(),
        model_builder=_all_fail_builder,
    )
    with pytest.raises(ProviderUnavailableError):
        await gw_fail.invoke_structured(
            stage="analyze",
            schema=_SampleAnswer,
            messages=[HumanMessage(content="Fail all")],
            mode="fast",
        )


@pytest.mark.unit
def test_langfuse_redaction_and_fault_isolation() -> None:
    user_uuid = str(uuid4())
    payload = {
        "user_id": user_uuid,
        "email": "alice@example.com",
        "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.abc.def",
        "nested": {
            "note": "Contact bob@example.org from 203.0.113.10 using wwt_12345678_secretkey",
            "db": "postgresql://wk:supersecret@db:5432/wk",
            "api_key": "sk-ant-1234567890abcdefghijklmnop",
            "turnstile_token": "cf-turnstile-tok",
            "input_tokens": 120,
        },
        "total_tokens": 300,
    }
    redacted = redact_trace_data(payload)
    assert redacted["user_id"] == user_uuid
    assert redacted["email"] == "[REDACTED]"
    assert redacted["authorization"] == "[REDACTED]"
    assert redacted["nested"]["api_key"] == "[REDACTED]"
    assert redacted["nested"]["turnstile_token"] == "[REDACTED]"
    assert redacted["nested"]["input_tokens"] == 120
    assert redacted["total_tokens"] == 300
    assert "bob@example.org" not in redacted["nested"]["note"]
    assert "203.0.113.10" not in redacted["nested"]["note"]
    assert "wwt_" not in redacted["nested"]["note"]
    assert "supersecret" not in redacted["nested"]["db"]

    # Flush failure is isolated and never raises.
    class _BrokenClient:
        public_key = "pk-test"

        def flush(self) -> None:
            raise RuntimeError("langfuse cloud unreachable")

    tracer = LangfuseTracer(enabled=True, client=_BrokenClient())
    assert tracer.flush_safely() is False

    # Answer reserve helper works directly on repo presets.
    presets = load_presets_config(PRESETS_PATH)
    pricing = load_pricing_config(PRICING_PATH)
    assert compute_answer_reserve_usd(presets.get_preset("detailed-p6-v1"), pricing) > Decimal("0")
