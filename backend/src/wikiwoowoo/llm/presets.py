"""The operator's model presets, and the checks on them at start."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from wikiwoowoo.core.config import SecretsBundle, reveal
from wikiwoowoo.core.errors import ConfigError
from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.llm.pricing import PricingConfig, quantize_usd

logger = get_logger(__name__)

SUPPORTED_PROVIDERS: frozenset[str] = frozenset({"anthropic", "openai", "google_genai"})
_PROVIDER_SECRET_FIELD: dict[str, str] = {
    "anthropic": "anthropic_api_key",
    "openai": "openai_api_key",
    "google_genai": "gemini_api_key",
}
_ANSWER_RESERVE_BUFFER_USD = Decimal("0.01")
# The stages each graph calls; the overview of the research map uses the fast preset.
REQUIRED_STAGES: dict[str, frozenset[str]] = {
    "fast": frozenset({"analyze", "pick_articles", "write", "judge", "overview"}),
    "detailed": frozenset({"analyze", "decompose", "decide", "write", "judge", "rewrite"}),
}


def parse_model_spec(model_spec: str) -> tuple[str, str]:
    """Split ``provider:model``; raise if the provider is not supported."""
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


def provider_api_key(secrets: SecretsBundle | None, provider: str) -> str:
    """Return the key of a provider, or an empty string when there is none."""
    return reveal(getattr(secrets, _PROVIDER_SECRET_FIELD[provider], None))


def normalize_embedding_pricing_key(embedding_model: str) -> str:
    """Return the ``provider:model`` name that pricing.yaml uses."""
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


# How much a model thinks before it answers. "none" is the fastest.
Effort = Literal["none", "low", "medium", "high"]


class StageConfig(BaseModel):
    """Limits of one stage and the models to try, in order."""

    model_config = ConfigDict(extra="forbid")

    max_input_tokens: int = Field(ge=1)
    max_output_tokens: int = Field(ge=1)
    timeout_seconds: float = Field(gt=0, le=300)
    prompt_cache: bool = False
    effort: Effort | None = None  # None leaves it to the model
    chain: list[str] = Field(min_length=1)

    @field_validator("chain")
    @classmethod
    def _validate_chain(cls, chain: list[str]) -> list[str]:
        for spec in chain:
            parse_model_spec(spec)
        return chain


class PresetConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["fast", "detailed"]
    stages: dict[str, StageConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def _has_every_stage(self) -> Self:
        missing = REQUIRED_STAGES[self.mode] - self.stages.keys()
        if missing:
            raise ValueError(f"missing stage(s): {', '.join(sorted(missing))}")
        return self

    def freeze_models(self) -> dict[str, list[str]]:
        """Return the models of each stage, to be saved with a run."""
        return {stage_name: list(cfg.chain) for stage_name, cfg in self.stages.items()}


class ModelPresetsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_presets: dict[str, str] = Field(min_length=1)
    presets: dict[str, PresetConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def _has_a_preset_for_every_mode(self) -> Self:
        for mode in REQUIRED_STAGES:
            preset = self.presets.get(self.active_presets.get(mode, ""))
            if preset is None or preset.mode != mode:
                raise ValueError(f"active_presets must name a {mode} preset from 'presets'")
        return self

    def get_active_preset(self, mode: str) -> tuple[str, PresetConfig]:
        preset_id = self.active_presets[mode]
        return preset_id, self.presets[preset_id]


def load_presets_config(path: Path) -> ModelPresetsConfig:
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
    except ValidationError as exc:
        problem = exc.errors()[0]
        message = problem["msg"].removeprefix("Value error, ")
        place = " > ".join(str(part) for part in problem["loc"])
        raise ConfigError(f"{path}: {place or 'whole file'}: {message}") from exc


def drop_models_without_key(
    presets: ModelPresetsConfig, secrets: SecretsBundle | None
) -> ModelPresetsConfig:
    """Keep only the models we can call; a chain may end up empty."""
    usable = presets.model_copy(deep=True)
    for preset in usable.presets.values():
        for stage in preset.stages.values():
            stage.chain = [
                spec
                for spec in stage.chain
                if provider_api_key(secrets, parse_model_spec(spec)[0]).strip()
            ]
    return usable


def stage_worst_case_usd(
    stage: StageConfig,
    pricing: PricingConfig,
    *,
    at: datetime | None = None,
) -> Decimal:
    """The most one call of a stage can cost, with its dearest model."""
    worst = Decimal("0")
    for spec in stage.chain:
        provider, _ = parse_model_spec(spec)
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
    """Money research must leave over: the dearest write and judge calls, plus $0.01."""
    write_stage = preset.stages.get("write")
    if write_stage is None:
        return Decimal("0")
    write_max = stage_worst_case_usd(write_stage, pricing, at=at)
    judge_stage = preset.stages.get("judge")
    judge_max = stage_worst_case_usd(judge_stage, pricing, at=at) if judge_stage else Decimal("0")
    return quantize_usd(write_max + judge_max + _ANSWER_RESERVE_BUFFER_USD)


def validate_presets_startup(
    presets: ModelPresetsConfig,
    pricing: PricingConfig,
    *,
    secrets: SecretsBundle | None,
    embedding_model: str,
    run_cost_cap_usd: Decimal,
) -> None:
    """Raise if a stage has no model with a key, a price is missing or the reserve is too large."""
    usable = drop_models_without_key(presets, secrets)
    left_out: set[str] = set()

    for preset_id, preset in usable.presets.items():
        for stage_name, stage in preset.stages.items():
            all_models = presets.presets[preset_id].stages[stage_name].chain
            if not stage.chain:
                providers = dict.fromkeys(parse_model_spec(spec)[0] for spec in all_models)
                raise ConfigError(
                    f"Preset {preset_id!r}, stage {stage_name!r}: no model has an API key; "
                    f"set one of: {', '.join(_PROVIDER_SECRET_FIELD[p] for p in providers)}"
                )
            for spec in stage.chain:
                pricing.get_rate(spec)
            left_out.update(set(all_models) - set(stage.chain))

        reserve = compute_answer_reserve_usd(preset, pricing)
        if reserve >= run_cost_cap_usd * Decimal("0.50"):
            raise ConfigError(
                f"ANSWER_RESERVE_USD (${reserve}) for preset {preset_id!r} must be "
                f"< 50% of RUN_COST_CAP_USD (${run_cost_cap_usd})"
            )

    emb_key = normalize_embedding_pricing_key(embedding_model)
    pricing.get_rate(emb_key)
    emb_provider, _ = parse_model_spec(emb_key)
    if not provider_api_key(secrets, emb_provider).strip():
        raise ConfigError(
            f"EMBEDDING_MODEL {embedding_model!r} needs the secret "
            f"{_PROVIDER_SECRET_FIELD[emb_provider]}"
        )

    if left_out:
        logger.warning("models_without_api_key_left_out", models=sorted(left_out))
