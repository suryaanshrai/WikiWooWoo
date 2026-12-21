"""Unit tests for M1 auth crypto, JWT rotation, revocation cache, HMAC, Turnstile, and cursors."""

from __future__ import annotations

import time
import uuid

import httpx
import pytest
import respx
from starlette.requests import Request

from wikiwoowoo.api.middleware import CSP_POLICY
from wikiwoowoo.auth.ip import extract_client_ip, hash_identifier
from wikiwoowoo.auth.passwords import (
    hash_password,
    normalize_email,
    validate_clean_name,
    validate_password_policy,
    verify_password,
    verify_password_constant_time,
)
from wikiwoowoo.auth.tokens import (
    JWTManager,
    RevocationCache,
    generate_personal_token,
    parse_personal_token,
    verify_personal_secret,
)
from wikiwoowoo.auth.turnstile import TURNSTILE_VERIFY_URL, TurnstileVerifier
from wikiwoowoo.core.errors import BadRequestError, UnauthorizedError, ValidationAppError
from wikiwoowoo.db.cursor import decode_cursor, encode_cursor
from wikiwoowoo.db.repos.limits import TokenBucketLimiter


@pytest.mark.unit
def test_argon2id_params_and_constant_time_verify() -> None:
    pw = "correct-horse-battery-staple"
    hashed = hash_password(pw)
    assert hashed.startswith("$argon2id$v=19$m=19456,t=2,p=1$")
    assert verify_password(pw, hashed) is True
    assert verify_password("wrong-password-123", hashed) is False
    assert verify_password_constant_time("anything-at-all", None) is False
    assert verify_password_constant_time(pw, hashed) is True


@pytest.mark.unit
def test_password_email_and_name_validation() -> None:
    validate_password_policy("a-strong-passphrase")
    with pytest.raises(ValidationAppError):
        validate_password_policy("short")
    with pytest.raises(ValidationAppError):
        validate_password_policy("x" * 129)
    with pytest.raises(ValidationAppError):
        validate_password_policy("Password123!")

    assert normalize_email("  Ada@Example.COM ") == "Ada@example.com"
    with pytest.raises(ValidationAppError):
        normalize_email("not-an-email")

    assert validate_clean_name("  Ada  ", field_name="display_name", max_len=60) == "Ada"
    with pytest.raises(ValidationAppError):
        validate_clean_name("bad\x00name", field_name="display_name", max_len=60)


@pytest.mark.unit
def test_jwt_issue_decode_kid_rotation_and_expiry() -> None:
    uid = uuid.uuid4()
    fam = uuid.uuid4()
    mgr1 = JWTManager("secret-key-one-at-least-32-bytes!")
    tok1 = mgr1.issue(user_id=uid, session_family_id=fam)

    claims = mgr1.decode(tok1)
    assert claims.user_id == uid
    assert claims.session_family_id == fam
    assert claims.kid == "k1"
    assert "runs:write" in claims.scopes

    # Key rotation: k2 signs new tokens while k1 stays valid for verification.
    mgr2 = JWTManager(
        "k2:secret-key-two-at-least-32-bytes!,k1:secret-key-one-at-least-32-bytes!"
    )
    tok2 = mgr2.issue(user_id=uid, session_family_id=fam)
    assert mgr2.decode(tok1).kid == "k1"
    assert mgr2.decode(tok2).kid == "k2"

    # Unknown kid rejected
    mgr_other = JWTManager("k9:other-secret-at-least-32-bytes!!,k8:unused")
    with pytest.raises(UnauthorizedError):
        mgr2.decode(mgr_other.issue(user_id=uid, session_family_id=fam))

    # Expired token raises token_expired
    expired = mgr1.issue(user_id=uid, session_family_id=fam, ttl_seconds=10, now=1000)
    with pytest.raises(UnauthorizedError) as exc_info:
        mgr1.decode(expired)
    assert exc_info.value.code == "token_expired"


@pytest.mark.unit
def test_revocation_cache_behavior() -> None:
    cache = RevocationCache(ttl_seconds=30.0)
    assert cache.is_stale(now=100.0) is True
    fam = uuid.uuid4()
    uid = uuid.uuid4()
    cache.replace(
        revoked_families={fam},
        disabled_users={uid},
        revoked_token_prefixes={"abcd1234"},
        now=100.0,
    )
    assert cache.is_stale(now=110.0) is False
    assert cache.is_stale(now=131.0) is True
    assert cache.is_family_revoked(fam) is True
    assert cache.is_user_disabled(uid) is True
    assert cache.is_token_prefix_revoked("abcd1234") is True
    assert cache.is_token_prefix_revoked("ffffffff") is False


@pytest.mark.unit
def test_personal_token_hmac_roundtrip() -> None:
    pepper = "server-side-secret-pepper"
    full_token, prefix, stored_hash = generate_personal_token(pepper)
    assert full_token.startswith(f"wwt_{prefix}_")
    assert len(prefix) == 8

    parsed = parse_personal_token(full_token)
    assert parsed is not None
    parsed_prefix, parsed_secret = parsed
    assert parsed_prefix == prefix
    assert verify_personal_secret(pepper, parsed_secret, stored_hash) is True
    assert verify_personal_secret("wrong-pepper", parsed_secret, stored_hash) is False
    assert parse_personal_token("not-a-personal-token") is None


@pytest.mark.unit
@respx.mock
async def test_turnstile_verifier_and_kill_switch() -> None:
    client = httpx.AsyncClient()
    verifier = TurnstileVerifier(secret_key="test-secret", env_enabled=True, http_client=client)

    async def verify(token: str) -> None:
        await verifier.verify(token, remote_ip="198.51.100.10", db_flag_enabled=True)

    route = respx.post(TURNSTILE_VERIFY_URL).mock(
        return_value=httpx.Response(200, json={"success": True})
    )
    await verify("good-token")
    assert route.called

    respx.post(TURNSTILE_VERIFY_URL).mock(
        return_value=httpx.Response(200, json={"success": False, "error-codes": ["invalid-input"]})
    )
    with pytest.raises(BadRequestError) as exc_info:
        await verify("bad-token")
    assert exc_info.value.code == "captcha_failed"

    with pytest.raises(BadRequestError) as exc_info:
        await verify("")
    assert exc_info.value.code == "captcha_failed"

    respx.post(TURNSTILE_VERIFY_URL).mock(return_value=httpx.Response(502))
    with pytest.raises(BadRequestError) as exc_info:
        await verify("any-token")
    assert exc_info.value.code == "captcha_failed"

    # Either switch turns the check off.
    await verifier.verify(None, remote_ip="198.51.100.10", db_flag_enabled=False)
    disabled = TurnstileVerifier(secret_key="", env_enabled=False, http_client=client)
    await disabled.verify(None, remote_ip="198.51.100.10", db_flag_enabled=True)
    await client.aclose()


@pytest.mark.unit
def test_client_ip_extraction_and_rate_bucket() -> None:
    def make_request(peer: str, xff: str | None = None) -> Request:
        headers = [(b"x-forwarded-for", xff.encode())] if xff else []
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": headers,
            "client": (peer, 12345),
        }
        return Request(scope)

    # Trusted proxy forwards client IP
    req = make_request("172.30.0.1", "203.0.113.5, 172.30.0.1")
    assert extract_client_ip(req, "172.30.0.1") == "203.0.113.5"

    # Untrusted peer cannot spoof X-Forwarded-For
    spoof = make_request("198.51.100.99", "10.0.0.1")
    assert extract_client_ip(spoof, "172.30.0.1") == "198.51.100.99"

    assert len(hash_identifier("203.0.113.5", "salt")) == 32

    limiter = TokenBucketLimiter(capacity=2, window_seconds=60)
    assert limiter.check("u1", now=1000.0).allowed is True
    assert limiter.check("u1", now=1000.0).allowed is True
    denied = limiter.check("u1", now=1000.0)
    assert denied.allowed is False
    assert "Retry-After" in denied.headers()
    assert limiter.check("u1", now=1031.0).allowed is True


@pytest.mark.unit
def test_chat_cursor_and_csp_policy() -> None:
    from datetime import UTC, datetime

    now = datetime.fromtimestamp(int(time.time()), tz=UTC)
    cid = uuid.uuid4()
    encoded = encode_cursor(now, cid)
    ts_out, cid_out = decode_cursor(encoded)
    assert ts_out == now
    assert cid_out == cid

    with pytest.raises(BadRequestError) as exc_info:
        decode_cursor("!!!invalid!!!")
    assert exc_info.value.code == "invalid_cursor"

    assert "https://challenges.cloudflare.com" in CSP_POLICY
    assert "frame-ancestors 'none'" in CSP_POLICY
    assert "object-src 'none'" in CSP_POLICY
