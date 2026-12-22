"""Model presets, prices and token counts."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr

from tests.unit.llm_helpers import PRESETS_PATH, PRICING_PATH, all_provider_secrets
from wikiwoowoo.core.config import SecretsBundle, load_settings
from wikiwoowoo.core.errors import ConfigError
from wikiwoowoo.llm.presets import load_presets_config, validate_presets_startup
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.llm.usage import TokenUsage, normalize_usage_metadata

pytestmark = pytest.mark.unit


def test_startup_refuses_incomplete_presets_and_pricing() -> None:
    presets = load_presets_config(PRESETS_PATH)
    pricing = load_pricing_config(PRICING_PATH)

    reserves = validate_presets_startup(
        presets,
        pricing,
        secrets=all_provider_secrets(),
        embedding_model="openai:text-embedding-3-small",
        run_cost_cap_usd=Decimal("0.50"),
        require_keys=True,
    )
    assert "fast" in reserves and "detailed" in reserves
    assert reserves["fast"] < Decimal("0.25")
    assert reserves["detailed"] < Decimal("0.25")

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

    with pytest.raises(ConfigError, match="missing from pricing.yaml"):
        validate_presets_startup(
            presets,
            pricing,
            secrets=all_provider_secrets(),
            embedding_model="openai:nonexistent-embedding",
            run_cost_cap_usd=Decimal("0.50"),
        )

    # The reserve for the answer must be below half of the run's cap.
    with pytest.raises(ConfigError, match="ANSWER_RESERVE_USD"):
        validate_presets_startup(
            presets,
            pricing,
            secrets=all_provider_secrets(),
            embedding_model="openai:text-embedding-3-small",
            run_cost_cap_usd=Decimal("0.10"),
        )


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


def test_shipped_presets_and_pricing_are_valid(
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


def test_each_token_kind_is_counted_once_and_priced() -> None:
    # Anthropic counts cached input apart from input_tokens.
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

    # OpenAI includes cached input and reasoning in its totals.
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

    # Gemini includes cached input, but not the thinking tokens in the output.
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

    pricing = load_pricing_config(PRICING_PATH)
    cost, version = pricing.compute_actual_cost_usd(
        "anthropic:claude-sonnet-5-5",
        TokenUsage(1000, 400, 200, 350, 150),
        at=datetime(2026, 6, 1, tzinfo=UTC),
    )
    # (1000*2 + 400*0.2 + 200*2.5 + 500*10) / 1e6 = 7580 / 1e6 = 0.007580
    assert cost == Decimal("0.007580")
    assert version == "2026-01-01T00:00:00Z"


def test_startup_refuses_a_preset_without_a_stage_the_graph_calls() -> None:
    presets = load_presets_config(PRESETS_PATH)
    del presets.presets[presets.active_presets["fast"]].stages["pick_articles"]
    with pytest.raises(ConfigError, match="pick_articles"):
        validate_presets_startup(
            presets,
            load_pricing_config(PRICING_PATH),
            secrets=all_provider_secrets(),
            embedding_model="openai:text-embedding-3-small",
            run_cost_cap_usd=Decimal("0.50"),
        )
