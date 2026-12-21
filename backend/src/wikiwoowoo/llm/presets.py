"""Operator model preset loader and startup validator (D-61, D-68, llm-providers.md §2)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from wikiwoowoo.core.errors import ConfigError
from wikiwoowoo.llm.pricing import PricingConfig, quantize_usd

SUPPORTED_PROVIDERS: frozenset[str] = frozenset({"anthropic", "openai", "google_genai"})
_PROVIDER_SECRET_FIELD: dict[str, str] = {
    "anthropic": "anthropic_api_key",
    "openai": "openai_api_key",
    "google_genai": "gemini_api_key",
}
_ANSWER_RESERVE_BUFFER_USD = Decimal("0.01")
# Every stage name the agent graphs pass to the gateway.
REQUIRED_STAGES: dict[str, frozenset[str]] = {
    "fast": frozenset({"analyze", "pick_articles", "write", "judge"}),
    "detailed": frozenset({"analyze", "decompose", "decide", "write", "judge", "rewrite"}),
}


def _split_provider_model(model_spec: str) -> tuple[str, str]:
    raw = model_spec.strip()
    if ":" not in raw:
        raise ValueError(f"Model spec must use 'provider:model' format, got {model_spec!r}")
    provider, model_name = raw.split(":", 1)
    prov = provider.strip().lower()
    name = model_name.strip()
    if prov not in SUPPORTED_PROVIDERS:
        raise ValueError(
            f"Unsupported provider {provider!r} in {model_spec!r}; "
            f"expected one of {sorted(SUPPORTED_PROVIDERS)}"
        )
    if not name:
        raise ValueError(f"Empty model name in {model_spec!r}")
    return prov, name


def normalize_embedding_pricing_key(embedding_model: str) -> str:
    """Normalize an embedding model ID to the canonical ``provider:model`` key."""
    raw = embedding_model.strip()
    if ":" not in raw:
        if raw.startswith("gemini"):
            return f"google_genai:{raw}"
        return f"openai:{raw}"
    prov, name = raw.split(":", 1)
    prov_l = prov.strip().lower()
    if prov_l in ("google", "gemini"):
        prov_l = "google_genai"
    return f"{prov_l}:{name.strip()}"


class StageConfig(BaseModel):
    """Per-stage token caps, timeout, prompt caching toggle, and fallback chain."""

    model_config = ConfigDict(extra="forbid")

    max_input_tokens: int = Field(ge=1)
    max_output_tokens: int = Field(ge=1)
    timeout_seconds: float = Field(gt=0, le=300)
    prompt_cache: bool = False
    chain: list[str] = Field(min_length=1)

    @field_validator("chain")
    @classmethod
    def _validate_chain(cls, chain: list[str]) -> list[str]:
        for spec in chain:
            _split_provider_model(spec)
        return chain


class PresetConfig(BaseModel):
    """Named operator preset bundling stages for one execution mode."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["fast", "detailed", "research_map"]
    stages: dict[str, StageConfig] = Field(min_length=1)

    def freeze_models(self) -> dict[str, list[str]]:
        """Return a JSON-serializable ``stage -> chain`` snapshot for ``runs.models``."""
        return {stage_name: list(cfg.chain) for stage_name, cfg in self.stages.items()}


class ModelPresetsConfig(BaseModel):
    """Top-level ``config/model-presets.yaml`` schema."""

    model_config = ConfigDict(extra="forbid")

    active_presets: dict[str, str] = Field(min_length=1)
    presets: dict[str, PresetConfig] = Field(min_length=1)

    def get_active_preset(self, mode: str) -> tuple[str, PresetConfig]:
        """Look up ``(preset_id, PresetConfig)`` for ``fast`` / ``detailed`` / ``research_map``."""
        preset_id = self.active_presets.get(mode)
        if not preset_id:
            raise ConfigError(f"No active preset configured for mode {mode!r}")
        preset = self.presets.get(preset_id)
        if preset is None:
            raise ConfigError(
                f"Active preset {preset_id!r} for mode {mode!r} not found in presets"
            )
        return preset_id, preset

    def get_preset(self, preset_id: str) -> PresetConfig:
        """Look up a preset by explicit ID (e.g. eval override)."""
        preset = self.presets.get(preset_id)
        if preset is None:
            raise ConfigError(f"Preset {preset_id!r} not found in model-presets.yaml")
        return preset


def load_presets_config(path: Path) -> ModelPresetsConfig:
    """Parse and validate ``config/model-presets.yaml``."""
    if not path.exists():
        raise ConfigError(f"model-presets.yaml not found at {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must parse to a YAML mapping")
    try:
        return ModelPresetsConfig.model_validate(raw)
    except Exception as exc:
        raise ConfigError(f"Invalid model-presets.yaml schema: {exc}") from exc


def _stage_worst_case_usd(
    stage: StageConfig,
    pricing: PricingConfig,
    *,
    at: datetime | None = None,
) -> Decimal:
    worst = Decimal("0")
    for spec in stage.chain:
        provider, _ = _split_provider_model(spec)
        est_in = int(stage.max_input_tokens * (1.3 if provider == "anthropic" else 1.0))
        cost = pricing.estimate_reservation_usd(
            spec,
            est_input_tokens=est_in,
            max_output_tokens=stage.max_output_tokens,
            prompt_cache=stage.prompt_cache,
            at=at,
        )
        if cost > worst:
            worst = cost
    return worst


def compute_answer_reserve_usd(
    preset: PresetConfig,
    pricing: PricingConfig,
    *,
    at: datetime | None = None,
) -> Decimal:
    """Compute ``max(write chain) + max(judge chain) + $0.01``."""
    write_stage = preset.stages.get("write")
    if write_stage is None:
        return Decimal("0")
    write_max = _stage_worst_case_usd(write_stage, pricing, at=at)
    judge_stage = preset.stages.get("judge")
    judge_max = _stage_worst_case_usd(judge_stage, pricing, at=at) if judge_stage else Decimal("0")
    return quantize_usd(write_max + judge_max + _ANSWER_RESERVE_BUFFER_USD)


def validate_presets_startup(
    presets: ModelPresetsConfig,
    pricing: PricingConfig,
    *,
    secrets: object | None,
    embedding_model: str,
    run_cost_cap_usd: Decimal,
    require_keys: bool = True,
    at: datetime | None = None,
) -> dict[str, Decimal]:
    """Fail-fast startup checks across active presets, pricing, keys, and answer reserve.

    Returns ``{mode: computed_answer_reserve_usd}``.
    """
    reserves: dict[str, Decimal] = {}
    referenced_providers: set[str] = set()
    referenced_models: set[str] = set()

    for mode, preset_id in presets.active_presets.items():
        preset = presets.presets.get(preset_id)
        if preset is None:
            raise ConfigError(
                f"Active preset {preset_id!r} for mode {mode!r} is missing from 'presets'"
            )
        missing_stages = REQUIRED_STAGES.get(mode, frozenset()) - preset.stages.keys()
        if missing_stages:
            raise ConfigError(
                f"Preset {preset_id!r} for mode {mode!r} is missing stage(s): "
                f"{', '.join(sorted(missing_stages))}"
            )
        for stage in preset.stages.values():
            for spec in stage.chain:
                provider, _ = _split_provider_model(spec)
                referenced_providers.add(provider)
                referenced_models.add(spec)

        reserve = compute_answer_reserve_usd(preset, pricing, at=at)
        reserves[mode] = reserve
        if reserve >= run_cost_cap_usd * Decimal("0.50"):
            raise ConfigError(
                f"ANSWER_RESERVE_USD (${reserve}) for preset {preset_id!r} must be "
                f"< 50% of RUN_COST_CAP_USD (${run_cost_cap_usd})"
            )

    emb_key = normalize_embedding_pricing_key(embedding_model)
    emb_provider, _ = _split_provider_model(emb_key)
    referenced_providers.add(emb_provider)
    referenced_models.add(emb_key)

    # 1. Verify pricing exists and is effective for every referenced model.
    for model_id in sorted(referenced_models):
        pricing.get_rate(model_id, at=at)

    # 2. Verify provider API keys exist in WK_SECRETS_DIR when required.
    if require_keys:
        missing_keys: list[str] = []
        for provider in sorted(referenced_providers):
            secret_field = _PROVIDER_SECRET_FIELD[provider]
            secret_val = getattr(secrets, secret_field, None) if secrets is not None else None
            if secret_val is None or not str(secret_val.get_secret_value()).strip():
                missing_keys.append(secret_field)
        if missing_keys:
            raise ConfigError(
                f"Missing required LLM provider API key secret(s): {', '.join(missing_keys)}"
            )

    return reserves
