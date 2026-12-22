"""The research map: its content, its size limit and that it shows only the user's own research."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from pgvector import HalfVector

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
    assert [(q["run_id"], q["number"]) for q in body["questions"]] == [
        (run_ids[2], 3),
        (run_ids[1], 2),
    ]
    assert [a["title"] for a in body["articles"]] == ["Page_2", "Page_3"]


async def _store_passage(env: Env, run_id: uuid.UUID, page_id: int, vector: list[float]) -> None:
    """Give the run a passage "E1" of this article with a known vector."""
    async with env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO articles (page_id, title, canonical_url, status) "
            "VALUES (%s, %s, %s, 'ready')",
            (page_id, f"Page {page_id}", f"https://en.wikipedia.org/wiki/Page_{page_id}"),
        )
        cur = await conn.execute(
            """
            INSERT INTO sections (page_id, rev_id, ordinal, level, path, anchor_verified)
            VALUES (%s, 1, 0, 1, '{Lead}', false) RETURNING id
            """,
            (page_id,),
        )
        section = await cur.fetchone()
        assert section is not None
        cur = await conn.execute(
            """
            INSERT INTO chunks (page_id, rev_id, section_id, ordinal, context_prefix, text,
                                token_count, embedding, expires_at)
            VALUES (%s, 1, %s, 0, '', 'A passage.', 3, %s, now()) RETURNING id
            """,
            (page_id, section["id"], HalfVector(vector + [0.0] * (1536 - len(vector)))),
        )
        chunk = await cur.fetchone()
        assert chunk is not None
        await conn.execute(
            """
            INSERT INTO run_evidence (run_id, label, chunk_id, page_id, rev_id, title, url,
                                      section_path, text)
            VALUES (%s, 'E1', %s, %s, 1, 'Page', '', '{}', 'A passage.')
            """,
            (run_id, chunk["id"], page_id),
        )
        await conn.commit()


async def test_map_relates_and_groups_answers_with_similar_content(env: Env) -> None:
    ctx, headers = await env.user("map-related")
    runs = []
    # The first two point in nearly the same direction (cosine 0.8), the third in another one.
    for page_id, vector in ((1, [1.0, 0.0]), (2, [0.8, 0.6]), (3, [0.0, 0.0, 1.0])):
        run_id = await env.run(ctx)
        await _store_passage(env, run_id, page_id, vector)
        await _finish(
            env,
            run_id,
            ctx.user_id,
            citations=[_citation(1, page_id, f"Page_{page_id}")],
            claims=[],
            topics=["Planets", f"Only {page_id}"],
        )
        runs.append(str(run_id))
    await env.execute("DELETE FROM articles")  # The relations must outlive the articles.

    body = (await env.client.get("/v1/map", headers=headers)).json()
    assert body["relations"] == body["similar"] == [{"run_ids": runs[:2], "score": 0.8}]
    assert body["groups"] == [{"label": "Planets", "run_ids": runs[:2]}]


async def test_a_common_article_is_no_extra_relation(env: Env) -> None:
    first, second, third = (new_uuid7() for _ in range(3))
    questions = {first: {"page_ids": [1]}, second: {"page_ids": [1, 2]}, third: {"page_ids": [3]}}
    scores = {(first, second): 0.9, (second, third): 0.7, (first, third): 0.5}
    assert research_map._strongest_relations(scores, questions) == [
        {"run_ids": (second, third), "score": 0.7}
    ]


async def test_a_group_is_named_after_what_most_of_its_questions_share(env: Env) -> None:
    first, second, third = (new_uuid7() for _ in range(3))
    inventor, piano = new_uuid7(), new_uuid7()
    questions = {
        first: {"topic_ids": [inventor], "page_ids": [1]},
        second: {"topic_ids": [inventor, piano], "page_ids": [1]},
        third: {"topic_ids": [piano], "page_ids": [2, 1]},
    }
    topics = {inventor: {"label": "Cristofori"}, piano: {"label": "Pianos"}}
    articles = {1: {"title": "Piano"}, 2: {"title": "Guitar"}}

    def label(*group: uuid.UUID) -> str:
        return research_map._group_label(list(group), questions, articles, topics)

    assert label(first, second, third) == "Piano"
    assert label(first, second) == "Cristofori"
