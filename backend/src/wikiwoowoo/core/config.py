"""Application settings and secret loader (SEC-4)."""

from __future__ import annotations

import os
import re
import stat
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from wikiwoowoo.core.errors import ConfigError

_DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhd])\s*$", re.IGNORECASE)

SECRET_NAMES: tuple[str, ...] = (
    "db_app_url",
    "db_migrate_url",
    "jwt_signing_key",
    "token_pepper",
    "selftest_key",
    "anthropic_api_key",
    "openai_api_key",
    "gemini_api_key",
    "smtp_password",
    "tavily_api_key",
    "langfuse_public_key",
    "langfuse_secret_key",
    "turnstile_secret_key",
)


def parse_duration(value: str | int | float | timedelta) -> timedelta:
    """Parse duration strings like '3h', '30m', '7d', '60s' or integer seconds."""
    if isinstance(value, timedelta):
        return value
    if isinstance(value, (int, float)):
        return timedelta(seconds=float(value))
    text = str(value).strip()
    if text.isdigit():
        return timedelta(seconds=int(text))
    match = _DURATION_RE.match(text)
    if not match:
        raise ValueError(f"Invalid duration string: {value!r}")
    amount = int(match.group(1))
    unit = match.group(2).lower()
    if unit == "s":
        return timedelta(seconds=amount)
    if unit == "m":
        return timedelta(minutes=amount)
    if unit == "h":
        return timedelta(hours=amount)
    if unit == "d":
        return timedelta(days=amount)
    raise ValueError(f"Unsupported duration unit: {unit!r}")


class SecretsBundle(BaseModel):
    """Container for secrets loaded from WK_SECRETS_DIR; never exposes values in repr/str."""

    db_app_url: SecretStr | None = None
    db_migrate_url: SecretStr | None = None
    jwt_signing_key: SecretStr | None = None
    token_pepper: SecretStr | None = None
    selftest_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    smtp_password: SecretStr | None = None
    tavily_api_key: SecretStr | None = None
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    turnstile_secret_key: SecretStr | None = None

    def __repr__(self) -> str:
        loaded = [name for name in SECRET_NAMES if getattr(self, name) is not None]
        return f"SecretsBundle(loaded={loaded})"

    def __str__(self) -> str:
        return repr(self)


def load_secrets_from_dir(
    secrets_dir: Path,
    *,
    enforce_permissions: bool = True,
) -> SecretsBundle:
    """Read individual secret files from ``secrets_dir`` (SEC-4).

    On POSIX systems, refuses world-readable (or group-writable/readable) files when
    ``enforce_permissions`` is True.
    """
    if not secrets_dir.exists():
        return SecretsBundle()
    if not secrets_dir.is_dir():
        raise ConfigError(f"WK_SECRETS_DIR is not a directory: {secrets_dir}")

    values: dict[str, SecretStr] = {}
    for name in SECRET_NAMES:
        secret_path = secrets_dir / name
        if not secret_path.exists():
            continue
        if enforce_permissions and os.name == "posix":
            mode = stat.S_IMODE(secret_path.stat().st_mode)
            if mode & 0o077:
                raise ConfigError(
                    f"Secret file {secret_path.name} has overly permissive mode {oct(mode)}; "
                    "expected 0400 or 0600"
                )
        content = secret_path.read_text(encoding="utf-8").strip()
        if content:
            values[name] = SecretStr(content)
    return SecretsBundle(**values)


class Settings(BaseSettings):
    """Application configuration combining non-secret env vars and WK_SECRETS_DIR."""

    model_config = SettingsConfigDict(
        env_file=None,
        extra="ignore",
        case_sensitive=True,
    )

    # Required non-secret settings
    PUBLIC_BASE_URL: str
    GLOBAL_DAILY_SPEND_CAP_USD: Decimal = Field(gt=Decimal("0"))
    WIKIMEDIA_USER_AGENT_CONTACT: str
    SMTP_HOST: str
    SMTP_PORT: int = Field(ge=1, le=65535)
    SMTP_FROM: str
    MODEL_PRESETS_PATH: Path = Path("/app/config/model-presets.yaml")
    PRICING_CONFIG_PATH: Path = Path("/app/config/pricing.yaml")

    # Secrets directory
    WK_SECRETS_DIR: Path = Path("/run/secrets")
    secrets: SecretsBundle = Field(default_factory=SecretsBundle)

    # Optional settings with spec defaults (00-core.md §16, D-79)
    LANGGRAPH_STRICT_MSGPACK: bool = True
    # Problem statement NFR-1: "At most two research runs may be active at once" (D-84).
    GLOBAL_MAX_ACTIVE_RUNS: int = Field(default=2, ge=1, le=2)
    PER_USER_MAX_ACTIVE_RUNS: int = Field(default=2, ge=1)
    WORKER_MAX_RUNS: int = Field(default=25, ge=1)
    RUN_LEASE_SECONDS: int = Field(default=60, ge=10)
    RUN_HEARTBEAT_SECONDS: int = Field(default=15, ge=1)
    RUN_MAX_ACTIVE_SECONDS_FAST: int = Field(default=300, ge=10)
    RUN_MAX_ACTIVE_SECONDS_DETAILED: int = Field(default=900, ge=10)
    CLARIFICATION_TTL: timedelta = timedelta(hours=3)
    CLARIFICATION_REMINDER_BEFORE: timedelta = timedelta(minutes=30)
    INDEX_TTL: timedelta = timedelta(days=7)
    CHECKPOINT_RETENTION_DAYS: int = Field(default=30, ge=1)
    BROWSER_ACK_SECONDS: int = Field(default=30, ge=1)
    RUN_COST_CAP_USD: Decimal = Field(default=Decimal("0.50"), gt=Decimal("0"))
    USER_DAILY_RUN_QUOTA: int = Field(default=20, ge=1)

    SUBMIT_PER_MIN: int = Field(default=10, ge=1)
    REGISTER_PER_IP_HOUR: int = Field(default=5, ge=1)
    REGISTER_GLOBAL_HOUR: int = Field(default=100, ge=1)
    REGISTRATION_MODE: Literal["open", "domain_allowlist", "invite_only", "closed"] = "open"
    CAPTCHA_ENABLED: bool = True
    EMAIL_VERIFICATION_ENABLED: bool = True
    TURNSTILE_SITE_KEY: str = ""
    FORWARDED_ALLOW_IPS: str = "127.0.0.1"

    EMBEDDING_MODEL: str = "openai:text-embedding-3-small"
    EMBEDDING_DIMENSIONS: int = Field(default=1536, ge=1)
    RETRIEVAL_STRATEGY_FAST: str = "R3"
    RETRIEVAL_STRATEGY_DETAILED: str = "R3"
    FAST_CLARIFY_POSITION: Literal["before_search", "after_search", "off"] = "before_search"
    FAST_VALIDATOR_ENABLED: bool = True
    FAST_LIGHT_JUDGE_ENABLED: bool = False

    WIKIMEDIA_MAX_CONCURRENCY: int = Field(default=3, ge=1)
    WIKIMEDIA_RATE_PER_MIN: int = Field(default=150, ge=1)
    SEARCH_CANDIDATES: int = Field(default=10, ge=1)
    OVERVIEW_CHARS: int = Field(default=600, ge=100)
    MAX_ARTICLE_WIKITEXT_BYTES: int = Field(default=1_000_000, ge=1024)
    MAX_ARTICLE_HTML_BYTES: int = Field(default=10_000_000, ge=1024)
    MAX_LOOKUPS_PER_RUN: int = Field(default=3, ge=1)

    TAVILY_FALLBACK_ENABLED: bool = True
    TAVILY_FALLBACK_WAIT_SECONDS: int = Field(default=5, ge=1)
    TAVILY_DAILY_CREDIT_CAP: int = Field(default=500, ge=0)

    LLM_MAX_CONCURRENCY_ANTHROPIC: int = Field(default=15, ge=1)
    LLM_MAX_CONCURRENCY_OPENAI: int = Field(default=20, ge=1)
    LLM_MAX_CONCURRENCY_GOOGLE: int = Field(default=15, ge=1)

    DB_API_POOL_MAX: int = Field(default=10, ge=1)
    DB_WORKER_APP_POOL_MAX: int = Field(default=15, ge=1)
    DB_WORKER_CP_POOL_MAX: int = Field(default=15, ge=1)

    METRICS_PORT: int = Field(default=9090, ge=1, le=65535)
    SMTP_USERNAME: str = ""
    SMTP_TLS_MODE: Literal["starttls", "smtps", "none"] = "starttls"
    EMAIL_INCLUDE_ANSWER_SUMMARY: bool = True

    LANGFUSE_ENABLED: bool = True
    LANGFUSE_HOST: str = "https://cloud.langfuse.com"

    OPS_ALERT_EMAIL: str = ""
    OPS_WEBHOOK_URL: str = ""
    HEARTBEAT_URL: str = ""
    BACKUP_HEARTBEAT_URL: str = ""

    RESEARCH_MAP_ENABLED: bool = False
    RESEARCH_MAP_INSIGHTS_ENABLED: bool = False

    @field_validator(
        "CLARIFICATION_TTL", "CLARIFICATION_REMINDER_BEFORE", "INDEX_TTL", mode="before"
    )
    @classmethod
    def _parse_duration_field(cls, v: Any) -> timedelta:
        return parse_duration(v)

    @field_validator("PUBLIC_BASE_URL")
    @classmethod
    def _validate_base_url(cls, v: str) -> str:
        stripped = v.strip().rstrip("/")
        if not (stripped.startswith("http://") or stripped.startswith("https://")):
            raise ValueError("PUBLIC_BASE_URL must start with http:// or https://")
        return stripped

    @field_validator("WIKIMEDIA_USER_AGENT_CONTACT")
    @classmethod
    def _validate_ua_contact(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("WIKIMEDIA_USER_AGENT_CONTACT must be non-empty")
        return stripped

    @model_validator(mode="after")
    def _load_secrets_if_empty(self) -> Settings:
        # Load from WK_SECRETS_DIR only if caller didn't pass an explicit SecretsBundle.
        if all(getattr(self.secrets, name) is None for name in SECRET_NAMES):
            self.secrets = load_secrets_from_dir(self.WK_SECRETS_DIR)
        return self

    def validate_for_role(
        self,
        role: Literal["api", "worker", "migrate", "cli"],
        *,
        check_llm_yaml: bool = False,
    ) -> list[str]:
        """Validate required secrets and external YAML config for a given process role.

        Returns a list of non-fatal warnings; raises ConfigError on missing requirements.
        """
        missing: list[str] = []
        warnings: list[str] = []

        if role in ("migrate", "cli"):
            if self.secrets.db_migrate_url is None:
                missing.append("db_migrate_url")

        if role in ("api", "worker"):
            for req in ("db_app_url", "jwt_signing_key", "token_pepper", "selftest_key"):
                if getattr(self.secrets, req) is None:
                    missing.append(req)
            if self.SMTP_USERNAME and self.secrets.smtp_password is None:
                missing.append("smtp_password")
            if self.TAVILY_FALLBACK_ENABLED and self.secrets.tavily_api_key is None:
                missing.append("tavily_api_key")
            if self.LANGFUSE_ENABLED:
                if self.secrets.langfuse_public_key is None:
                    missing.append("langfuse_public_key")
                if self.secrets.langfuse_secret_key is None:
                    missing.append("langfuse_secret_key")
            if self.CAPTCHA_ENABLED and self.secrets.turnstile_secret_key is None:
                missing.append("turnstile_secret_key")

        if check_llm_yaml:
            presets_missing = not self.MODEL_PRESETS_PATH.exists()
            pricing_missing = not self.PRICING_CONFIG_PATH.exists()
            if presets_missing:
                warnings.append(f"MODEL_PRESETS_PATH does not exist yet: {self.MODEL_PRESETS_PATH}")
            if pricing_missing:
                warnings.append(
                    f"PRICING_CONFIG_PATH does not exist yet: {self.PRICING_CONFIG_PATH}"
                )
            if not presets_missing and not pricing_missing:
                from wikiwoowoo.llm.presets import (
                    load_presets_config,
                    validate_presets_startup,
                )
                from wikiwoowoo.llm.pricing import load_pricing_config

                presets_cfg = load_presets_config(self.MODEL_PRESETS_PATH)
                pricing_cfg = load_pricing_config(self.PRICING_CONFIG_PATH)
                validate_presets_startup(
                    presets_cfg,
                    pricing_cfg,
                    secrets=self.secrets,
                    embedding_model=self.EMBEDDING_MODEL,
                    run_cost_cap_usd=self.RUN_COST_CAP_USD,
                    require_keys=(role in ("api", "worker")),
                )
            else:
                for path_label, path_val in (
                    ("MODEL_PRESETS_PATH", self.MODEL_PRESETS_PATH),
                    ("PRICING_CONFIG_PATH", self.PRICING_CONFIG_PATH),
                ):
                    if path_val.exists():
                        try:
                            parsed = yaml.safe_load(path_val.read_text(encoding="utf-8"))
                            if not isinstance(parsed, dict):
                                raise ConfigError(f"{path_label} must parse to a YAML mapping")
                        except yaml.YAMLError as exc:
                            raise ConfigError(f"Invalid YAML in {path_label}: {exc}") from exc

        if missing:
            raise ConfigError(
                f"Missing required secret(s) in {self.WK_SECRETS_DIR}: {', '.join(missing)}"
            )
        return warnings

    def __repr__(self) -> str:
        return (
            f"Settings(PUBLIC_BASE_URL={self.PUBLIC_BASE_URL!r}, "
            f"GLOBAL_MAX_ACTIVE_RUNS={self.GLOBAL_MAX_ACTIVE_RUNS}, "
            f"REGISTRATION_MODE={self.REGISTRATION_MODE!r}, "
            f"secrets={self.secrets!r})"
        )

    def __str__(self) -> str:
        return repr(self)


def load_settings(
    *,
    env_file: Path | str | None = None,
    secrets_dir: Path | None = None,
    enforce_secret_permissions: bool = True,
) -> Settings:
    """Load Settings from environment / optional env_file and WK_SECRETS_DIR."""
    kwargs: dict[str, Any] = {}
    if env_file is not None:
        kwargs["_env_file"] = str(env_file)
    if secrets_dir is not None:
        kwargs["WK_SECRETS_DIR"] = secrets_dir
        kwargs["secrets"] = load_secrets_from_dir(
            secrets_dir, enforce_permissions=enforce_secret_permissions
        )
    try:
        return Settings(**kwargs)
    except ConfigError:
        raise
    except Exception as exc:
        raise ConfigError(f"Invalid application configuration: {exc}") from exc
