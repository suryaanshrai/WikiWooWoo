"""Settings and secrets, and the paths the README names."""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

from wikiwoowoo.core.config import load_secrets_from_dir, load_settings, parse_duration
from wikiwoowoo.core.errors import ConfigError


def _base_env(monkeypatch: pytest.MonkeyPatch, secrets_dir: Path) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://research.example.com/")
    monkeypatch.setenv("GLOBAL_DAILY_SPEND_CAP_USD", "12.50")
    monkeypatch.setenv(
        "WIKIMEDIA_USER_AGENT_CONTACT", "https://research.example.com ops@example.com"
    )
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", "1025")
    monkeypatch.setenv("SMTP_FROM", "noreply@example.com")
    monkeypatch.setenv("WK_SECRETS_DIR", str(secrets_dir))


@pytest.mark.unit
def test_parse_duration_variants() -> None:
    assert parse_duration("3h") == timedelta(hours=3)
    assert parse_duration("30m") == timedelta(minutes=30)
    assert parse_duration("7d") == timedelta(days=7)
    assert parse_duration("45s") == timedelta(seconds=45)
    assert parse_duration("90") == timedelta(seconds=90)
    with pytest.raises(ValueError):
        parse_duration("5w")


@pytest.mark.unit
def test_missing_global_daily_spend_cap_refuses_boot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.delenv("GLOBAL_DAILY_SPEND_CAP_USD", raising=False)
    with pytest.raises(ConfigError):
        load_settings(secrets_dir=tmp_path)


@pytest.mark.unit
def test_more_than_two_active_runs_refuses_boot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("GLOBAL_MAX_ACTIVE_RUNS", "3")
    with pytest.raises(ConfigError):
        load_settings(secrets_dir=tmp_path)


@pytest.mark.unit
def test_settings_defaults_and_secret_redaction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _base_env(monkeypatch, tmp_path)
    secret_val = "super-secret-db-password-xyz"
    (tmp_path / "db_app_url").write_text(f"postgresql://wk:{secret_val}@db/wk\n", encoding="utf-8")
    (tmp_path / "jwt_signing_key").write_text("jwt-secret-key-material", encoding="utf-8")
    (tmp_path / "token_pepper").write_text("pepper-secret-material", encoding="utf-8")
    (tmp_path / "selftest_key").write_text("selftest-secret-material", encoding="utf-8")

    settings = load_settings(secrets_dir=tmp_path, enforce_secret_permissions=False)

    assert settings.PUBLIC_BASE_URL == "https://research.example.com"
    assert settings.GLOBAL_DAILY_SPEND_CAP_USD == Decimal("12.50")
    assert settings.WIKIMEDIA_RATE_PER_MIN == 150
    assert settings.GLOBAL_MAX_ACTIVE_RUNS == 2
    assert settings.RUN_COST_CAP_USD == Decimal("0.50")
    assert settings.CLARIFICATION_TTL == timedelta(hours=3)
    assert settings.INDEX_TTL == timedelta(days=7)
    assert settings.EMAIL_VERIFICATION_ENABLED is True

    for text in (repr(settings), str(settings), repr(settings.secrets), str(settings.secrets)):
        assert secret_val not in text
        assert "jwt-secret-key-material" not in text
        assert "pepper-secret-material" not in text
        assert "selftest-secret-material" not in text

    assert settings.secrets.db_app_url is not None
    assert secret_val in settings.secrets.db_app_url.get_secret_value()


@pytest.mark.unit
def test_validate_for_role_requires_conditional_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _base_env(monkeypatch, tmp_path)
    for name in ("db_app_url", "jwt_signing_key", "token_pepper", "selftest_key"):
        (tmp_path / name).write_text("placeholder", encoding="utf-8")
    monkeypatch.setenv("SMTP_USERNAME", "mailer")
    settings = load_settings(secrets_dir=tmp_path, enforce_secret_permissions=False)
    with pytest.raises(ConfigError, match="smtp_password"):
        settings.validate_for_role("api")

    (tmp_path / "smtp_password").write_text("placeholder", encoding="utf-8")
    monkeypatch.setenv("MODEL_PRESETS_PATH", str(tmp_path / "gone.yaml"))
    settings = load_settings(secrets_dir=tmp_path, enforce_secret_permissions=False)
    with pytest.raises(ConfigError, match="gone.yaml"):
        settings.validate_for_role("api")


@pytest.mark.unit
def test_settings_and_secrets_of_removed_services_are_ignored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _base_env(monkeypatch, tmp_path)
    for name in ("CAPTCHA_ENABLED", "TAVILY_FALLBACK_ENABLED", "LANGFUSE_ENABLED"):
        monkeypatch.setenv(name, "true")
    for name in ("db_app_url", "jwt_signing_key", "token_pepper", "selftest_key", "openai_api_key"):
        (tmp_path / name).write_text("placeholder", encoding="utf-8")
    (tmp_path / "tavily_api_key").write_text("placeholder", encoding="utf-8")
    config = Path(__file__).resolve().parents[3] / "config"
    monkeypatch.setenv("MODEL_PRESETS_PATH", str(config / "model-presets.yaml"))
    monkeypatch.setenv("PRICING_CONFIG_PATH", str(config / "pricing.yaml"))

    settings = load_settings(secrets_dir=tmp_path, enforce_secret_permissions=False)
    settings.validate_for_role("api")
    settings.validate_for_role("worker")


@pytest.mark.unit
def test_embedding_size_must_fit_the_database_column(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "3072")
    with pytest.raises(ConfigError, match="EMBEDDING_DIMENSIONS"):
        load_settings(secrets_dir=tmp_path)


@pytest.mark.unit
def test_load_secrets_rejects_world_readable_on_posix(tmp_path: Path) -> None:
    secret_file = tmp_path / "db_app_url"
    secret_file.write_text("postgresql://wk:pw@localhost/wk", encoding="utf-8")

    orig_stat = Path.stat
    fake_file_stat = type("StatResult", (), {"st_mode": 0o100644})()

    def selective_stat(self: Path, *, follow_symlinks: bool = True) -> object:
        if self == secret_file:
            return fake_file_stat
        return orig_stat(self, follow_symlinks=follow_symlinks)

    with (
        patch("wikiwoowoo.core.config.os.name", "posix"),
        patch.object(Path, "stat", autospec=True, side_effect=selective_stat),
    ):
        with pytest.raises(ConfigError, match="overly permissive mode"):
            load_secrets_from_dir(tmp_path, enforce_permissions=True)


@pytest.mark.unit
def test_readme_names_only_files_and_functions_that_exist() -> None:
    root = Path(__file__).parents[3]
    readme = (root / "README.md").read_text(encoding="utf-8")
    links = re.findall(r"\[([^\]]+)\]\((?!https?://)([^)#]+)[^)]*\)", readme)
    spans = re.findall(r"`(\.?\w[\w.-]*(?:/[\w.-]+)+/?|[\w-]+\.(?:py|md|ya?ml|tsx?))`", readme)
    assert links and spans
    source = root / "backend/src/wikiwoowoo"
    folders = (root, source, source / "agent")
    paths = {path for _, path in links}
    paths |= {span for span in spans if not any((folder / span).exists() for folder in folders)}
    assert [path for path in sorted(paths) if not (root / path).exists()] == []
    for name, path in links:
        if re.fullmatch(r"`\w+`", name):
            assert name.strip("`") in (root / path).read_text(encoding="utf-8"), (name, path)
