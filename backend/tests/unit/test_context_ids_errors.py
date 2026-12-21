"""Unit tests for UserContext, UUIDv7/fingerprinting, and domain error envelopes."""

from __future__ import annotations

import uuid
from dataclasses import FrozenInstanceError

import pytest

from wikiwoowoo.core.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    RateLimitedError,
    ServiceCapacityError,
)
from wikiwoowoo.core.ids import compute_request_fingerprint, new_error_id, new_uuid7
from wikiwoowoo.db.context import UserContext


@pytest.mark.unit
def test_user_context_immutability_and_scopes() -> None:
    uid = new_uuid7()
    ctx = UserContext(
        user_id=uid,
        auth_via="personal_token",
        scopes=frozenset({"runs:read"}),
        token_id=new_uuid7(),
    )

    assert ctx.has_scope("runs:read") is True
    assert ctx.has_scope("runs:write") is False
    ctx.require_scope("runs:read")

    with pytest.raises(ForbiddenError) as exc_info:
        ctx.require_scope("runs:write")
    assert exc_info.value.http_status == 403
    assert exc_info.value.code == "insufficient_scope"

    with pytest.raises(FrozenInstanceError):
        ctx.user_id = new_uuid7()  # type: ignore[misc]

    with pytest.raises(TypeError):
        UserContext(user_id="not-a-uuid")  # type: ignore[arg-type]


@pytest.mark.unit
def test_uuid7_and_request_fingerprint() -> None:
    id1 = new_uuid7()
    id2 = new_uuid7()
    assert isinstance(id1, uuid.UUID)
    assert id1.version == 7
    assert id2.version == 7
    assert id1 != id2

    err_id = new_error_id()
    assert err_id.startswith("err_")
    assert len(err_id) == 16

    chat_id = new_uuid7()
    fp1 = compute_request_fingerprint(
        question="  Tell   me about   Mercury  ",
        mode="fast",
        interactive=True,
        chat_id=chat_id,
    )
    fp2 = compute_request_fingerprint(
        question="Tell me about Mercury",
        mode="fast",
        interactive=True,
        chat_id=chat_id,
    )
    fp3 = compute_request_fingerprint(
        question="Tell me about Mercury",
        mode="detailed",
        interactive=True,
        chat_id=chat_id,
    )
    assert len(fp1) == 32
    assert fp1 == fp2
    assert fp1 != fp3


@pytest.mark.unit
def test_error_envelopes() -> None:
    err = RateLimitedError(
        "Daily research run limit (20) reached.",
        code="daily_quota_exceeded",
        retry_after_seconds=3600,
        details={"limit": 20},
    )
    env = err.to_envelope()
    assert err.http_status == 429
    assert env["error"]["code"] == "daily_quota_exceeded"
    assert env["error"]["retry_after_seconds"] == 3600
    assert env["error"]["error_id"].startswith("err_")
    assert env["error"]["details"] == {"limit": 20}

    assert NotFoundError("Missing").http_status == 404
    assert ConflictError("Conflict", code="request_id_conflict").http_status == 409
    cap = ServiceCapacityError("Paused until 00:00 UTC", retry_after_seconds=120)
    assert cap.http_status == 503
    assert cap.to_envelope()["error"]["code"] == "service_capacity_reached"
