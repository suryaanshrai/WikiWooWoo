"""Submitting, reading and clarifying runs over the API."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import schemathesis

from tests.integration.helpers import (
    Env,
    auth_headers,
    make_settings,
    reset_tables,
    seed_verified_user,
)
from wikiwoowoo.api.app import create_app
from wikiwoowoo.db.repos import run_queue

pytestmark = pytest.mark.integration


async def test_repeated_submit_makes_one_run_and_limits_are_enforced(test_db_url: str) -> None:
    settings = make_settings(test_db_url, SUBMIT_PER_MIN=100, USER_DAILY_RUN_QUOTA=2)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        pool = app.state.wk.pools.app_pool
        await reset_tables(pool)
        async with pool.connection() as conn:
            _, ctx_a = await seed_verified_user(conn, email="a-m4@example.com", daily_quota=2)
            _, ctx_b = await seed_verified_user(conn, email="b-m4@example.com")
            _, ctx_u = await seed_verified_user(
                conn, email="unv-m4@example.com", status="unverified"
            )
            await conn.commit()

        hdr_a = auth_headers(app, ctx_a)
        hdr_b = auth_headers(app, ctx_b)
        hdr_u = auth_headers(app, ctx_u)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_unv = await client.post(
                "/v1/runs",
                headers=hdr_u,
                json={"request_id": "req-unv", "question": "What is Mars?"},
            )
            assert r_unv.status_code == 403
            assert r_unv.json()["error"]["code"] == "email_unverified"

            # Twenty equal requests at once: one makes the run, the others get it back.
            body = {
                "request_id": "req-dup-20x",
                "question": "Compare Apple Inc. and Microsoft founding dates.",
                "mode": "fast",
                "interactive": True,
            }
            responses = await asyncio.gather(
                *[client.post("/v1/runs", headers=hdr_a, json=body) for _ in range(20)]
            )
            statuses = [r.status_code for r in responses]
            assert statuses.count(201) == 1
            assert statuses.count(200) == 19
            run_ids = {r.json()["run_id"] for r in responses}
            assert len(run_ids) == 1
            run_id = next(iter(run_ids))
            chat_id = responses[0].json()["chat_id"]

            # Same id, other question.
            r_conf = await client.post(
                "/v1/runs",
                headers=hdr_a,
                json={**body, "question": "Different question text entirely."},
            )
            assert r_conf.status_code == 409
            assert r_conf.json()["error"]["code"] == "request_id_conflict"

            # Another user must not learn that the run exists.
            r_foreign = await client.get(f"/v1/runs/{run_id}", headers=hdr_b)
            assert r_foreign.status_code == 404

            # The daily quota is two.
            r2 = await client.post(
                "/v1/runs",
                headers=hdr_a,
                json={"request_id": "req-2", "question": "What is Jupiter?", "chat_id": chat_id},
            )
            assert r2.status_code == 201
            r3 = await client.post(
                "/v1/runs",
                headers=hdr_a,
                json={"request_id": "req-3", "question": "What is Saturn?"},
            )
            assert r3.status_code == 429
            assert r3.json()["error"]["code"] == "daily_quota_exceeded"
            assert int(r3.headers["Retry-After"]) >= 1

            r_arch = await client.patch(
                f"/v1/chats/{chat_id}", headers=hdr_a, json={"status": "archived"}
            )
            assert r_arch.status_code == 200
            r_on_arch = await client.post(
                "/v1/runs",
                headers=hdr_b,
                json={"request_id": "req-arch", "question": "Check archived.", "chat_id": chat_id},
            )
            assert r_on_arch.status_code == 404

            async with pool.connection() as conn:
                await conn.execute(
                    "UPDATE users SET daily_run_quota = 10 WHERE id = %s", (ctx_a.user_id,)
                )
                await conn.commit()
            r_a_arch = await client.post(
                "/v1/runs",
                headers=hdr_a,
                json={"request_id": "req-a-arch", "question": "On archived.", "chat_id": chat_id},
            )
            assert r_a_arch.status_code == 409
            assert r_a_arch.json()["error"]["code"] == "chat_archived"

            async with pool.connection() as conn:
                await conn.execute(
                    """
                    UPDATE service_flags SET value = 'true'::jsonb, updated_at = now()
                    WHERE key = 'spend_capped'
                    """
                )
                await conn.commit()
            r_cap = await client.post(
                "/v1/runs",
                headers=hdr_b,
                json={"request_id": "req-cap", "question": "Should get 503."},
            )
            assert r_cap.status_code == 503
            assert r_cap.json()["error"]["code"] == "service_capacity_reached"


async def test_responses_match_the_openapi_schema(test_db_url: str) -> None:
    settings = make_settings(test_db_url)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        pool = app.state.wk.pools.app_pool
        await reset_tables(pool)
        async with pool.connection() as conn:
            _, ctx = await seed_verified_user(conn, email="schema@example.com")
            await conn.commit()

        hdr = auth_headers(app, ctx)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            schema_resp = await client.get("/openapi.json")
            assert schema_resp.status_code == 200
            raw_schema = schema_resp.json()
            assert "/v1/runs" in raw_schema["paths"]
            assert "/v1/runs/{run_id}/events" in raw_schema["paths"]
            assert "/v1/stream" in raw_schema["paths"]
            assert "/v1/notifications/{notification_id}/ack" in raw_schema["paths"]
            assert "/v1/_selftest/stream" in raw_schema["paths"]

            api_schema = (
                schemathesis.from_dict(raw_schema)
                if hasattr(schemathesis, "from_dict")
                else schemathesis.openapi.from_dict(raw_schema)
            )
            for path, method in (
                ("/healthz", "GET"),
                ("/readyz", "GET"),
                ("/v1/runs", "GET"),
            ):
                op = api_schema[path][method]
                resp = await client.request(method, path, headers=hdr)
                assert resp.status_code == 200
                op.validate_response(resp)

            post_op = api_schema["/v1/runs"]["POST"]
            post_resp = await client.post(
                "/v1/runs",
                headers=hdr,
                json={"request_id": "st-1", "question": "Schemathesis check question?"},
            )
            assert post_resp.status_code == 201
            post_op.validate_response(post_resp)
            parsed = json.loads(post_resp.text)
            assert parsed["stream_url"].endswith("/events")


async def test_other_user_cannot_touch_my_run(env: Env) -> None:
    alice, alice_h = await env.user("alice")
    _, bob_h = await env.user("bob")
    run = await env.run(alice)

    assert (await env.client.get(f"/v1/runs/{run}/events", headers=bob_h)).status_code == 404
    assert (await env.client.post(f"/v1/runs/{run}/cancel", headers=bob_h)).status_code == 404
    assert (await env.client.get("/v1/runs", headers=bob_h)).json()["items"] == []
    flag = await env.one("SELECT cancel_requested_at AS c FROM runs WHERE id = %s", run)
    assert flag["c"] is None

    await env.ask(run)
    url = f"/v1/runs/{run}/clarification"
    assert (await env.client.post(url, headers=bob_h, json={"option_id": "o1"})).status_code == 404
    assert await env.status(run) == "awaiting_clarification"
    assert (
        await env.client.post(url, headers=alice_h, json={"option_id": "o1"})
    ).status_code == 202

    async with env.pool.connection() as conn:
        await run_queue.admit_next_run(conn, worker_id="w1")
        await conn.commit()
    assert await env.complete(run)
    nid = (await env.one("SELECT id FROM notifications WHERE run_id = %s", run))["id"]
    ack = f"/v1/notifications/{nid}/ack"
    assert (await env.client.post(ack, headers=bob_h)).status_code == 404
    row = await env.one("SELECT status FROM notifications WHERE id = %s", nid)
    assert row["status"] == "pending_browser"
    assert (await env.client.post(ack, headers=alice_h)).status_code == 200


async def test_clarification_rejects_unknown_option_and_late_reply(env: Env) -> None:
    ctx, hdr = await env.user("clar")
    run = await env.run(ctx)
    await env.ask(run)
    url = f"/v1/runs/{run}/clarification"

    bad = await env.client.post(url, headers=hdr, json={"option_id": "nope"})
    assert bad.status_code == 422

    await env.execute(
        "UPDATE clarifications SET expires_at = now() - interval '1 second' WHERE run_id = %s", run
    )
    late = await env.client.post(url, headers=hdr, json={"option_id": "o1"})
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "run_expired"
    assert await env.status(run) == "awaiting_clarification"


async def test_request_id_rejects_a_trailing_newline(env: Env) -> None:
    _, hdr = await env.user("newline")
    body = {"request_id": "abc\n", "question": "What is Mars?"}
    resp = await env.client.post("/v1/runs", headers=hdr, json=body)
    assert resp.status_code == 422
    assert (await env.one("SELECT count(*) AS n FROM runs"))["n"] == 0


async def test_long_question_keeps_its_lines_and_gets_a_one_line_title(env: Env) -> None:
    _, hdr = await env.user("long")
    question = "Can you check this text?\n\n" + "a" * 3974
    ok = await env.client.post(
        "/v1/runs", headers=hdr, json={"request_id": "long-1", "question": question}
    )
    assert ok.status_code == 201
    row = await env.one("SELECT r.question, c.title FROM runs r JOIN chats c ON c.id = r.chat_id")
    assert row["question"] == question
    assert row["title"].startswith("Can you check this text? aaa")
    assert len(row["title"]) == 80
    too_long = await env.client.post(
        "/v1/runs", headers=hdr, json={"request_id": "long-2", "question": question + "a"}
    )
    assert too_long.status_code == 422


async def test_articles_linked_at_the_same_time_keep_one_order(env: Env) -> None:
    ctx, hdr = await env.user("order")
    run = await env.run(ctx)
    async with env.pool.connection() as conn:
        for page_id in (9, 3, 7):
            await conn.execute(
                "INSERT INTO run_articles (run_id, page_id, relation, title, url) "
                "VALUES (%s, %s, 'added', 'Title', 'https://en.wikipedia.org/')",
                (run, page_id),
            )
    detail = (await env.client.get(f"/v1/runs/{run}", headers=hdr)).json()
    assert [a["page_id"] for a in detail["articles"]] == [3, 7, 9]
