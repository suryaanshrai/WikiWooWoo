"""Cutting articles into chunks and embedding them."""

from __future__ import annotations

import math
from typing import Any

import pytest

from wikiwoowoo.indexing.chunker import (
    CHUNK_HARD_MAX,
    MAX_CHUNKS_PER_ARTICLE,
    chunk_sections,
    count_tokens,
    split_sentences,
)
from wikiwoowoo.llm.embeddings import (
    EmbeddingClient,
    EmbeddingError,
    l2_normalize,
    parse_embedding_model_id,
)
from wikiwoowoo.retrieval.strategies import build_retriever
from wikiwoowoo.sources.extractor import ExtractedSection

pytestmark = pytest.mark.unit


def test_chunks_follow_sections_overlap_and_stay_within_limits() -> None:
    # Abbreviations do not end a sentence.
    sents = split_sentences("Dr. Smith visited the U.S. in 2020. He studied physics.")
    assert len(sents) == 2

    long_prose = " ".join(
        f"Sentence number {i} explains how solar panels convert photons into electric current."
        for i in range(1, 80)
    )
    sections = [
        ExtractedSection(
            section_id=0,
            path=("Solar",),
            level=1,
            anchor=None,
            anchor_verified=True,
            text="Short lead.",
        ),
        ExtractedSection(
            section_id=1,
            path=("Solar", "Empty"),
            level=2,
            anchor="Empty",
            anchor_verified=True,
            text="   ",
        ),
        ExtractedSection(
            section_id=2,
            path=("Solar", "Physics"),
            level=2,
            anchor="Physics",
            anchor_verified=True,
            text=long_prose,
        ),
    ]
    out = chunk_sections(sections)
    assert out.truncated is False
    assert [c.ordinal for c in out.chunks] == list(range(len(out.chunks)))
    assert out.chunks[0].section_index == 0
    assert out.chunks[0].text == "Short lead."
    assert all(c.section_index != 1 for c in out.chunks)
    physics_chunks = [c for c in out.chunks if c.section_index == 2]
    assert len(physics_chunks) >= 2
    for ch in out.chunks:
        assert 1 <= ch.token_count <= CHUNK_HARD_MAX
        full = f"{ch.context_prefix}\n\n{ch.text}" if ch.context_prefix else ch.text
        assert count_tokens(full) <= CHUNK_HARD_MAX
    # The last sentence of a chunk starts the next one.
    tail_sent = split_sentences(physics_chunks[0].text)[-1]
    assert tail_sent in physics_chunks[1].text

    # One endless sentence is cut too.
    giant = "supercalifragilisticexpialidocious" * 200
    g_out = chunk_sections(
        [
            ExtractedSection(
                section_id=0,
                path=("Giant", "Word"),
                level=2,
                anchor="Word",
                anchor_verified=True,
                text=giant,
            )
        ]
    )
    assert len(g_out.chunks) >= 2
    assert all(1 <= c.token_count <= CHUNK_HARD_MAX for c in g_out.chunks)

    many_sections = [
        ExtractedSection(
            section_id=i,
            path=("Many", f"S{i}"),
            level=2,
            anchor=f"S{i}",
            anchor_verified=True,
            text=f"Content of section {i}.",
        )
        for i in range(MAX_CHUNKS_PER_ARTICLE + 10)
    ]
    capped = chunk_sections(many_sections)
    assert capped.truncated is True
    assert len(capped.chunks) == MAX_CHUNKS_PER_ARTICLE


def test_gemini_vectors_are_normalised() -> None:
    normed = l2_normalize([3.0, 4.0])
    assert math.isclose(normed[0], 0.6)
    assert math.isclose(normed[1], 0.8)
    with pytest.raises(ValueError):
        l2_normalize([0.0, 0.0])

    assert parse_embedding_model_id("openai:text-embedding-3-small") == (
        "openai",
        "text-embedding-3-small",
    )
    assert parse_embedding_model_id("gemini-embedding-001") == ("google", "gemini-embedding-001")
    with pytest.raises(ValueError):
        parse_embedding_model_id("unknown:foo")


async def test_embeddings_are_batched_and_never_change_model() -> None:
    class FakeGeminiBackend:
        def __init__(self) -> None:
            self.doc_calls: list[tuple[int, dict[str, Any]]] = []
            self.query_calls: list[dict[str, Any]] = []

        async def aembed_documents(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
            self.doc_calls.append((len(texts), kwargs))
            return [[3.0] * 1536 for _ in texts]

        async def aembed_query(self, text: str, **kwargs: Any) -> list[float]:
            self.query_calls.append(kwargs)
            return [4.0] * 1536

    recorded: list[dict[str, Any]] = []

    async def recorder(**kwargs: Any) -> None:
        recorded.append(kwargs)

    backend = FakeGeminiBackend()
    client = EmbeddingClient(
        model_id="google:gemini-embedding-001",
        dimensions=1536,
        backend=backend,
        usage_recorder=recorder,
    )
    docs = await client.embed_documents([f"doc {i}" for i in range(105)], titles=["T"] * 105)
    assert len(docs) == 105
    assert [c[0] for c in backend.doc_calls] == [100, 5]
    assert backend.doc_calls[0][1]["task_type"] == "RETRIEVAL_DOCUMENT"
    assert backend.doc_calls[0][1]["output_dimensionality"] == 1536
    for vec in docs:
        norm = math.sqrt(sum(x * x for x in vec))
        assert math.isclose(norm, 1.0, rel_tol=1e-6)

    qvec = await client.embed_query("solar")
    assert backend.query_calls[0]["task_type"] == "RETRIEVAL_QUERY"
    assert math.isclose(math.sqrt(sum(x * x for x in qvec)), 1.0, rel_tol=1e-6)
    assert [r["stage"] for r in recorded] == ["embed_chunks", "embed_query"]

    assert build_retriever("R3", client) is not None
    with pytest.raises(ValueError):
        build_retriever("R9", client)

    class BrokenBackend:
        async def aembed_documents(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
            raise RuntimeError("boom")

        async def aembed_query(self, text: str, **kwargs: Any) -> list[float]:
            raise RuntimeError("boom")

    broken = EmbeddingClient(
        model_id="openai:text-embedding-3-small",
        dimensions=1536,
        backend=BrokenBackend(),
    )
    with pytest.raises(EmbeddingError):
        await broken.embed_documents(["hello"])
