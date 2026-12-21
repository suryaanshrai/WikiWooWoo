"""Unit tests for the wikiwoowoo CLI surface (D-79 C-6, config check, health worker)."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from wikiwoowoo.cli.main import app


@pytest.mark.unit
def test_cli_surface_includes_c6_commands() -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in (
        "api",
        "worker",
        "migrate",
        "health",
        "config",
        "collection",
        "article",
        "db",
        "users",
        "spend-cap",
        "report",
        "flags",
        "invites",
        "outbox",
        "alert",
        "audit",
        "selftest",
    ):
        assert cmd in result.output


@pytest.mark.unit
def test_cli_config_check_and_health_worker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://research.example.com")
    monkeypatch.setenv("GLOBAL_DAILY_SPEND_CAP_USD", "10.00")
    monkeypatch.setenv(
        "WIKIMEDIA_USER_AGENT_CONTACT", "https://research.example.com ops@example.com"
    )
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", "1025")
    monkeypatch.setenv("SMTP_FROM", "noreply@example.com")
    monkeypatch.setenv("TAVILY_FALLBACK_ENABLED", "false")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    monkeypatch.setenv("CAPTCHA_ENABLED", "false")

    for name in ("db_app_url", "jwt_signing_key", "token_pepper", "selftest_key"):
        (tmp_path / name).write_text("placeholder", encoding="utf-8")

    runner = CliRunner()
    ok = runner.invoke(app, ["config", "check", "--role", "api", "--secrets-dir", str(tmp_path)])
    assert ok.exit_code == 0, ok.output
    assert "Config check OK" in ok.output

    hb = tmp_path / "heartbeat"
    hb.write_text("alive", encoding="utf-8")
    hb_ok = runner.invoke(app, ["health", "worker", "--heartbeat-path", str(hb)])
    assert hb_ok.exit_code == 0

    old_ts = time.time() - 120
    os.utime(hb, (old_ts, old_ts))
    hb_stale = runner.invoke(app, ["health", "worker", "--heartbeat-path", str(hb)])
    assert hb_stale.exit_code == 1
