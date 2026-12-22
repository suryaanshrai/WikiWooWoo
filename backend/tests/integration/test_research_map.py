"""The research map: its content, its size limit and that it shows only the user's own research."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from tests.integration.helpers import ANSWER, Env
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.repos import research_map, run_endings, run_metadata

pytestmark = pytest.mark.integration


def _citation(number: int, page_id: int, title: str) -> dict[str, Any]:
    url = f"https://en.wikipedia.org/wiki/{title}"
    return {
        "citation_no": number,
        "page_id": page_id,
        "rev_id": page_id * 10,
        "title": title,
        "url": f"{url}#History",
        "permalink": url,
        "section_path": ["History"],
        "passage_text": "A passage.",
        "evidence_label": f"E{number}",
    }


def _claim(
    number: int, text: str, citation_nos: list[int], *, is_key: bool = True
) -> dict[str, Any]:
    return {
        "claim_no": number,
        "sub_question_id": None,
        "text": text,
        "is_key": is_key,
        "support": None,
        "citation_nos": citation_nos,
    }


async def _finish(
    env: Env,
    run_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    citations: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    topics: list[str],
) -> None:
    async with env.pool.connection() as conn:
        assert await run_endings.complete_run(
            conn,
            run_id=run_id,
            end_reason="answered",
            answer_payload=ANSWER,
            citations=citations,
            claims=claims,
            worker_id="w1",
        )
        await run_metadata.save_topics(conn, run_id=run_id, user_id=user_id, topics=topics)
        await conn.commit()


async def _chat_of(env: Env, run_id: uuid.UUID) -> str:
    return str((await env.one("SELECT chat_id FROM runs WHERE id = %s", run_id))["chat_id"])


async def test_map_links_questions_to_articles_topics_and_key_claims(env: Env) -> None:
    ctx, headers = await env.user("map")
    mars = await env.run(ctx)
    await _finish(
        env,
        mars,
        ctx.user_id,
        citations=[_citation(1, 7, "Mars"), _citation(2, 7, "Mars"), _citation(3, 8, "Orbit")],
        claims=[
            _claim(1, "Mars is red.", [1, 2]),
            _claim(2, "A detail.", [3], is_key=False),
            _claim(3, "Mars has an orbit.", [1, 3]),
        ],
        topics=["Planets"],
    )
    venus = await env.run(ctx)
    await _finish(
        env,
        venus,
        ctx.user_id,
        citations=[_citation(1, 8, "Orbit")],
        claims=[],
        topics=["planets"],
    )
    unfinished = await env.run(ctx, admit_as=None)

    everything = (await env.client.get("/v1/map", headers=headers)).json()
    assert everything["chat_title"] is None
    assert everything["total_questions"] == 2
    assert [q["run_id"] for q in everything["questions"]] == [str(venus), str(mars)]
    assert everything["articles"] == [
        {"page_id": 7, "title": "Mars", "url": "https://en.wikipedia.org/wiki/Mars"},
        {"page_id": 8, "title": "Orbit", "url": "https://en.wikipedia.org/wiki/Orbit"},
    ]
    assert [t["label"] for t in everything["topics"]] == ["Planets"]
    newest, oldest = everything["questions"]
    assert newest["topic_ids"] == oldest["topic_ids"] == [everything["topics"][0]["id"]]
    assert oldest["summary"] == "Done."
    assert oldest["page_ids"] == [7, 8]
    assert oldest["claims"] == [
        {"text": "Mars is red.", "page_ids": [7]},
        {"text": "Mars has an orbit.", "page_ids": [7, 8]},
    ]

    chat_id = await _chat_of(env, venus)
    one_chat = (await env.client.get(f"/v1/map?chat_id={chat_id}", headers=headers)).json()
    assert one_chat["chat_title"]
    assert [q["run_id"] for q in one_chat["questions"]] == [str(venus)]
    assert [a["title"] for a in one_chat["articles"]] == ["Orbit"]

    empty_chat = await _chat_of(env, unfinished)
    empty = (await env.client.get(f"/v1/map?chat_id={empty_chat}", headers=headers)).json()
    assert empty["questions"] == empty["articles"] == empty["topics"] == []
    assert empty["total_questions"] == 0


async def test_map_shows_only_the_users_own_research(env: Env) -> None:
    owner, owner_headers = await env.user("map-owner")
    _, other_headers = await env.user("map-other")
    run_id = await env.run(owner)
    await _finish(
        env,
        run_id,
        owner.user_id,
        citations=[_citation(1, 7, "Mars")],
        claims=[],
        topics=["Planets"],
    )
    url = f"/v1/map?chat_id={await _chat_of(env, run_id)}"

    assert (await env.client.get(url, headers=owner_headers)).status_code == 200
    assert (await env.client.get(url, headers=other_headers)).status_code == 404
    missing = await env.client.get(f"/v1/map?chat_id={new_uuid7()}", headers=owner_headers)
    assert missing.status_code == 404
    assert (await env.client.get("/v1/map", headers=other_headers)).json()["questions"] == []
    assert (await env.client.get("/v1/map")).status_code == 401


async def test_map_keeps_the_newest_questions_and_reports_the_total(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(research_map, "MAX_QUESTIONS", 2)
    ctx, headers = await env.user("map-many")
    run_ids = []
    for page_id in (1, 2, 3):
        run_id = await env.run(ctx)
        await _finish(
            env,
            run_id,
            ctx.user_id,
            citations=[_citation(1, page_id, f"Page_{page_id}")],
            claims=[],
            topics=[],
        )
        run_ids.append(str(run_id))

    body = (await env.client.get("/v1/map", headers=headers)).json()
    assert body["total_questions"] == 3
    assert [q["run_id"] for q in body["questions"]] == [run_ids[2], run_ids[1]]
    assert [a["title"] for a in body["articles"]] == ["Page_2", "Page_3"]
