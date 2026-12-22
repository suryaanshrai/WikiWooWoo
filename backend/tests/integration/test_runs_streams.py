"""Live streams: replay, wake-up, slots, and access that ends with the token."""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import httpx
import pytest

from tests.integration.helpers import (
    Env,
    auth_headers,
    make_settings,
    open_stream,
    reset_tables,
    seed_verified_user,
)
from wikiwoowoo.api.app import create_app
from wikiwoowoo.api.routes import streams
from wikiwoowoo.api.selftest import sign_selftest_header
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import run_endings, run_queue, run_submission

pytestmark = pytest.mark.integration


async def test_streams_replay_missed_events_and_are_capped_per_user(test_db_url: str) -> None:
    settings = make_settings(test_db_url)
    app = create_app(settings)
    app.state.selftest_tick_seconds = 0.05

    async with app.router.lifespan_context(app):
        pool = app.state.wk.pools.app_pool
        await reset_tables(pool)
        async with pool.connection() as conn:
            _, ctx = await seed_verified_user(conn, email="sse@example.com")
            sub, _ = await run_submission.submit_run(
                conn,
                ctx,
                request_id="sse-1",
                question="What is Earth?",
                mode="fast",
                interactive=False,
                chat_id=None,
                preset_id="fast-p6-v1",
                models={},
                embedding_model="openai:text-embedding-3-small",
                cost_cap_usd=Decimal("0.50"),
                default_daily_quota=20,
                global_daily_cap_usd=Decimal("50.00"),
            )
            run_id: uuid.UUID = sub["run_id"]
            await run_queue.admit_next_run(
                conn, worker_id="w-sse", global_max_active_runs=10, per_user_max_active_runs=2
            )
            await events_repo.append_event(
                conn,
                run_id,
                event_key="stage:searching:1",
                event_type="stage.started",
                visibility="headline",
                phase="searching",
                headline="Searching Wikipedia",
                payload={"phase": "searching"},
            )
            await run_endings.complete_run(
                conn,
                run_id=run_id,
                end_reason="answered",
                answer_payload={
                    "sections": [],
                    "citations": [],
                    "gaps": [],
                    "summary": "Earth is a planet.",
                },
                worker_id="w-sse",
            )
            await conn.commit()

        hdr = auth_headers(app, ctx)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Invalid Last-Event-ID -> 400
            r_bad = await client.get(
                f"/v1/runs/{run_id}/events",
                headers={**hdr, "Last-Event-ID": "not-an-int"},
            )
            assert r_bad.status_code == 400

            # Replay with Last-Event-ID: 2 closes cleanly after terminal run.finished
            r_sse = await client.get(
                f"/v1/runs/{run_id}/events",
                headers={**hdr, "Last-Event-ID": "2"},
            )
            assert r_sse.status_code == 200
            assert "text/event-stream" in r_sse.headers["content-type"]
            assert r_sse.headers["cache-control"] == "no-cache, no-transform"
            assert r_sse.headers["x-accel-buffering"] == "no"
            body = r_sse.text
            assert body.startswith("retry: 3000\n\n")
            assert "event: stage.started" in body
            assert "event: answer.ready" in body
            assert "event: run.finished" in body
            assert "event: run.queued" not in body

            # 6-stream cap -> 7th gets 429 too_many_streams
            hub = app.state.wk.event_hub
            for _ in range(6):
                hub.acquire_stream(ctx.user_id, stream_type="run")
            try:
                r_cap = await client.get("/v1/stream", headers=hdr)
                assert r_cap.status_code == 429
                assert r_cap.json()["error"]["code"] == "too_many_streams"
            finally:
                for _ in range(6):
                    hub.release_stream(ctx.user_id, stream_type="run")

            # Selftest rejects missing/invalid HMAC with 404
            assert (await client.get("/v1/_selftest/stream")).status_code == 404
            assert (
                await client.get(
                    "/v1/_selftest/stream",
                    headers={"X-WK-Selftest": "1.bad.sig"},
                )
            ).status_code == 404

            # Valid HMAC emits 3 ticks
            sig = sign_selftest_header(settings.secrets.selftest_key.get_secret_value())  # type: ignore[union-attr]
            r_st = await client.get("/v1/_selftest/stream", headers={"X-WK-Selftest": sig})
            assert r_st.status_code == 200
            assert r_st.text.count("event: selftest.tick") == 3


async def test_run_stream_is_woken_by_new_events(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(streams, "RUN_POLL_FALLBACK_SECONDS", 60.0)  # no polling: notify only
    ctx, hdr = await env.user("live")
    run = await env.run(ctx)
    task = await open_stream(env, f"/v1/runs/{run}/events", hdr)
    assert await env.complete(run)
    body = (await asyncio.wait_for(task, 5)).text
    assert "event: answer.ready" in body and "event: run.finished" in body


async def test_run_finishing_between_reads_still_sends_the_final_event(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, hdr = await env.user("race")
    run = await env.run(ctx)
    real = events_repo.list_events_for_run
    finished = False

    async def finish_right_after_read(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        nonlocal finished
        rows = await real(*args, **kwargs)
        if not finished:
            finished = True
            assert await env.complete(run)
        return rows

    monkeypatch.setattr(events_repo, "list_events_for_run", finish_right_after_read)
    resp = await asyncio.wait_for(env.client.get(f"/v1/runs/{run}/events", headers=hdr), 10)
    assert "event: run.finished" in resp.text


async def test_streams_close_when_the_token_expires(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _ = await env.user("exp")
    run = await env.run(ctx)
    monkeypatch.setattr(streams, "TOKEN_EXPIRY_GRACE_SECONDS", 598.0)  # 600 s token: 2 s left
    hdr = auth_headers(env.app, ctx)
    run_task = await open_stream(env, f"/v1/runs/{run}/events", hdr)
    user_task = await open_stream(env, "/v1/stream", hdr)
    # A signal sent while the user stream is open must arrive on it.
    assert await env.complete(run, worker_id="someone-else") is False
    async with env.pool.connection() as conn:
        await events_repo.notify_user_signal(
            conn, ctx.user_id, "run.status_changed", {"run_id": str(run), "status": "running"}
        )
        await conn.commit()
    run_body = (await asyncio.wait_for(run_task, 8)).text
    user_body = (await asyncio.wait_for(user_task, 8)).text
    assert '"reason":"token_expiring"' in run_body
    assert "event: hello" in user_body
    assert "event: run.status_changed" in user_body
    assert '"reason":"token_expiring"' in user_body


async def test_run_stream_closes_when_the_session_is_revoked(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(streams, "REVOCATION_RECHECK_SECONDS", 0.0)
    ctx, hdr = await env.user("rev")
    run = await env.run(ctx)
    task = await open_stream(env, f"/v1/runs/{run}/events", hdr)
    assert ctx.session_id is not None
    env.app.state.wk.revocation_cache.mark_family_revoked(ctx.session_id)
    async with env.pool.connection() as conn:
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
        await conn.commit()
    assert '"reason":"session_revoked"' in (await asyncio.wait_for(task, 8)).text


async def test_client_gone_before_the_first_byte_gives_its_slot_back(
    env: Env, monkeypatch: pytest.MonkeyPatch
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


async def _personal_token(env: Env, hdr: dict[str, str]) -> tuple[uuid.UUID, dict[str, str]]:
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
    env: Env, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    monkeypatch.setattr(streams, "REVOCATION_RECHECK_SECONDS", 0.0)
    ctx, session_hdr = await env.user("pat")
    run = await env.run(ctx)
    token_id, hdr = await _personal_token(env, session_hdr)
    tasks: list[asyncio.Task[httpx.Response]] = [
        await open_stream(env, f"/v1/runs/{run}/events", hdr),
        await open_stream(env, "/v1/stream", hdr),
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
