"""Logs have the same fields everywhere and hold no credentials."""

from __future__ import annotations

import io
import json
import logging
import uuid
from pathlib import Path

import pytest
import structlog

from wikiwoowoo.core.logging import (
    REDACTED,
    configure_logging,
    get_logger,
    never_show,
    redact_text,
)

pytestmark = pytest.mark.unit


def test_a_line_has_the_common_fields_and_hides_only_credentials() -> None:
    buf = io.StringIO()
    configure_logging(service="worker", instance_id="wrk-01", level="INFO", stream=buf)
    run_id = str(uuid.uuid4())

    with structlog.contextvars.bound_contextvars(run_id=run_id, request_id="req-12345"):
        get_logger("test").info(
            "llm_call",
            tokens={"input": 1000, "output": 200},
            token_count=1200,
            question="What is the capital of Mars?",
            error="write to jo@example.com",
            password="hunter2",
            authorization="Bearer eyJhbGciOiJFZERTQSJ9.payload.sig",
            personal_token="wwt_3f9a1c2b_secretpart",
            cookies={"session": "abc-session"},
            nested={"api_key": "short-key", "note": "postgresql://wk_app:supersecret@db:5432/app"},
        )

    [line] = buf.getvalue().splitlines()
    record = json.loads(line)
    assert record["ts"].endswith("Z")
    assert record["level"] == "INFO"
    assert (record["service"], record["instance_id"]) == ("worker", "wrk-01")
    assert (record["run_id"], record["request_id"]) == (run_id, "req-12345")
    assert record["tokens"] == {"input": 1000, "output": 200}
    assert record["token_count"] == 1200
    assert record["question"] == "What is the capital of Mars?"
    assert record["error"] == "write to jo@example.com"
    for key in ("password", "authorization", "personal_token", "cookies"):
        assert record[key] == REDACTED
    assert record["nested"]["api_key"] == REDACTED
    assert "supersecret" not in line


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("Incorrect API key provided: sk-proj-abcdef0123456789abcdef.", "abcdef0123456789"),
        ("key AIzaSyA0123456789abcdefghijklmnopqrstu is not valid", "SyA0123456789"),
        ("header was Bearer abc123def456", "abc123def456"),
        ("connect to postgresql://app:pa55word@db/app failed", "pa55word"),
        ("open https://site.test/reset-password?token=Zm9vYmFy_x-1", "Zm9vYmFy"),
        ('{"user": "jo", "refresh_token": "r3fr3sh"}', "r3fr3sh"),
        (json.dumps({"input": json.dumps({"password": "hunter2"})}), "hunter2"),
    ],
)
def test_a_credential_inside_a_longer_text_is_removed(text: str, secret: str) -> None:
    assert secret not in redact_text(text)
    assert REDACTED in redact_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "Who were the bearer certificates issued to?",
        "What is a basic understanding of a secret token in cryptography?",
        "https://en.wikipedia.org/wiki/Ratio_2:1@home",
        "The risk-assessment-of-long-term-projects article",
    ],
)
def test_normal_text_stays_as_it_is(text: str) -> None:
    assert redact_text(text) == text


def test_a_known_secret_is_removed_whatever_it_looks_like(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("wikiwoowoo.core.logging._known_secrets", set())
    never_show("plainlookingvalue")
    assert redact_text("401 for plainlookingvalue") == f"401 for {REDACTED}"


def test_with_a_log_folder_every_line_also_goes_to_a_file(tmp_path: Path) -> None:
    buf = io.StringIO()
    folder = tmp_path / "logs"
    configure_logging(service="api", stream=buf, log_dir=str(folder))
    try:
        get_logger("test").info("http_request", status=200)
        # A line of a library, with an error whose message contains a password.
        try:
            raise ValueError("password in postgresql://app:pa55word@db/app")
        except ValueError:
            logging.getLogger("uvicorn.error").exception("startup failed")
    finally:
        configure_logging(stream=io.StringIO())

    lines = (folder / "api.log").read_text(encoding="utf-8").splitlines()
    assert len(buf.getvalue().splitlines()) == 2
    ours, foreign = map(json.loads, lines)
    assert (ours["event"], ours["status"]) == ("http_request", 200)
    assert foreign["event"] == "startup failed"
    assert "ValueError: password in" in foreign["exception"]
    assert "pa55word" not in lines[1]
