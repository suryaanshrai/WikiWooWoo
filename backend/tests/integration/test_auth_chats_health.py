"""Integration tests for M1: Auth+Mailpit, Refresh/Reuse, 403/409/429, MU-1 404, Health."""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from wikiwoowoo.api.app import create_app
from wikiwoowoo.core.config import SecretsBundle, Settings
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import chats as chats_repo
from wikiwoowoo.worker.emails import dispatch_email_batch

MAILPIT_API = os.environ.get("WK_TEST_MAILPIT_URL", "http://127.0.0.1:8025")
MAILPIT_SMTP_HOST = os.environ.get("WK_TEST_SMTP_HOST", "127.0.0.1")
MAILPIT_SMTP_PORT = int(os.environ.get("WK_TEST_SMTP_PORT", "1025"))
BASE_URL = "https://research.example.com"
CSRF_HEADERS = {"X-WK-CSRF": "1", "Origin": BASE_URL}


def _make_settings(
    db_url: str, *, captcha_enabled: bool = True, email_verification: bool = True
) -> Settings:
    return Settings(
        PUBLIC_BASE_URL=BASE_URL,
        GLOBAL_DAILY_SPEND_CAP_USD=Decimal("10.00"),
        WIKIMEDIA_USER_AGENT_CONTACT="https://research.example.com ops@example.com",
        SMTP_HOST=MAILPIT_SMTP_HOST,
        SMTP_PORT=MAILPIT_SMTP_PORT,
        SMTP_FROM="noreply@wikiwoowoo.test",
        SMTP_TLS_MODE="none",
        CAPTCHA_ENABLED=captcha_enabled,
        EMAIL_VERIFICATION_ENABLED=email_verification,
        TAVILY_FALLBACK_ENABLED=False,
        LANGFUSE_ENABLED=False,
        FORWARDED_ALLOW_IPS="127.0.0.1,172.30.0.1,testclient",
        MODEL_PRESETS_PATH=Path("/nonexistent/model-presets.yaml"),
        PRICING_CONFIG_PATH=Path("/nonexistent/pricing.yaml"),
        secrets=SecretsBundle(
            db_app_url=db_url,
            jwt_signing_key="test-jwt-signing-key-at-least-32-bytes!",
            token_pepper="test-token-pepper-secret",
            selftest_key="test-selftest-key",
            turnstile_secret_key="test-turnstile-secret",
        ),
    )


def _mock_turnstile_client() -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        ok = "response=valid-turnstile" in body
        return httpx.Response(200, json={"success": ok})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _flush_emails(app: Any, settings: Settings) -> int:
    async with app.state.wk.pools.app_pool.connection() as conn:
        return (await dispatch_email_batch(conn, settings, worker_id="test"))["sent"]


async def _latest_mailpit_text(to_email: str) -> str:
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.get(
            f"{MAILPIT_API}/api/v1/search", params={"query": f'to:"{to_email}"'}
        )
        resp.raise_for_status()
        messages = resp.json().get("messages", [])
        for msg in messages:
            recipients = [r.get("Address", "").lower() for r in msg.get("To", [])]
            if to_email.lower() in recipients:
                detail = await client.get(f"{MAILPIT_API}/api/v1/message/{msg['ID']}")
                detail.raise_for_status()
                return str(detail.json().get("Text", ""))
    raise AssertionError(f"No Mailpit email found for {to_email}")


def _extract_token_param(body_text: str, param: str = "token") -> str:
    match = re.search(rf"[?&]{param}=([A-Za-z0-9_-]+)", body_text)
    assert match is not None, f"Could not find {param}= in email body: {body_text}"
    return match.group(1)


def _restore_flags(db_conn: psycopg.Connection[dict[str, object]]) -> None:
    db_conn.execute(
        """
        UPDATE service_flags SET value = 'false'::jsonb, updated_at = now()
        WHERE key IN ('spend_capped', 'admission_paused');
        UPDATE service_flags SET value = '"open"'::jsonb, updated_at = now()
        WHERE key = 'registration_mode';
        UPDATE service_flags SET value = 'true'::jsonb, updated_at = now()
        WHERE key = 'captcha_enabled';
        """
    )


@pytest.fixture(autouse=True)
def reset_tables(db_conn: psycopg.Connection[dict[str, object]]) -> Any:
    db_conn.execute(
        """
        TRUNCATE TABLE
            email_verifications, password_resets, auth_sessions, personal_tokens,
            runs, chats, outbound_emails, rate_counters, users
        CASCADE
        """
    )
    _restore_flags(db_conn)
    yield
    _restore_flags(db_conn)


@pytest.fixture()
async def api_env(
    test_db_url: str,
) -> AsyncIterator[tuple[Any, httpx.AsyncClient, Settings]]:
    settings = _make_settings(test_db_url)
    turnstile_client = _mock_turnstile_client()
    app = create_app(settings, turnstile_client=turnstile_client)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
            yield app, client, settings
    await turnstile_client.aclose()


async def _register_and_verify(
    app: Any,
    client: httpx.AsyncClient,
    settings: Settings,
    email: str,
    password: str = "correct-horse-battery-staple",  # noqa: S107
    display_name: str = "Ada Lovelace",
    ip: str = "203.0.113.10",
) -> tuple[str, str]:
    """Helper returning ``(access_token, refresh_cookie)`` for a verified user."""
    reg = await client.post(
        "/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "display_name": display_name,
            "turnstile_token": "valid-turnstile",
        },
        headers={"X-Forwarded-For": ip},
    )
    assert reg.status_code == 202, reg.text
    sent = await _flush_emails(app, settings)
    assert sent >= 1

    mail_text = await _latest_mailpit_text(email)
    verify_tok = _extract_token_param(mail_text)
    ver = await client.post("/v1/auth/verify", json={"token": verify_tok})
    assert ver.status_code == 200, ver.text
    data = ver.json()
    refresh_cookie = ver.cookies["wk_refresh"]
    return str(data["access_token"]), refresh_cookie


@pytest.mark.integration
async def test_full_auth_mailpit_verify_login_refresh_reuse_logout(
    api_env: tuple[Any, httpx.AsyncClient, Settings],
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    app, client, settings = api_env
    email = "ada@example.com"
    pw = "a-very-safe-passphrase-123"

    # Register sends verification email to Mailpit and scrubs token post-send
    reg = await client.post(
        "/v1/auth/register",
        json={
            "email": email,
            "password": pw,
            "display_name": "Ada",
            "turnstile_token": "valid-turnstile",
        },
    )
    assert reg.status_code == 202
    assert await _flush_emails(app, settings) == 1

    scrubbed_row = db_conn.execute(
        "SELECT status, body_text FROM outbound_emails WHERE to_address = %s",
        (email,),
    ).fetchone()
    assert scrubbed_row is not None
    assert scrubbed_row["status"] == "sent"
    assert "token=" not in str(scrubbed_row["body_text"])

    # Anti-enumeration: duplicate registration returns identical 202
    dup = await client.post(
        "/v1/auth/register",
        json={"email": email, "password": pw, "turnstile_token": "valid-turnstile"},
    )
    assert dup.status_code == 202
    assert dup.json() == reg.json()

    # Verify via Mailpit link -> 200 + HttpOnly; Secure; SameSite=Strict cookie
    mail_text = await _latest_mailpit_text(email)
    ver_tok = _extract_token_param(mail_text)
    ver = await client.post("/v1/auth/verify", json={"token": ver_tok})
    assert ver.status_code == 200
    set_cookie = ver.headers["set-cookie"].lower()
    assert "wk_refresh=" in set_cookie
    assert "httponly" in set_cookie
    assert "secure" in set_cookie
    assert "samesite=strict" in set_cookie
    assert "path=/v1/auth" in set_cookie

    # Single-use verification token cannot be reused
    ver_again = await client.post("/v1/auth/verify", json={"token": ver_tok})
    assert ver_again.status_code == 400
    assert ver_again.json()["error"]["code"] == "invalid_token"

    # Login creates a fresh session
    login = await client.post("/v1/auth/login", json={"email": email, "password": pw})
    assert login.status_code == 200
    r1 = login.cookies["wk_refresh"]
    a1 = login.json()["access_token"]

    # GET & PATCH /v1/me
    me_res = await client.get("/v1/me", headers={"Authorization": f"Bearer {a1}"})
    assert me_res.status_code == 200
    assert me_res.json()["email_verified"] is True
    assert me_res.json()["quota"]["daily_runs_limit"] == 20

    patch_res = await client.patch(
        "/v1/me",
        json={"display_name": "Ada B.", "settings": {"default_mode": "fast", "theme": "dark"}},
        headers={"Authorization": f"Bearer {a1}"},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["display_name"] == "Ada B."
    assert patch_res.json()["settings"]["default_mode"] == "fast"

    # CSRF enforced on refresh
    no_csrf = await client.post("/v1/auth/refresh", cookies={"wk_refresh": r1})
    assert no_csrf.status_code == 403
    assert no_csrf.json()["error"]["code"] == "csrf_check_failed"

    bad_origin = await client.post(
        "/v1/auth/refresh",
        headers={"X-WK-CSRF": "1", "Origin": "https://evil.example"},
        cookies={"wk_refresh": r1},
    )
    assert bad_origin.status_code == 403

    # Rotate refresh cookie
    ref1 = await client.post("/v1/auth/refresh", headers=CSRF_HEADERS, cookies={"wk_refresh": r1})
    assert ref1.status_code == 200
    r2 = ref1.cookies["wk_refresh"]
    a2 = ref1.json()["access_token"]
    assert r2 != r1

    # Reusing r1 detects reuse and revokes the entire session family
    reuse = await client.post("/v1/auth/refresh", headers=CSRF_HEADERS, cookies={"wk_refresh": r1})
    assert reuse.status_code == 401
    assert reuse.json()["error"]["code"] == "session_reuse_detected"

    # Even r2 and a2 are now revoked!
    ref2 = await client.post("/v1/auth/refresh", headers=CSRF_HEADERS, cookies={"wk_refresh": r2})
    assert ref2.status_code == 401
    me_after = await client.get("/v1/me", headers={"Authorization": f"Bearer {a2}"})
    assert me_after.status_code == 401
    assert me_after.json()["error"]["code"] == "token_revoked"

    # Re-login and logout
    login2 = await client.post("/v1/auth/login", json={"email": email, "password": pw})
    assert login2.status_code == 200
    r3 = login2.cookies["wk_refresh"]
    logout = await client.post("/v1/auth/logout", headers=CSRF_HEADERS, cookies={"wk_refresh": r3})
    assert logout.status_code == 204
    assert "max-age=0" in logout.headers["set-cookie"].lower()


@pytest.mark.integration
async def test_turnstile_enforcement_and_extra_forbid(
    api_env: tuple[Any, httpx.AsyncClient, Settings],
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    _, client, _ = api_env

    # Invalid Turnstile token -> 400 captcha_failed
    bad = await client.post(
        "/v1/auth/register",
        json={
            "email": "bot@example.com",
            "password": "valid-password-12345",
            "turnstile_token": "bad-token",
        },
        headers={"X-Forwarded-For": "203.0.113.20"},
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "captcha_failed"

    # extra="forbid" rejects unknown/disallowed fields with 422
    extra = await client.post(
        "/v1/auth/register",
        json={
            "email": "x@example.com",
            "password": "valid-password-12345",
            "provider": "openai",
        },
    )
    assert extra.status_code == 422
    assert extra.json()["error"]["code"] == "validation_error"

    # DB kill switch disables Turnstile enforcement
    db_conn.execute(
        "UPDATE service_flags SET value = 'false'::jsonb WHERE key = 'captcha_enabled'"
    )
    bypass = await client.post(
        "/v1/auth/register",
        json={"email": "human@example.com", "password": "valid-password-12345"},
        headers={"X-Forwarded-For": "203.0.113.21"},
    )
    assert bypass.status_code == 202


@pytest.mark.integration
async def test_unverified_403_personal_tokens_409_and_scopes(
    api_env: tuple[Any, httpx.AsyncClient, Settings],
) -> None:
    app, client, settings = api_env

    # Unverified user can sign in and call /v1/me, but gets 403 on /v1/tokens
    await client.post(
        "/v1/auth/register",
        json={
            "email": "unver@example.com",
            "password": "valid-password-12345",
            "turnstile_token": "valid-turnstile",
        },
        headers={"X-Forwarded-For": "203.0.113.30"},
    )
    login = await client.post(
        "/v1/auth/login",
        json={"email": "unver@example.com", "password": "valid-password-12345"},
    )
    assert login.status_code == 200
    unver_tok = login.json()["access_token"]
    assert (
        await client.get("/v1/me", headers={"Authorization": f"Bearer {unver_tok}"})
    ).status_code == 200
    denied_tok = await client.post(
        "/v1/tokens",
        json={"name": "cli", "scopes": ["runs:read"]},
        headers={"Authorization": f"Bearer {unver_tok}"},
    )
    assert denied_tok.status_code == 403
    assert denied_tok.json()["error"]["code"] == "email_unverified"

    # Verified user creates up to 10 personal tokens; 11th returns 409
    access, _ = await _register_and_verify(
        app, client, settings, "tokowner@example.com", ip="203.0.113.31"
    )
    created_raw = ""
    created_id = ""
    for i in range(10):
        res = await client.post(
            "/v1/tokens",
            json={"name": f"token-{i}", "scopes": ["runs:read"], "expires_in_days": 90},
            headers={"Authorization": f"Bearer {access}"},
        )
        assert res.status_code == 201, res.text
        if i == 0:
            created_raw = res.json()["token"]
            created_id = res.json()["id"]
            assert created_raw.startswith("wwt_")

    eleventh = await client.post(
        "/v1/tokens",
        json={"name": "token-10", "scopes": ["runs:read"]},
        headers={"Authorization": f"Bearer {access}"},
    )
    assert eleventh.status_code == 409
    assert eleventh.json()["error"]["code"] == "token_limit_reached"

    # Personal token cannot hit account endpoints or write chats without runs:write
    assert (
        await client.get("/v1/me", headers={"Authorization": f"Bearer {created_raw}"})
    ).status_code == 403
    assert (
        await client.post(
            "/v1/chats",
            json={"title": "nope"},
            headers={"Authorization": f"Bearer {created_raw}"},
        )
    ).status_code == 403
    assert (
        await client.get("/v1/chats", headers={"Authorization": f"Bearer {created_raw}"})
    ).status_code == 200

    # Revoke personal token -> immediate 401
    del_res = await client.delete(
        f"/v1/tokens/{created_id}", headers={"Authorization": f"Bearer {access}"}
    )
    assert del_res.status_code == 204
    revoked_use = await client.get(
        "/v1/chats", headers={"Authorization": f"Bearer {created_raw}"}
    )
    assert revoked_use.status_code == 401
    assert revoked_use.json()["error"]["code"] == "token_revoked"


@pytest.mark.integration
async def test_rate_limits_429_and_password_reset_keeps_tokens(
    api_env: tuple[Any, httpx.AsyncClient, Settings],
) -> None:
    app, client, settings = api_env

    # Register per-IP limit (5/hour)
    for i in range(5):
        r = await client.post(
            "/v1/auth/register",
            json={
                "email": f"rl{i}@example.com",
                "password": "valid-password-12345",
                "turnstile_token": "valid-turnstile",
            },
            headers={"X-Forwarded-For": "203.0.113.55"},
        )
        assert r.status_code == 202
        assert "x-ratelimit-limit" in r.headers
    sixth = await client.post(
        "/v1/auth/register",
        json={
            "email": "rl5@example.com",
            "password": "valid-password-12345",
            "turnstile_token": "valid-turnstile",
        },
        headers={"X-Forwarded-For": "203.0.113.55"},
    )
    assert sixth.status_code == 429
    assert "retry-after" in sixth.headers

    # Password reset revokes sessions, keeps personal tokens, and emails notice
    access, refresh_cookie = await _register_and_verify(
        app, client, settings, "reset@example.com", ip="203.0.113.56"
    )
    pt = await client.post(
        "/v1/tokens",
        json={"name": "keep-me", "scopes": ["runs:read"]},
        headers={"Authorization": f"Bearer {access}"},
    )
    assert pt.status_code == 201
    pt_raw = pt.json()["token"]

    req = await client.post(
        "/v1/auth/password-reset/request",
        json={"email": "reset@example.com", "turnstile_token": "valid-turnstile"},
        headers={"X-Forwarded-For": "203.0.113.56"},
    )
    assert req.status_code == 202
    assert await _flush_emails(app, settings) >= 1
    reset_mail = await _latest_mailpit_text("reset@example.com")
    assert f"{settings.PUBLIC_BASE_URL}/reset-password?token=" in reset_mail
    reset_tok = _extract_token_param(reset_mail)

    conf = await client.post(
        "/v1/auth/password-reset/confirm",
        json={"token": reset_tok, "new_password": "brand-new-strong-password"},
    )
    assert conf.status_code == 200
    assert await _flush_emails(app, settings) == 1
    notice = await _latest_mailpit_text("reset@example.com")
    assert "keep-me" in notice

    # Old browser session revoked, personal token still works
    assert (
        await client.post(
            "/v1/auth/refresh",
            headers=CSRF_HEADERS,
            cookies={"wk_refresh": refresh_cookie},
        )
    ).status_code == 401
    assert (
        await client.get("/v1/chats", headers={"Authorization": f"Bearer {pt_raw}"})
    ).status_code == 200


@pytest.mark.integration
async def test_password_reset_also_verifies_the_address(
    api_env: tuple[Any, httpx.AsyncClient, Settings],
) -> None:
    app, client, settings = api_env
    email = "never-verified@example.com"
    await client.post(
        "/v1/auth/register",
        json={
            "email": email,
            "password": "correct-horse-battery-staple",
            "turnstile_token": "valid-turnstile",
        },
    )
    await client.post(
        "/v1/auth/password-reset/request",
        json={"email": email, "turnstile_token": "valid-turnstile"},
    )
    await _flush_emails(app, settings)
    token = _extract_token_param(await _latest_mailpit_text(email))
    new_password = "brand-new-strong-password"
    confirmed = await client.post(
        "/v1/auth/password-reset/confirm", json={"token": token, "new_password": new_password}
    )
    assert confirmed.status_code == 200

    login = await client.post("/v1/auth/login", json={"email": email, "password": new_password})
    assert login.json()["user"]["email_verified"] is True


@pytest.mark.integration
async def test_mu1_isolation_chats_pagination_and_archived_conflict(
    api_env: tuple[Any, httpx.AsyncClient, Settings],
) -> None:
    app, client, settings = api_env
    tok_a, _ = await _register_and_verify(
        app, client, settings, "usera@example.com", ip="203.0.113.70"
    )
    tok_b, _ = await _register_and_verify(
        app, client, settings, "userb@example.com", ip="203.0.113.71"
    )

    chat_ids: list[str] = []
    for idx in range(3):
        c = await client.post(
            "/v1/chats",
            json={"title": f"Research {idx}"},
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert c.status_code == 201
        chat_ids.append(c.json()["id"])

    # Pagination
    p1 = await client.get("/v1/chats?limit=2", headers={"Authorization": f"Bearer {tok_a}"})
    assert p1.status_code == 200
    assert len(p1.json()["items"]) == 2
    assert p1.json()["has_more"] is True
    p2 = await client.get(
        f"/v1/chats?limit=2&cursor={p1.json()['next_cursor']}",
        headers={"Authorization": f"Bearer {tok_a}"},
    )
    assert p2.status_code == 200
    assert len(p2.json()["items"]) == 1
    assert p2.json()["has_more"] is False

    # User A token created
    t_a = await client.post(
        "/v1/tokens",
        json={"name": "secret-a", "scopes": ["runs:read"]},
        headers={"Authorization": f"Bearer {tok_a}"},
    )
    assert t_a.status_code == 201
    t_a_id = t_a.json()["id"]

    # MU-1: User B gets 404 (never 403) on User A's resources
    assert (
        await client.get(f"/v1/chats/{chat_ids[0]}", headers={"Authorization": f"Bearer {tok_b}"})
    ).status_code == 404
    assert (
        await client.patch(
            f"/v1/chats/{chat_ids[0]}",
            json={"title": "hijack"},
            headers={"Authorization": f"Bearer {tok_b}"},
        )
    ).status_code == 404
    assert (
        await client.delete(f"/v1/tokens/{t_a_id}", headers={"Authorization": f"Bearer {tok_b}"})
    ).status_code == 404
    list_b = await client.get("/v1/chats", headers={"Authorization": f"Bearer {tok_b}"})
    assert list_b.json()["items"] == []

    # Archive chat -> hidden from default list, 409 on new run check
    arch = await client.patch(
        f"/v1/chats/{chat_ids[0]}",
        json={"status": "archived"},
        headers={"Authorization": f"Bearer {tok_a}"},
    )
    assert arch.status_code == 200
    assert arch.json()["status"] == "archived"

    me_a = await client.get("/v1/me", headers={"Authorization": f"Bearer {tok_a}"})
    user_a_id = uuid.UUID(me_a.json()["id"])
    async with app.state.wk.pools.app_pool.connection() as conn:
        with pytest.raises(Exception) as exc_info:
            await chats_repo.ensure_chat_active_for_run(
                conn,
                UserContext(user_id=user_a_id),
                uuid.UUID(chat_ids[0]),
            )
        assert getattr(exc_info.value, "http_status", None) == 409
        assert getattr(exc_info.value, "code", None) == "chat_archived"


@pytest.mark.integration
async def test_healthz_readyz_and_csp_headers(
    api_env: tuple[Any, httpx.AsyncClient, Settings],
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    app, client, _ = api_env

    hz = await client.get("/healthz")
    assert hz.status_code == 200
    assert hz.json() == {"status": "ok"}
    assert "content-security-policy" in hz.headers
    assert hz.headers["x-content-type-options"] == "nosniff"
    assert hz.headers["referrer-policy"] == "strict-origin-when-cross-origin"

    rz = await client.get("/readyz")
    assert rz.status_code == 200
    assert rz.json() == {
        "status": "ready",
        "db": "ok",
        "schema": "ok",
        "listen": "ok",
        "spend_capped": False,
    }

    # spend_capped=true still returns 200
    db_conn.execute("UPDATE service_flags SET value = 'true'::jsonb WHERE key = 'spend_capped'")
    rz_cap = await client.get("/readyz")
    assert rz_cap.status_code == 200
    assert rz_cap.json()["spend_capped"] is True

    # Failed listen check returns 503
    app.state.wk.listen_health_check = lambda: False
    rz_down = await client.get("/readyz")
    assert rz_down.status_code == 503
    assert rz_down.json()["listen"] == "error"

    # /v1/* responses set Cache-Control: no-store
    unauth = await client.get("/v1/me")
    assert unauth.status_code == 401
    assert unauth.headers["cache-control"] == "no-store"


@pytest.mark.integration
async def test_verification_disabled_registers_active_user(
    test_db_url: str, db_conn: psycopg.Connection[dict[str, object]]
) -> None:
    settings = _make_settings(test_db_url, captcha_enabled=False, email_verification=False)
    app = create_app(settings)
    creds = {"email": "noverify@example.com", "password": "valid-password-12345"}
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
            reg = await client.post("/v1/auth/register", json=creds)
            assert reg.status_code == 202, reg.text
            login = await client.post("/v1/auth/login", json=creds)
            assert login.status_code == 200, login.text
            token = login.json()["access_token"]
            # Verified-only endpoint works straight away.
            made = await client.post(
                "/v1/tokens",
                json={"name": "cli", "scopes": ["runs:read"]},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert made.status_code == 201, made.text

    user = db_conn.execute("SELECT status, email_verified_at FROM users").fetchone()
    # Never recorded as verified, so re-enabling the flag gates this account again.
    assert user == {"status": "active", "email_verified_at": None}
    assert db_conn.execute("SELECT count(*) AS n FROM outbound_emails").fetchone() == {"n": 0}


@pytest.mark.integration
async def test_refresh_needs_csrf_header_and_a_live_session(
    api_env: tuple[Any, httpx.AsyncClient, Settings],
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    app, client, settings = api_env
    _, cookie = await _register_and_verify(app, client, settings, "session@example.com")
    cookies = {"wk_refresh": cookie}

    # Right origin, header missing: exactly what a cross-site form post could look like.
    no_header = await client.post(
        "/v1/auth/refresh", headers={"Origin": BASE_URL}, cookies=cookies
    )
    assert no_header.status_code == 403
    assert no_header.json()["error"]["code"] == "csrf_check_failed"

    db_conn.execute("UPDATE auth_sessions SET idle_expires_at = now() - interval '1 second'")
    expired = await client.post("/v1/auth/refresh", headers=CSRF_HEADERS, cookies=cookies)
    assert expired.status_code == 401
    assert expired.json()["error"]["code"] == "token_expired"


@pytest.mark.integration
async def test_mailed_links_expire_and_work_once(
    api_env: tuple[Any, httpx.AsyncClient, Settings],
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    app, client, settings = api_env
    email = "links@example.com"
    captcha = {"turnstile_token": "valid-turnstile"}
    reg = await client.post(
        "/v1/auth/register", json={"email": email, "password": "old-password-12345", **captcha}
    )
    assert reg.status_code == 202
    await _flush_emails(app, settings)
    token = _extract_token_param(await _latest_mailpit_text(email))

    db_conn.execute("UPDATE email_verifications SET expires_at = now() - interval '1 second'")
    stale = await client.post("/v1/auth/verify", json={"token": token})
    assert stale.status_code == 400
    db_conn.execute("UPDATE email_verifications SET expires_at = now() + interval '1 hour'")
    assert (await client.post("/v1/auth/verify", json={"token": token})).status_code == 200

    asked = await client.post(
        "/v1/auth/password-reset/request", json={"email": email, **captcha}
    )
    assert asked.status_code == 202
    await _flush_emails(app, settings)
    reset = _extract_token_param(await _latest_mailpit_text(email))

    async def confirm(password: str) -> int:
        r = await client.post(
            "/v1/auth/password-reset/confirm", json={"token": reset, "new_password": password}
        )
        return r.status_code

    db_conn.execute("UPDATE password_resets SET expires_at = now() - interval '1 second'")
    assert await confirm("stale-password-12345") == 400
    db_conn.execute("UPDATE password_resets SET expires_at = now() + interval '1 hour'")
    assert await confirm("new-password-12345") == 200
    assert await confirm("second-password-12345") == 400

    async def login(password: str) -> int:
        r = await client.post("/v1/auth/login", json={"email": email, "password": password})
        return r.status_code

    assert await login("new-password-12345") == 200
    assert await login("old-password-12345") == 401
    assert await login("second-password-12345") == 401
