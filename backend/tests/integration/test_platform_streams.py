"""Live streams: slots are always given back and access ends with the token (FR-5, SEC-1)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx
import pytest

from tests.integration.test_guards import Env, _open_stream, env  # noqa: F401
from wikiwoowoo.api.routes import streams
from wikiwoowoo.db.repos import events as events_repo

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_client_gone_before_the_first_byte_gives_its_slot_back(
    env: Env, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    ctx, hdr = await env.user("gone")
    run = await env.run(ctx)

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    acquired: list[str] = []
    real = env.hub.acquire_stream

    def acquire(user_id: uuid.UUID, *, stream_type: str) -> None:
        acquired.append(stream_type)
        real(user_id, stream_type=stream_type)

    monkeypatch.setattr(env.hub, "acquire_stream", acquire)

    async def send(_: Any) -> None:
        return None

    for path in ("/v1/stream", f"/v1/runs/{run}/events"):
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"authorization", hdr["Authorization"].encode()), (b"host", b"t")],
            "client": ("127.0.0.1", 1),
            "server": ("t", 80),
        }
        async with asyncio.timeout(5):
            await env.app(scope, receive, send)
        assert env.hub.active_stream_count(ctx.user_id) == 0, path
    assert acquired == ["user", "run"]
    assert not env.hub._run_subs and not env.hub._user_subs


async def _personal_token(env: Env, hdr: dict[str, str]) -> tuple[uuid.UUID, dict[str, str]]:  # noqa: F811
    resp = await env.client.post(
        "/v1/tokens",
        headers=hdr,
        json={"name": "cli", "scopes": ["runs:read", "stream"]},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    return uuid.UUID(body["id"]), {"Authorization": f"Bearer {body['token']}"}


@pytest.mark.parametrize("how", ["revoked", "expired"])
async def test_streams_close_when_a_personal_token_ends(
    env: Env, monkeypatch: pytest.MonkeyPatch, how: str  # noqa: F811
) -> None:
    monkeypatch.setattr(streams, "REVOCATION_RECHECK_SECONDS", 0.0)
    ctx, session_hdr = await env.user("pat")
    run = await env.run(ctx)
    token_id, hdr = await _personal_token(env, session_hdr)
    tasks: list[asyncio.Task[httpx.Response]] = [
        await _open_stream(env, f"/v1/runs/{run}/events", hdr),
        await _open_stream(env, "/v1/stream", hdr),
    ]
    assert not any(t.done() for t in tasks), "a valid token keeps its streams"
    if how == "revoked":
        gone = await env.client.delete(f"/v1/tokens/{token_id}", headers=session_hdr)
        assert gone.status_code == 204
    else:
        await env.execute("UPDATE personal_tokens SET expires_at = now() WHERE id = %s", token_id)
    async with env.pool.connection() as conn:  # wake both streams
        await events_repo.append_event(
            conn,
            run,
            event_key="stage:searching:1",
            event_type="stage.started",
            visibility="headline",
            phase="searching",
            headline="Searching Wikipedia",
            payload={},
        )
        await events_repo.notify_user_signal(conn, ctx.user_id, "run.status_changed", {})
        await conn.commit()
    for task in tasks:
        assert '"reason":"session_revoked"' in (await asyncio.wait_for(task, 8)).text
