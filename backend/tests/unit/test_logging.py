"""Unit tests for structured JSON logging and SEC-4 / MU-1 redaction."""

from __future__ import annotations

import io
import json
import uuid

import pytest
import structlog

from wikiwoowoo.core.logging import REDACTED, configure_logging, get_logger


@pytest.mark.unit
def test_structured_logging_required_fields_and_redaction() -> None:
    buf = io.StringIO()
    configure_logging(service="worker", instance_id="wrk-01", level="INFO", stream=buf)
    structlog.contextvars.clear_contextvars()

    run_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    structlog.contextvars.bind_contextvars(run_id=run_id, user_id=user_id, request_id="req-123")

    log = get_logger("test")
    log.info(
        "llm.call.settled",
        stage="write",
        provider="anthropic",
        model="claude-sonnet-5-5",
        duration_ms=420,
        cost_usd=0.0123,
        tokens={"in": 1000, "out": 200, "cache_r": 0, "cache_w": 0, "reason": 0},
        token_count=1200,
        ip_hash="abc123def456",
        # Forbidden sensitive fields that MUST be redacted:
        question="What is the capital of Mars?",
        answer="Secret answer prose",
        password="hunter2",
        authorization="Bearer eyJhbGciOiJFZERTQSJ9.payload.sig",
        personal_token="wwt_3f9a1c2b_secretpart",
        client_ip="203.0.113.9",
        nested={
            "passage_text": "Full Wikipedia paragraph here",
            "api_key": "sk-ant-secret",
            "safe_note": "Postgres uri postgresql://wk_app:supersecret@db:5432/wikiwoowoo",
        },
    )
    structlog.contextvars.clear_contextvars()

    lines = [line for line in buf.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1
    record = json.loads(lines[0])

    # OBS-1 required metadata
    assert record["ts"].endswith("Z")
    assert record["level"] == "INFO"
    assert record["service"] == "worker"
    assert record["instance_id"] == "wrk-01"
    assert record["event"] == "llm.call.settled"
    assert record["run_id"] == run_id
    assert record["user_id"] == user_id
    assert record["request_id"] == "req-123"
    assert record["tokens"] == {"in": 1000, "out": 200, "cache_r": 0, "cache_w": 0, "reason": 0}
    assert record["token_count"] == 1200
    assert record["ip_hash"] == "abc123def456"

    # SEC-4 / MU-1 redactions
    for forbidden_key in (
        "question",
        "answer",
        "password",
        "authorization",
        "personal_token",
        "client_ip",
    ):
        assert record[forbidden_key] == REDACTED

    assert record["nested"]["passage_text"] == REDACTED
    assert record["nested"]["api_key"] == REDACTED
    assert "supersecret" not in record["nested"]["safe_note"]
    assert "eyJhbGciOiJFZERTQSJ9" not in json.dumps(record)
    assert "wwt_3f9a1c2b" not in json.dumps(record)
    assert "hunter2" not in json.dumps(record)
