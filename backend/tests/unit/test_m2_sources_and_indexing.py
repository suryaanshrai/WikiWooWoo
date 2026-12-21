"""Unit tests for M2: Parsoid/TextExtracts, chunker, RRF, Gemini L2, Wikimedia/Tavily."""

from __future__ import annotations

import math
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
import respx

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
from wikiwoowoo.retrieval.strategies import build_retriever, compute_rrf
from wikiwoowoo.sources.extractor import (
    ExtractedSection,
    ExtractionError,
    build_anchor_url,
    build_permalink,
    extract_parsoid_html,
    extract_textextracts,
)
from wikiwoowoo.sources.tavily import (
    TAVILY_SEARCH_URL,
    TavilySearchClient,
    map_wikipedia_url_to_title,
)
from wikiwoowoo.sources.wikimedia import (
    ACTION_API_URL,
    REST_REVISION_HTML_TMPL,
    REST_SEARCH_URL,
    WikimediaClient,
    WikimediaError,
    build_user_agent,
)

pytestmark = pytest.mark.unit


SAMPLE_PARSOID_HTML = """<!DOCTYPE html>
<html about="//en.wikipedia.org/wiki/Special:Redirect/revision/4242">
<head>
  <meta property="mw:pageId" content="1001"/>
  <style>.foo { color: red; }</style>
</head>
<body>
  <section data-mw-section-id="0">
    <div class="shortdescription">Test encyclopedia article</div>
    <div class="hatnote">For other uses, see Foo (disambiguation).</div>
    <table class="infobox vcard">
      <tr><th>Founded</th><td>1999</td></tr>
      <tr><th>Location</th><td>Test City</td></tr>
    </table>
    <p>Lead paragraph with a citation<sup class="mw-ref reference">[1]</sup> and nul\x00byte.</p>
    <figure><figcaption>Ignored caption</figcaption></figure>
  </section>
  <section data-mw-section-id="1">
    <h2 id="History">History</h2>
    <p>In the early days, U.S. researchers used formulas like
       <math class="mwe-math-element"
             data-mw='{"name":"math","body":{"extsrc":"a^2 + b^2 = c^2"}}'></math>.</p>
    <section data-mw-section-id="-1">
      <p>Template pseudo-section detail kept in parent.</p>
    </section>
    <section data-mw-section-id="2">
      <h3 id="Early_years">Early years</h3>
      <ul>
        <li>First item<ul><li>Nested item</li></ul></li>
        <li>Second item</li>
      </ul>
      <table class="wikitable">
        <caption>Summary</caption>
        <tr><th>Year</th><th>Event</th></tr>
        <tr><td>2000</td><td>Launch</td></tr>
        <tr><td>2005</td><td>Expansion</td></tr>
      </table>
      <table class="layout-only">
        <tr><td>Drop this layout table</td></tr>
      </table>
    </section>
  </section>
  <section data-mw-section-id="3">
    <h2 id="References">References</h2>
    <div class="mw-references-wrap"><ol><li>Ref 1</li></ol></div>
    <section data-mw-section-id="4">
      <h3 id="Sources">Sources</h3>
      <p>Should also be dropped as subsection of References.</p>
    </section>
  </section>
  <section data-mw-section-id="5">
    <h2 id="Legacy">Legacy</h2>
    <p>Legacy prose remains after skipped sections.</p>
    <pre>code_sample = 1</pre>
  </section>
  <div class="navbox">Navigation noise</div>
</body>
</html>"""


def test_parsoid_extraction_full_rules() -> None:
    article = extract_parsoid_html(
        SAMPLE_PARSOID_HTML,
        page_id=1001,
        rev_id=4242,
        title="Foo",
        canonical_url="https://en.wikipedia.org/wiki/Foo",
        header_rev_id=4242,
    )
    assert article.extraction_source == "parsoid"
    assert article.hatnotes == ("For other uses, see Foo (disambiguation).",)
    assert article.truncated is False
    assert len(article.content_sha256) == 32

    paths = [s.path for s in article.sections]
    assert paths == [
        ("Foo",),
        ("Foo", "Infobox"),
        ("Foo", "History"),
        ("Foo", "History", "Early years"),
        ("Foo", "Legacy"),
    ]

    lead = article.sections[0]
    assert "\x00" not in lead.text
    assert "[1]" not in lead.text
    assert "Ignored caption" not in lead.text
    assert lead.anchor is None
    assert lead.anchor_verified is True

    infobox = article.sections[1]
    assert infobox.has_table is True
    assert "Founded: 1999" in infobox.text
    assert "Location: Test City" in infobox.text

    history = article.sections[2]
    assert "$a^2 + b^2 = c^2$" in history.text
    assert "Template pseudo-section detail" in history.text
    assert history.anchor == "History"

    early = article.sections[3]
    assert early.has_table is True
    assert "- First item" in early.text
    assert "  - Nested item" in early.text
    assert "Year: 2000; Event: Launch" in early.text
    assert "Drop this layout table" not in early.text
    assert early.anchor == "Early_years"

    legacy = article.sections[4]
    assert "Legacy prose remains" in legacy.text
    assert "code_sample = 1" in legacy.text
    assert "Navigation noise" not in legacy.text


def test_parsoid_infobox_excludes_stylesheet_and_script_text() -> None:
    html = (
        '<html><body><section data-mw-section-id="0">'
        '<div class="hatnote"><style>.mw-parser-output .hatnote{}</style>About the company.</div>'
        '<table class="infobox"><caption><style>.mw-parser-output{}</style>Apple Inc.</caption>'
        "<tr><th>Founders</th><td>"
        '<style data-mw-deduplicate="TemplateStyles:r1">'
        ".mw-parser-output .plainlist ol,.mw-parser-output .plainlist ul{margin:0}</style>"
        "<script>var tracked = 1;</script><noscript>Enable JS</noscript>"
        '<div class="plainlist"><ul><li>Steve Jobs</li><li>Steve Wozniak</li></ul></div>'
        "</td></tr></table>"
        "<p>Lead text.</p></section></body></html>"
    )
    article = extract_parsoid_html(
        html,
        page_id=1,
        rev_id=2,
        title="Apple Inc.",
        canonical_url="https://en.wikipedia.org/wiki/Apple_Inc.",
    )
    assert article.hatnotes == ("About the company.",)
    assert [(s.path, s.text) for s in article.sections] == [
        (("Apple Inc.",), "Lead text."),
        (("Apple Inc.", "Infobox"), "Apple Inc.\nFounders: Steve Jobs, Steve Wozniak"),
    ]


def test_parsoid_identity_disambiguation_and_table_cap() -> None:
    with pytest.raises(ExtractionError) as exc_rev:
        extract_parsoid_html(
            SAMPLE_PARSOID_HTML,
            page_id=1001,
            rev_id=4242,
            title="Foo",
            canonical_url="https://en.wikipedia.org/wiki/Foo",
            header_rev_id=9999,
        )
    assert exc_rev.value.reason == "upstream_error"

    with pytest.raises(ExtractionError) as exc_pid:
        extract_parsoid_html(
            SAMPLE_PARSOID_HTML,
            page_id=2222,
            rev_id=4242,
            title="Foo",
            canonical_url="https://en.wikipedia.org/wiki/Foo",
        )
    assert exc_pid.value.reason == "upstream_error"

    disambig = (
        '<html><head><meta property="mw:pageId" content="5"/>'
        '<meta property="mw:PageProp/disambiguation"/></head>'
        '<body><section data-mw-section-id="0"><p>Foo may refer to:</p></section></body></html>'
    )
    with pytest.raises(ExtractionError) as exc_dis:
        extract_parsoid_html(
            disambig,
            page_id=5,
            rev_id=1,
            title="Foo",
            canonical_url="https://en.wikipedia.org/wiki/Foo",
        )
    assert exc_dis.value.reason == "disambiguation"

    # Table row cap = 50
    rows_html = "".join(f"<tr><td>r{i}</td><td>v{i}</td></tr>" for i in range(70))
    big_table = (
        '<html><body><section data-mw-section-id="0">'
        f'<table class="wikitable"><tr><th>K</th><th>V</th></tr>{rows_html}</table>'
        "</section></body></html>"
    )
    extracted = extract_parsoid_html(
        big_table,
        page_id=10,
        rev_id=20,
        title="BigTable",
        canonical_url="https://en.wikipedia.org/wiki/BigTable",
    )
    assert "K: r49; V: v49" in extracted.sections[0].text
    assert "K: r50" not in extracted.sections[0].text


def test_parsoid_truncation_and_textextracts_fallback() -> None:
    long_html = (
        '<html><body><section data-mw-section-id="0">'
        + ("<p>" + ("word " * 100) + "</p>") * 20
        + "</section></body></html>"
    )
    article = extract_parsoid_html(
        long_html,
        page_id=7,
        rev_id=8,
        title="Long",
        canonical_url="https://en.wikipedia.org/wiki/Long",
        max_chars=500,
    )
    assert article.truncated is True
    assert sum(len(s.text) for s in article.sections) <= 500

    plaintext = """Intro sentence.

== History ==
First history paragraph.

=== Ancient Era ===
Ancient details here.

== References ==
Ref line to drop.

== Future ==
Future line kept.
"""
    te = extract_textextracts(
        plaintext,
        page_id=7,
        rev_id=9,
        title="Long",
        canonical_url="https://en.wikipedia.org/wiki/Long",
    )
    assert te.extraction_source == "textextracts"
    assert [s.path for s in te.sections] == [
        ("Long",),
        ("Long", "History"),
        ("Long", "History", "Ancient Era"),
        ("Long", "Future"),
    ]
    assert all(not s.anchor_verified for s in te.sections)
    assert build_anchor_url(
        "https://en.wikipedia.org/wiki/Long", "History", anchor_verified=False
    ) == ("https://en.wikipedia.org/wiki/Long")
    assert build_anchor_url(
        "https://en.wikipedia.org/wiki/Long", "Early years", anchor_verified=True
    ) == ("https://en.wikipedia.org/wiki/Long#Early%20years")
    assert build_permalink(9) == "https://en.wikipedia.org/w/index.php?oldid=9"


def test_tavily_url_mapping() -> None:
    assert map_wikipedia_url_to_title(
        "https://en.wikipedia.org/wiki/Python_(programming_language)"
    ) == ("Python (programming language)")
    assert map_wikipedia_url_to_title("https://en.wikipedia.org/wiki/Caf%C3%A9") == "Café"
    assert map_wikipedia_url_to_title("https://en.wikipedia.org/wiki/Special:Search") is None
    assert map_wikipedia_url_to_title("https://en.wikipedia.org/wiki/Talk:Python") is None
    assert map_wikipedia_url_to_title("https://fr.wikipedia.org/wiki/Python") is None
    assert map_wikipedia_url_to_title("https://example.com/wiki/Python") is None
    assert map_wikipedia_url_to_title("https://en.wikipedia.org/w/index.php?title=Foo") is None


def test_chunker_boundaries_overlap_max_tokens_and_cap() -> None:
    # Abbreviation-safe sentence splitting
    sents = split_sentences("Dr. Smith visited the U.S. in 2020. He studied physics.")
    assert len(sents) == 2

    # Section-first + overlap + <=512 tokens hard cap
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
    # Empty section skipped
    assert all(c.section_index != 1 for c in out.chunks)
    # Physics section split into multiple overlapping chunks within 512 tokens
    physics_chunks = [c for c in out.chunks if c.section_index == 2]
    assert len(physics_chunks) >= 2
    for ch in out.chunks:
        assert 1 <= ch.token_count <= CHUNK_HARD_MAX
        full = f"{ch.context_prefix}\n\n{ch.text}" if ch.context_prefix else ch.text
        assert count_tokens(full) <= CHUNK_HARD_MAX
    # Overlap: tail sentence of chunk 0 appears in start of chunk 1
    tail_sent = split_sentences(physics_chunks[0].text)[-1]
    assert tail_sent in physics_chunks[1].text

    # Unpunctuated giant sentence still obeys hard cap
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

    # Hard cap of 400 chunks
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


def test_rrf_math_and_gemini_l2_renormalization() -> None:
    fused = compute_rrf([10, 20, 30], [20, 40, 10], rrf_k=60.0)
    score_map = dict(fused)
    assert fused[0][0] == 20  # rank 2 + rank 1 beats rank 1 + rank 3
    assert math.isclose(score_map[20], 1.0 / 62.0 + 1.0 / 61.0)
    assert math.isclose(score_map[10], 1.0 / 61.0 + 1.0 / 63.0)
    assert math.isclose(score_map[30], 1.0 / 63.0)

    # L2 renormalization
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


@pytest.mark.asyncio
async def test_embedding_client_gemini_batching_and_no_fallback() -> None:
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

    # Build retriever validation
    assert build_retriever("R3", client) is not None
    with pytest.raises(ValueError):
        build_retriever("R9", client)

    # Error propagates with no fallback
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
    with pytest.raises(EmbeddingError) as exc:
        await broken.embed_documents(["hello"])
    assert exc.value.reason == "embedding_unavailable"


@pytest.mark.asyncio
@respx.mock
async def test_wikimedia_client_search_fallback_fetch_and_errors() -> None:
    ua = build_user_agent("https://example.com; ops@example.com")
    assert ua.startswith("WikiWooWoo/0.1.0 (https://example.com; ops@example.com) httpx/")

    async with httpx.AsyncClient() as http_client:
        client = WikimediaClient(
            user_agent_contact="https://example.com; ops@example.com",
            http_client=http_client,
            retry_delays=(0.01, 0.01),
            background=True,
        )

        # Action API search sorts by index + includes maxlag=5 in background mode
        route = respx.get(ACTION_API_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "query": {
                        "searchinfo": {"totalhits": 2},
                        "pages": [
                            {
                                "index": 2,
                                "pageid": 20,
                                "ns": 0,
                                "title": "Apple",
                                "description": "Edible fruit",
                                "extract": "An apple is a fruit.",
                                "lastrevid": 200,
                                "length": 5000,
                                "canonicalurl": "https://en.wikipedia.org/wiki/Apple",
                            },
                            {
                                "index": 1,
                                "pageid": 10,
                                "ns": 0,
                                "title": "Apple Inc.",
                                "description": "Tech company",
                                "extract": "Apple Inc. is a company.",
                                "lastrevid": 100,
                                "length": 9000,
                                "canonicalurl": "https://en.wikipedia.org/wiki/Apple_Inc.",
                            },
                            {
                                "index": 3,
                                "pageid": 30,
                                "ns": 0,
                                "title": "Apple (disambiguation)",
                                "lastrevid": 300,
                                "length": 900,
                                "pageprops": {"disambiguation": ""},
                            },
                        ],
                    }
                },
            )
        )
        res = await client.search("Apple")
        assert res.route == "action"
        assert [(c.title, c.is_disambiguation) for c in res.candidates] == [
            ("Apple Inc.", False),
            ("Apple", False),
            ("Apple (disambiguation)", True),
        ]
        assert route.calls[0].request.headers["User-Agent"] == ua
        assert "maxlag=5" in unquote(str(route.calls[0].request.url))

        # Action search 503 -> REST search fallback + lookup
        respx.get(ACTION_API_URL).mock(
            side_effect=[
                httpx.Response(503),
                httpx.Response(503),
                httpx.Response(503),
                httpx.Response(
                    200,
                    json={
                        "query": {
                            "pages": [
                                {
                                    "pageid": 30,
                                    "ns": 0,
                                    "title": "Python (programming language)",
                                    "lastrevid": 300,
                                    "length": 1000,
                                    "description": "Programming language",
                                    "extract": "Python is a language.",
                                    "canonicalurl": "https://en.wikipedia.org/wiki/Python_(programming_language)",
                                }
                            ]
                        }
                    },
                ),
            ]
        )
        respx.get(REST_SEARCH_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "pages": [
                        {
                            "title": "Python (programming language)",
                            "excerpt": "<span>Python</span> is high-level",
                            "description": "Language",
                        }
                    ]
                },
            )
        )
        fb = await client.search("Python")
        assert fb.route == "rest_fallback"
        assert fb.candidates[0].page_id == 30

        # Pre-download too_large consumes 0 attempts
        with pytest.raises(WikimediaError) as exc_big:
            await client.fetch_article(
                page_id=1,
                rev_id=1,
                title="Huge",
                canonical_url="https://en.wikipedia.org/wiki/Huge",
                length_bytes=2_000_000,
            )
        assert exc_big.value.reason == "too_large"
        assert exc_big.value.attempts == 0

        # Parsoid fetch fails -> falls back to TextExtracts inside same unit
        respx.get(REST_REVISION_HTML_TMPL.format(rev_id=555)).mock(
            return_value=httpx.Response(
                200, headers={"content-revision-id": "555"}, text="<html></html>"
            )
        )
        respx.get(ACTION_API_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "query": {
                        "pages": [
                            {
                                "pageid": 55,
                                "extract": "Lead fallback text.\n\n== Section ==\nBody text.",
                                "revisions": [{"revid": 556}],
                            }
                        ]
                    }
                },
            )
        )
        fetched = await client.fetch_article(
            page_id=55,
            rev_id=555,
            title="FallbackPage",
            canonical_url="https://en.wikipedia.org/wiki/FallbackPage",
        )
        assert fetched.used_fallback is True
        assert fetched.article.extraction_source == "textextracts"
        assert fetched.article.rev_id == 556

        # Host allowlist (SEC-3)
        with pytest.raises(WikimediaError) as exc_host:
            client._assert_allowed_url("https://evil.example.com/wiki/Foo")
        assert exc_host.value.reason == "off_wiki"

        # Tavily search client filters non-article URLs
        respx.post(TAVILY_SEARCH_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {"url": "https://en.wikipedia.org/wiki/Special:Random", "content": "skip"},
                        {
                            "url": "https://en.wikipedia.org/wiki/Solar_power",
                            "content": "Solar overview",
                        },
                        {"url": "https://de.wikipedia.org/wiki/Sonne", "content": "skip de"},
                    ]
                },
            )
        )
        tav = TavilySearchClient(api_key="test-key", http_client=http_client)
        hits = await tav.search("solar power")
        assert len(hits) == 1
        assert hits[0].title == "Solar power"
