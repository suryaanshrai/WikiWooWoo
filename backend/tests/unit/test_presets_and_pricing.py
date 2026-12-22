"""Model presets, prices and token counts."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import SecretStr
from structlog.testing import capture_logs

from tests.unit.llm_helpers import PRESETS_PATH, PRICING_PATH, all_provider_secrets
from wikiwoowoo.core.config import SecretsBundle
from wikiwoowoo.core.errors import ConfigError
from wikiwoowoo.llm.presets import (
    drop_models_without_key,
    load_presets_config,
    validate_presets_startup,
)
from wikiwoowoo.llm.pricing import load_pricing_config
from wikiwoowoo.llm.usage import TokenUsage, normalize_usage_metadata

pytestmark = pytest.mark.unit


def _validate(**changes: Any) -> None:
    settings: dict[str, Any] = {
        "secrets": all_provider_secrets(),
        "embedding_model": "openai:text-embedding-3-small",
        "run_cost_cap_usd": Decimal("0.50"),
    }
    validate_presets_startup(
        load_presets_config(PRESETS_PATH),
        load_pricing_config(PRICING_PATH),
        **(settings | changes),
    )


def test_startup_refuses_missing_prices_and_a_too_large_reserve() -> None:
    _validate()
    with pytest.raises(ConfigError, match="missing from pricing.yaml"):
        _validate(embedding_model="openai:nonexistent-embedding")
    # The reserve for the answer must be below half of the run's cap.
    with pytest.raises(ConfigError, match="ANSWER_RESERVE_USD"):
        _validate(run_cost_cap_usd=Decimal("0.10"))


def test_one_provider_key_is_enough() -> None:
    only_openai = SecretsBundle(openai_api_key=SecretStr("sk-test"))
    with capture_logs() as logs:
        _validate(secrets=only_openai)
    assert [entry["event"] for entry in logs] == ["models_without_api_key_left_out"]
    assert "anthropic:claude-haiku-5-5" in logs[0]["models"]

    usable = drop_models_without_key(load_presets_config(PRESETS_PATH), only_openai)
    for preset in usable.presets.values():
        for stage in preset.stages.values():
            assert [spec.split(":")[0] for spec in stage.chain] == ["openai"]

    only_gemini = SecretsBundle(gemini_api_key=SecretStr("AIzaTest"))
    _validate(secrets=only_gemini, embedding_model="google_genai:gemini-embedding-001")


def test_startup_names_the_missing_key() -> None:
    with pytest.raises(ConfigError, match="'fast-p6-v1', stage 'analyze'.*anthropic_api_key"):
        _validate(secrets=SecretsBundle())
    with pytest.raises(ConfigError, match="EMBEDDING_MODEL.*needs the secret openai_api_key"):
        _validate(secrets=SecretsBundle(anthropic_api_key=SecretStr("sk-ant-test")))


def test_a_preset_file_must_serve_both_modes(tmp_path: Path) -> None:
    raw = yaml.safe_load(PRESETS_PATH.read_text(encoding="utf-8"))
    del raw["active_presets"]["detailed"]
    path = tmp_path / "presets.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ConfigError, match="presets.yaml: .*detailed"):
        load_presets_config(path)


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
