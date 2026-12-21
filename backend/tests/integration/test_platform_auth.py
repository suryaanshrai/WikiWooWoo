"""Sessions, password resets, and what an anonymous caller can make the server do (SEC-1)."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from tests.integration.test_guards import Env, env  # noqa: F401
from wikiwoowoo.api.routes import auth as auth_routes
from wikiwoowoo.api.routes import me as me_routes
from wikiwoowoo.auth.tokens import sha256_bytes
from wikiwoowoo.db.repos import sessions as sessions_repo
from wikiwoowoo.db.repos import users as users_repo

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PASSWORD = "SecurePassphrase123!"  # noqa: S105 - the one _seed_verified_user sets


async def test_session_refreshed_during_a_password_reset_does_not_survive(env: Env) -> None:  # noqa: F811
    """The reset cannot see the row a refresh is inserting, so only the old one is revoked."""
    ctx, _ = await env.user("race")
    old, new = uuid.uuid4().bytes, uuid.uuid4().bytes
    async with env.pool.connection() as conn:
        await sessions_repo.create_auth_session(conn, user_id=ctx.user_id, refresh_hash=old)
        first = await sessions_repo.rotate_auth_session(
            conn, old_refresh_hash=old, new_refresh_hash=new
        )
        assert first.session is not None
        await conn.execute(
            "UPDATE auth_sessions SET revoked_at = now() WHERE refresh_hash = %s", (old,)
        )
        await conn.commit()
        res = await sessions_repo.rotate_auth_session(
            conn, old_refresh_hash=new, new_refresh_hash=uuid.uuid4().bytes
        )
        await conn.commit()
    assert res.session is None
    assert res.error is not None and res.error.code == "token_revoked"


async def _reset_token(env: Env, user_id: uuid.UUID, raw: str) -> None:  # noqa: F811
    async with env.pool.connection() as conn:
        await users_repo.create_password_reset(
            conn, user_id=user_id, token_hash=sha256_bytes(raw), ttl_hours=1
        )
        await conn.commit()


async def test_changing_the_password_ends_every_other_reset_link(env: Env) -> None:  # noqa: F811
    ctx, hdr = await env.user("links")
    url = "/v1/auth/password-reset/confirm"
    for raw in ("a" * 43, "b" * 43, "c" * 43):
        await _reset_token(env, ctx.user_id, raw)

    async def confirm(raw: str) -> int:
        body = {"token": raw, "new_password": "Another-Passphrase-9!"}
        return (await env.client.post(url, json=body)).status_code

    assert await confirm("a" * 43) == 200
    assert await confirm("b" * 43) == 400

    await _reset_token(env, ctx.user_id, "d" * 43)
    changed = await env.client.post(
        "/v1/me/password",
        headers=hdr,
        json={"current_password": "Another-Passphrase-9!", "new_password": "Third-Passphrase-9!"},
    )
    assert changed.status_code == 204, changed.text
    assert await confirm("d" * 43) == 400


async def test_invalid_reset_token_costs_no_password_hash(
    env: Env, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    def never(_: str) -> str:
        raise AssertionError("hashed for an invalid token")

    monkeypatch.setattr(auth_routes, "hash_password", never)
    resp = await env.client.post(
        "/v1/auth/password-reset/confirm",
        json={"token": "x" * 43, "new_password": "Another-Passphrase-9!"},
    )
    assert resp.status_code == 400


async def test_no_database_connection_is_held_during_the_captcha_call(
    env: Env, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    held: list[int] = []

    async def slow_captcha(*_: Any, **__: Any) -> None:
        stats = env.pool.get_stats()
        held.append(stats["pool_size"] - stats["pool_available"])

    monkeypatch.setattr(env.app.state.wk.turnstile, "verify", slow_captcha)
    reg = {"email": "new@example.com", "password": PASSWORD, "turnstile_token": "t"}
    assert (await env.client.post("/v1/auth/register", json=reg)).status_code == 202
    ask = {"email": "new@example.com", "turnstile_token": "t"}
    assert (await env.client.post("/v1/auth/password-reset/request", json=ask)).status_code == 202
    assert held == [0, 0]


async def test_password_hashing_does_not_block_the_event_loop(
    env: Env, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _, hdr = await env.user("hash")
    await _reset_token(
        env, (await env.one("SELECT id FROM users"))["id"], "r" * 43
    )
    threads: list[tuple[str, threading.Thread]] = []
    for module, name in (
        (auth_routes, "hash_password"),
        (auth_routes, "verify_password_constant_time"),
        (me_routes, "hash_password"),
        (me_routes, "verify_password"),
    ):
        real = getattr(module, name)

        def spy(*args: Any, _real: Any = real, _name: str = name) -> Any:
            threads.append((_name, threading.current_thread()))
            return _real(*args)

        monkeypatch.setattr(module, name, spy)

    c = env.client
    creds = {"email": "hash@example.com", "password": PASSWORD}
    assert (await c.post("/v1/auth/login", json=creds)).status_code == 200
    reg = {"email": "h2@example.com", "password": PASSWORD, "turnstile_token": "t"}
    assert (await c.post("/v1/auth/register", json=reg)).status_code == 202
    change = {"current_password": PASSWORD, "new_password": "Another-Passphrase-9!"}
    assert (await c.post("/v1/me/password", headers=hdr, json=change)).status_code == 204
    await _reset_token(
        env, (await env.one("SELECT id FROM users ORDER BY id LIMIT 1"))["id"], "s" * 43
    )
    confirm = {"token": "s" * 43, "new_password": "Fourth-Passphrase-9!"}
    resp = await c.post("/v1/auth/password-reset/confirm", json=confirm)
    assert resp.status_code == 200
    assert len(threads) == 5
    assert [n for n, t in threads if t is threading.main_thread()] == []


async def test_revocation_cache_loads_only_what_can_still_matter(env: Env) -> None:  # noqa: F811
    """Access tokens live ten minutes; families revoked long ago need no memory."""
    ctx, _ = await env.user("cache")
    now = datetime.now(UTC)
    fams: list[uuid.UUID] = []
    async with env.pool.connection() as conn:
        for revoked in (now - timedelta(minutes=5), now - timedelta(days=3)):
            s = await sessions_repo.create_auth_session(
                conn, user_id=ctx.user_id, refresh_hash=uuid.uuid4().bytes
            )
            await conn.execute(
                "UPDATE auth_sessions SET revoked_at = %s WHERE id = %s", (revoked, s["id"])
            )
            fams.append(s["family_id"])
        families, _, _ = await sessions_repo.load_revocation_state(conn)
        await conn.commit()
    assert families == {fams[0]}


@pytest.mark.parametrize("mode", ["invite_only", "domain_allowlist", "closed"])
async def test_a_restricted_registration_mode_is_never_open(env: Env, mode: str) -> None:  # noqa: F811
    """Invites and domain lists are not built yet, so these modes must refuse, not let all in."""
    reg = {"email": "x@example.com", "password": PASSWORD, "turnstile_token": "t"}
    settings = env.app.state.wk.settings
    env.app.state.wk.settings = settings.model_copy(update={"REGISTRATION_MODE": mode})
    resp = await env.client.post("/v1/auth/register", json=reg)
    assert (resp.status_code, resp.json()["error"]["code"]) == (403, "registration_closed")

    env.app.state.wk.settings = settings
    await env.execute(
        "INSERT INTO service_flags (key, value, updated_at) VALUES ('registration_mode',"
        " to_jsonb(%s::text), now()) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        mode,
    )
    try:
        assert (await env.client.post("/v1/auth/register", json=reg)).status_code == 403
    finally:
        await env.execute(
            "UPDATE service_flags SET value = '\"open\"' WHERE key = 'registration_mode'"
        )
