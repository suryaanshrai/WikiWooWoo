"""Unit tests for M4: validation, templates, backoff, EventHub cap, and selftest HMAC."""

from __future__ import annotations

import uuid
from datetime import timedelta

import aiosmtplib
import pytest

from wikiwoowoo.api.selftest import (
    NonceReplayCache,
    sign_selftest_header,
    verify_selftest_header,
)
from wikiwoowoo.api.sse import EventHub, format_sse_frame
from wikiwoowoo.core.errors import RateLimitedError, ValidationAppError
from wikiwoowoo.db.repos.events import (
    format_queued_headline,
    format_terminal_headline,
    sanitize_template_text,
)
from wikiwoowoo.db.repos.notifications import (
    format_notification_payload,
    render_operator_alert_email,
    render_run_finished_email,
)
from wikiwoowoo.db.repos.run_clarifications import validate_clarification_free_text
from wikiwoowoo.db.repos.run_submission import (
    normalize_and_validate_question,
    validate_request_id,
)
from wikiwoowoo.worker.emails import _is_permanent_smtp_error, compute_retry_delay

pytestmark = pytest.mark.unit


def test_run_input_validation_and_sanitization() -> None:
    assert validate_request_id("req-2026.12_21:01") == "req-2026.12_21:01"
    with pytest.raises(ValidationAppError):
        validate_request_id("bad id with spaces")

    assert normalize_and_validate_question("  Hello\x00\x07 world!  ") == "Hello world!"
    with pytest.raises(ValidationAppError):
        normalize_and_validate_question("ab")
    with pytest.raises(ValidationAppError):
        normalize_and_validate_question("x" * 2001)

    assert validate_clarification_free_text("  Apple Corps\x00  ") == "Apple Corps"
    with pytest.raises(ValidationAppError):
        validate_clarification_free_text("   ")
    with pytest.raises(ValidationAppError):
        validate_clarification_free_text("a" * 201)

    assert len(sanitize_template_text("a" * 200, max_len=120)) == 120
    assert "\x00" not in sanitize_template_text("hi\x00there")


def test_headlines_and_notification_payload_templates() -> None:
    assert "position 3" in format_queued_headline("new", queue_position=3)
    assert "2 research runs" in format_queued_headline("new", queue_wait_reason="user_cap")
    assert "00:00 UTC" in format_queued_headline("new", queue_wait_reason="spend_capped")
    assert "picking up" in format_queued_headline("resume_clarification")
    assert "interruption" in format_queued_headline("resume_drain")

    assert format_terminal_headline("completed", "answered") == "Done"
    assert "gaps" in format_terminal_headline("completed_with_gaps", "budget_exhausted")
    assert "inactivity" in format_terminal_headline("cancelled", "inactivity_timeout")
    assert format_terminal_headline("cancelled", "user_cancelled") == "Cancelled"

    nid, rid, cid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    payload = format_notification_payload(
        notification_id=nid,
        run_id=rid,
        chat_id=cid,
        status="completed",
        end_reason="answered",
        question="Q" * 180,
    )
    assert payload["tag"] == f"wk-notif-{nid}"
    assert len(payload["body"]) <= 120
    assert payload["target_path"] == f"/chats/{cid}?run={rid}"


def test_email_templates_escape_html_and_respect_summary_flag() -> None:
    subject, text, html = render_run_finished_email(
        public_base_url="https://research.example.com",
        chat_id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        question="What is <script>alert(1)</script>?",
        run_status="completed",
        end_reason="answered",
        answer_summary="<b>Summary</b> content.",
        include_answer_summary=True,
    )
    assert subject.startswith("[WikiWooWoo] Research finished:")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "&lt;b&gt;Summary&lt;/b&gt;" in html
    assert "Summary" in text

    _, text_no_sum, html_no_sum = render_run_finished_email(
        public_base_url="https://research.example.com",
        chat_id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        question="Question?",
        run_status="completed",
        end_reason="answered",
        answer_summary="Hidden summary.",
        include_answer_summary=False,
    )
    assert "Hidden summary." not in text_no_sum
    assert "Hidden summary." not in html_no_sum

    a_subj, a_txt, a_html = render_operator_alert_email(
        alert_name="EmailOutboxStalled",
        summary="Queue depth <high>",
        details={"count": 12},
    )
    assert "EmailOutboxStalled" in a_subj
    assert "12" in a_txt
    assert "&lt;high&gt;" in a_html


def test_d78_email_retry_backoff_and_permanent_5xx() -> None:
    assert compute_retry_delay(1) == timedelta(minutes=1)
    assert compute_retry_delay(2) == timedelta(minutes=5)
    assert compute_retry_delay(3) == timedelta(minutes=30)
    assert compute_retry_delay(4) == timedelta(hours=6)

    assert _is_permanent_smtp_error(aiosmtplib.SMTPResponseException(550, "User unknown")) is True
    assert _is_permanent_smtp_error(aiosmtplib.SMTPResponseException(421, "Try later")) is False
    assert _is_permanent_smtp_error(ConnectionError("reset")) is False


def test_event_hub_stream_cap_and_sse_framing() -> None:
    hub = EventHub("", max_streams_per_user=6)
    uid = uuid.uuid4()
    for i in range(6):
        hub.acquire_stream(uid, stream_type="run" if i < 5 else "user")
    assert hub.active_stream_count(uid) == 6

    with pytest.raises(RateLimitedError) as exc_info:
        hub.acquire_stream(uid, stream_type="run")
    assert exc_info.value.code == "too_many_streams"
    assert exc_info.value.http_status == 429

    hub.release_stream(uid, stream_type="run")
    assert hub.active_stream_count(uid) == 5
    hub.acquire_stream(uid, stream_type="run")

    frame = format_sse_frame(event="article.added", event_id=7, data={"seq": 7})
    assert frame.startswith("id: 7\nevent: article.added\ndata: {\"seq\":7}\n\n")


def test_selftest_hmac_window_and_nonce_replay() -> None:
    key = "test-selftest-secret-key"
    cache = NonceReplayCache()
    hdr = sign_selftest_header(key, timestamp=1000, nonce="n1")
    assert verify_selftest_header(hdr, key, now=1010, nonce_cache=cache) is True
    # Replay of same nonce must fail
    assert verify_selftest_header(hdr, key, now=1010, nonce_cache=cache) is False
    # Expired window must fail
    hdr_old = sign_selftest_header(key, timestamp=1000, nonce="n2")
    assert verify_selftest_header(hdr_old, key, now=1100, nonce_cache=cache) is False
    # Bad key / missing header must fail
    assert verify_selftest_header(hdr_old, "wrong-key", now=1005, nonce_cache=cache) is False
    assert verify_selftest_header(None, key, now=1005, nonce_cache=cache) is False
