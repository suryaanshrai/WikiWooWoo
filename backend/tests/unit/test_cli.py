"""The operator command line."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import structlog
import yaml
from typer.testing import CliRunner

from tests.unit.llm_helpers import PRESETS_PATH, PRICING_PATH
from wikiwoowoo.cli.main import app
from wikiwoowoo.core.logging import get_logger


@pytest.mark.unit
def test_cli_has_all_operator_commands() -> None:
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


@pytest.fixture
def one_key_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """A complete setup with the key of one provider; the other keys are empty files."""
    for name, value in {
        "PUBLIC_BASE_URL": "https://research.example.com",
        "GLOBAL_DAILY_SPEND_CAP_USD": "10.00",
        "WIKIMEDIA_USER_AGENT_CONTACT": "https://research.example.com ops@example.com",
        "SMTP_HOST": "127.0.0.1",
        "SMTP_PORT": "1025",
        "SMTP_FROM": "noreply@example.com",
        "TAVILY_FALLBACK_ENABLED": "false",
        "LANGFUSE_ENABLED": "false",
        "CAPTCHA_ENABLED": "false",
        "MODEL_PRESETS_PATH": str(PRESETS_PATH),
        "PRICING_CONFIG_PATH": str(PRICING_PATH),
        "WK_SECRETS_DIR": str(tmp_path),
    }.items():
        monkeypatch.setenv(name, value)
    secrets = ("db_app_url", "jwt_signing_key", "token_pepper", "selftest_key", "openai_api_key")
    for name in secrets:
        (tmp_path / name).write_text("placeholder", encoding="utf-8")
        (tmp_path / name).chmod(0o600)
    for name in ("anthropic_api_key", "gemini_api_key"):
        (tmp_path / name).write_text("", encoding="utf-8")
        (tmp_path / name).chmod(0o600)
    yield
    structlog.reset_defaults()  # The commands log to a stream that CliRunner closes.


@pytest.mark.unit
@pytest.mark.parametrize("command", ["api", "worker"])
def test_a_preset_without_a_needed_stage_stops_the_start(
    command: str, one_key_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    raw = yaml.safe_load(PRESETS_PATH.read_text(encoding="utf-8"))
    del raw["presets"]["fast-p6-v1"]["stages"]["pick_articles"]
    old_file = tmp_path / "old-presets.yaml"
    old_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setenv("MODEL_PRESETS_PATH", str(old_file))
    monkeypatch.setattr("uvicorn.run", lambda *_a, **_k: pytest.fail("the API started"))
    monkeypatch.setattr(
        "wikiwoowoo.worker.main.main", lambda *_a: pytest.fail("the worker started")
    )

    result = CliRunner().invoke(app, [command])
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        f"Cannot start {command}: {old_file}: presets > fast-p6-v1: missing stage(s): pick_articles"
    ]


@pytest.mark.unit
def test_worker_starts_with_one_key_and_logs_as_worker(
    one_key_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_service(*_args: Any, **_kwargs: Any) -> None:
        get_logger("test").info("service_reached")

    monkeypatch.setattr("wikiwoowoo.worker.main.run_worker_service", fake_service)
    result = CliRunner().invoke(app, ["worker"])
    assert result.exit_code == 0, result.output
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert [r["event"] for r in records] == ["models_without_api_key_left_out", "service_reached"]
    assert {r["service"] for r in records} == {"worker"}


@pytest.mark.unit
def test_cli_config_check_and_health_worker(one_key_env: None, tmp_path: Path) -> None:
    runner = CliRunner()
    ok = runner.invoke(app, ["config", "check", "--role", "api"])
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
