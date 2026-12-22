"""Does retrieval return the passage that answers the question?"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
import respx

from tests.integration.ingest_helpers import (
    KeywordEmbeddingBackend,
    clean_collection,
    make_vector,
    seed_run,
)
from wikiwoowoo.db.pools import create_app_pool
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.indexing.chunker import chunk_sections
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.retrieval.snapshots import EvidenceSnapshotter, load_run_evidence
from wikiwoowoo.retrieval.strategies import build_retriever
from wikiwoowoo.sources.extractor import extract_parsoid_html
from wikiwoowoo.sources.wikimedia import REST_REVISION_HTML_TMPL, WikimediaClient

pytestmark = pytest.mark.integration


@respx.mock
async def test_neighbour_chunks_are_added_and_links_use_verified_anchors(
    test_db_url: str,
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    clean_collection(db_conn)
    _, _, run_id = seed_run(db_conn, status="running")

    # Build a section with multiple chunks so R4 neighbour expansion finds ordinal-1/+1
    para = " ".join(
        f"Sentence {i} describes solar photovoltaic cell efficiency and silicon wafers."
        for i in range(1, 90)
    )
    html = (
        '<html><head><meta property="mw:pageId" content="8500"/></head>'
        '<body><section data-mw-section-id="1"><h2 id="Silicon_cells">Silicon cells</h2>'
        f"<p>{para}</p></section></body></html>"
    )
    respx.get(REST_REVISION_HTML_TMPL.format(rev_id=9500)).mock(
        return_value=httpx.Response(200, headers={"content-revision-id": "9500"}, text=html)
    )

    pool = create_app_pool(test_db_url, max_size=4)
    await pool.open(wait=True)
    try:
        emb = EmbeddingClient(
            model_id="openai:text-embedding-3-small",
            backend=KeywordEmbeddingBackend(),
        )
        async with httpx.AsyncClient() as http_client:
            wiki = WikimediaClient(
                user_agent_contact="https://example.com; test@example.com",
                http_client=http_client,
            )
            pipe = IngestionPipeline(pool=pool, wikimedia=wiki, embeddings=emb, db_url=test_db_url)
            res = await pipe.ensure_article(
                run_id=run_id,
                page_id=8500,
                rev_id=9500,
                title="Photovoltaics",
                canonical_url="https://en.wikipedia.org/wiki/Photovoltaics",
            )
            assert res.status == "added"
            assert res.chunk_count >= 2

        async with pool.connection() as conn:
            r4_hits = await build_retriever("R4", emb).retrieve(conn, "solar", k=1)
            assert len(r4_hits) >= 2  # Expanded neighbour in same section

            ev = await EvidenceSnapshotter().snapshot(
                conn, run_id=run_id, chunks=r4_hits, query="solar"
            )
            await conn.commit()

        assert ev[0].url == "https://en.wikipedia.org/wiki/Photovoltaics#Silicon_cells"
    finally:
        await pool.close()


# Short excerpts in the shape of the real articles.
ARTICLES = {
    "Marie Curie": {
        "Life and career": "Maria Skłodowska was born in Warsaw, in Congress Poland, on "
        "7 November 1867, the fifth child of two teachers.",
        "Nobel Prizes": "Curie shared the 1903 Nobel Prize in Physics with Pierre Curie and Henri "
        "Becquerel, and won the 1911 Nobel Prize in Chemistry for discovering radium and polonium.",
        "Death": "She died in 1934 at the Sancellemoz sanatorium of aplastic anaemia, probably "
        "caused by long exposure to radiation.",
    },
    "Jupiter": {
        "Moons": "Ganymede, the largest of the moons, is bigger than the planet Mercury.",
        "Exploration": "Pioneer 10 was the first spacecraft to visit the planet, in December 1973.",
        "Magnetosphere": "The magnetic field is about twenty times stronger than that of Earth.",
    },
    "Burj Khalifa": {
        "Height": "The tower is 828 metres tall and was completed in 2010.",
        "Construction": "Excavation work started in January 2004 and took six years to finish.",
        "Reception": "Critics praised the tower, while others questioned the cost of the project.",
    },
}
# As people ask them: each holds a word that the answering passage does not use.
QUESTIONS = [
    ("In which city was Marie Curie born?", "Warsaw"),
    ("Which illness was the cause of Marie Curie's death?", "aplastic anaemia"),
    ("How many Nobel Prizes did Marie Curie receive, and in which fields?", "1911 Nobel Prize"),
    ("What is the name of the largest moon of Jupiter?", "Ganymede"),
    ("Which probe was the first spacecraft at Jupiter?", "Pioneer 10"),
    ("How strong is the magnetic field of Jupiter?", "twenty times stronger"),
    ("When was the Burj Khalifa skyscraper completed, and how tall is it?", "828 metres"),
]


class _BlindBackend:
    """Same vector for every text, so only the full-text half can find the answer."""

    async def aembed_documents(self, texts: list[str], **_: Any) -> list[list[float]]:
        return [make_vector(1) for _t in texts]

    async def aembed_query(self, text: str, **_: Any) -> list[float]:
        return make_vector(1)


def _embeddings() -> EmbeddingClient:
    return EmbeddingClient(model_id="openai:text-embedding-3-small", backend=_BlindBackend())


async def _index_articles(conn: psycopg.AsyncConnection[Any], run_id: UUID) -> None:
    for page_id, (title, sections) in enumerate(ARTICLES.items(), start=1):
        body = "".join(
            f'<section data-mw-section-id="{i}"><h2 id="{h}">{h}</h2><p>{text}</p></section>'
            for i, (h, text) in enumerate(sections.items(), start=1)
        )
        article = extract_parsoid_html(
            f"<html><body>{body}</body></html>",
            page_id=page_id,
            rev_id=page_id,
            title=title,
            canonical_url=f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}",
        )
        assert await collection_repo.try_claim_article(
            conn, page_id=page_id, title=title, canonical_url=article.canonical_url, run_id=run_id
        )
        assert await collection_repo.publish_article(
            conn,
            article=article,
            sections=article.sections,
            chunks=[
                collection_repo.ChunkWrite(
                    section_index=c.section_index,
                    ordinal=c.ordinal,
                    context_prefix=c.context_prefix,
                    text=c.text,
                    token_count=c.token_count,
                    embedding=make_vector(1),
                )
                for c in chunk_sections(article.sections).chunks
            ],
            raw_html=None,
            embedding_model="openai:text-embedding-3-small",
            run_id=run_id,
            index_ttl=timedelta(days=7),
        )


@pytest.mark.parametrize(("strategy", "k"), [("R2", 1), ("R3", 3)])
async def test_plain_question_finds_the_answering_passage(
    strategy: str, k: int, test_db_url: str, db_conn: psycopg.Connection[dict[str, object]]
) -> None:
    clean_collection(db_conn)
    _, _, run_id = seed_run(db_conn)
    async with create_app_pool(test_db_url, max_size=1) as pool, pool.connection() as conn:
        await _index_articles(conn, run_id)
        await conn.commit()
        retriever = build_retriever(strategy, _embeddings())
        missed = {}
        for question, answer in QUESTIONS:
            hits = await retriever.retrieve(conn, question, k=k)
            if not any(answer in h.text for h in hits):
                missed[question] = [h.text for h in hits]
        assert missed == {}
        if strategy == "R3":
            # RRF: rank 1 by text, rank 4 by vector (all equal, so by chunk id): 1/61 + 1/64.
            top = (await retriever.retrieve(conn, "Ganymede", k=1))[0]
            assert "Ganymede" in top.text
            assert top.score == pytest.approx(1 / 61 + 1 / 64)
        # A hyphenated name and a query of stop words must not break the text query.
        assert await retriever.retrieve(conn, "Skłodowska-Curie's prize", k=2)
        await retriever.retrieve(conn, "is it the", k=2)


async def test_evidence_cap_and_score_when_a_passage_is_found_again(
    test_db_url: str, db_conn: psycopg.Connection[dict[str, object]]
) -> None:
    clean_collection(db_conn)
    _, _, run_id = seed_run(db_conn)
    async with create_app_pool(test_db_url, max_size=1) as pool, pool.connection() as conn:
        await _index_articles(conn, run_id)
        first, second, third = await build_retriever("R3", _embeddings()).retrieve(
            conn, "Jupiter", k=3
        )
        snapshotter = EvidenceSnapshotter(max_evidence=2)
        await snapshotter.snapshot(
            conn,
            run_id=run_id,
            chunks=[replace(first, score=0.02), replace(second, score=0.01)],
        )
        # The cap is full: the new passage is left out, the known one after it is still returned.
        again = await snapshotter.snapshot(
            conn, run_id=run_id, chunks=[third, replace(second, score=0.03)]
        )
        assert [e.label for e in again] == ["E2"]
        # A later query ranked E2 highest, so it must survive a tight writer limit.
        best = await load_run_evidence(conn, run_id=run_id, limit=1)
        assert [e.label for e in best] == ["E2"]
