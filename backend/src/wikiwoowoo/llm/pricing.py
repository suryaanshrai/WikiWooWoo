"""Versioned pricing config and reservation/settlement cost calculators (cost-guardrails.md)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import yaml

from wikiwoowoo.core.errors import ConfigError
from wikiwoowoo.llm.usage import TokenUsage

_ONE_MILLION = Decimal("1000000")
_USD_QUANT = Decimal("0.000001")
_CHARS_PER_TOKEN = 3.2
_CLAUDE_TOKEN_MULTIPLIER = 1.3


def quantize_usd(value: Decimal) -> Decimal:
    """Quantize a USD amount to match Postgres ``numeric(12,6)``."""
    return value.quantize(_USD_QUANT, rounding=ROUND_HALF_UP)


def _parse_utc_timestamp(raw: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _to_decimal(val: Any, field_name: str, model_id: str) -> Decimal:
    if isinstance(val, bool) or val is None:
        raise ConfigError(f"Pricing field {field_name!r} for {model_id!r} must be numeric")
    dec = Decimal(str(val))
    if dec < Decimal("0"):
        raise ConfigError(f"Pricing field {field_name!r} for {model_id!r} must be >= 0")
    return dec


@dataclass(frozen=True, slots=True)
class PricingRate:
    """Single effective-dated rate row (USD per 1M tokens)."""

    effective_from: datetime
    version: str
    input_per_1m: Decimal
    cache_read_per_1m: Decimal
    cache_write_per_1m: Decimal
    output_per_1m: Decimal


def estimate_input_tokens(char_count: int, provider: str) -> int:
    """Conservative input token estimate: ``ceil(char_count / 3.2) * multiplier``."""
    if char_count <= 0:
        return 0
    base = math.ceil(char_count / _CHARS_PER_TOKEN)
    prov = provider.strip().lower()
    if prov == "anthropic":
        return math.ceil(base * _CLAUDE_TOKEN_MULTIPLIER)
    return base


def _provider_from_model_id(model_id: str) -> str:
    if ":" in model_id:
        return model_id.split(":", 1)[0].strip().lower()
    return ""


class PricingConfig:
    """In-memory versioned model pricing lookup."""

    def __init__(self, rates: dict[str, list[PricingRate]]) -> None:
        self._rates: dict[str, tuple[PricingRate, ...]] = {
            model_id: tuple(sorted(entries, key=lambda r: r.effective_from))
            for model_id, entries in rates.items()
        }

    def has_model(self, model_id: str) -> bool:
        return model_id in self._rates

    def get_rate(self, model_id: str, *, at: datetime | None = None) -> PricingRate:
        """Return the rate row active at UTC timestamp ``at`` (defaults to now)."""
        entries = self._rates.get(model_id)
        if not entries:
            raise ConfigError(f"Model {model_id!r} is missing from pricing.yaml")
        ts = datetime.now(UTC) if at is None else at.astimezone(UTC)
        active: PricingRate | None = None
        for entry in entries:
            if entry.effective_from <= ts:
                active = entry
            else:
                break
        if active is None:
            raise ConfigError(
                f"No pricing.yaml entry for {model_id!r} is effective at {ts.isoformat()}"
            )
        return active

    def estimate_reservation_usd(
        self,
        model_id: str,
        *,
        est_input_tokens: int,
        max_output_tokens: int,
        prompt_cache: bool = False,
        at: datetime | None = None,
    ) -> Decimal:
        """Compute worst-case pre-call reservation USD."""
        rate = self.get_rate(model_id, at=at)
        worst_input = (
            max(rate.input_per_1m, rate.cache_write_per_1m)
            if prompt_cache
            else rate.input_per_1m
        )
        raw = (
            Decimal(max(0, est_input_tokens)) * worst_input
            + Decimal(max(0, max_output_tokens)) * rate.output_per_1m
        ) / _ONE_MILLION
        return quantize_usd(raw)

    def estimate_reservation_from_chars(
        self,
        model_id: str,
        *,
        char_count: int,
        max_output_tokens: int,
        prompt_cache: bool = False,
        at: datetime | None = None,
    ) -> Decimal:
        """Estimate worst-case reservation USD from raw prompt character length."""
        provider = _provider_from_model_id(model_id)
        est_tokens = estimate_input_tokens(char_count, provider)
        return self.estimate_reservation_usd(
            model_id,
            est_input_tokens=est_tokens,
            max_output_tokens=max_output_tokens,
            prompt_cache=prompt_cache,
            at=at,
        )

    def compute_actual_cost_usd(
        self,
        model_id: str,
        tokens: TokenUsage,
        *,
        at: datetime | None = None,
    ) -> tuple[Decimal, str]:
        """Compute exact settled USD from 5 mutually exclusive token counts."""
        rate = self.get_rate(model_id, at=at)
        raw = (
            Decimal(tokens.input_tokens) * rate.input_per_1m
            + Decimal(tokens.cache_read_tokens) * rate.cache_read_per_1m
            + Decimal(tokens.cache_write_tokens) * rate.cache_write_per_1m
            + Decimal(tokens.output_tokens + tokens.reasoning_tokens) * rate.output_per_1m
        ) / _ONE_MILLION
        return quantize_usd(raw), rate.version


def load_pricing_config(path: Path) -> PricingConfig:
    """Parse and validate ``config/pricing.yaml``."""
    if not path.exists():
        raise ConfigError(f"pricing.yaml not found at {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc

    if not isinstance(raw, dict) or not isinstance(raw.get("models"), dict):
        raise ConfigError(f"{path} must contain a top-level 'models' mapping")

    parsed: dict[str, list[PricingRate]] = {}
    for model_id, rows in raw["models"].items():
        if not isinstance(model_id, str) or not isinstance(rows, list) or not rows:
            raise ConfigError(f"Invalid pricing entries for model {model_id!r}")
        entries: list[PricingRate] = []
        for idx, row in enumerate(rows):
            if not isinstance(row, dict) or "effective_from" not in row:
                raise ConfigError(f"Pricing row #{idx} for {model_id!r} missing 'effective_from'")
            eff_str = str(row["effective_from"])
            eff_dt = _parse_utc_timestamp(eff_str)
            version = str(row.get("version") or eff_dt.strftime("%Y-%m-%dT%H:%M:%SZ"))
            entries.append(
                PricingRate(
                    effective_from=eff_dt,
                    version=version,
                    input_per_1m=_to_decimal(row.get("input"), "input", model_id),
                    cache_read_per_1m=_to_decimal(
                        row.get("cache_read", row.get("input")), "cache_read", model_id
                    ),
                    cache_write_per_1m=_to_decimal(
                        row.get("cache_write", row.get("input")), "cache_write", model_id
                    ),
                    output_per_1m=_to_decimal(row.get("output", 0), "output", model_id),
                )
            )
        parsed[model_id] = entries
    return PricingConfig(parsed)
