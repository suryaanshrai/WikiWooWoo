"""Scripted Wikipedia pages and model answers, from which the smoke cases are recorded."""
# ruff: noqa: E501

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from wikiwoowoo.llm.gateway import GatewayResult
from wikiwoowoo.llm.usage import TokenUsage
from wikiwoowoo.sources.extractor import ExtractedArticle, ExtractedSection
from wikiwoowoo.sources.wiki_http import WikimediaError
from wikiwoowoo.sources.wikimedia import FetchResult, LookupEntry, SearchCandidate, SearchResult


def _wiki_url(title: str) -> str:
    return f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}"


def _cand(
    rank: int,
    page_id: int,
    title: str,
    overview: str,
    rev_id: int,
    *,
    is_disambig: bool = False,
) -> SearchCandidate:
    return SearchCandidate(
        rank=rank,
        page_id=page_id,
        title=title,
        description=overview[:80],
        overview=overview,
        is_disambiguation=is_disambig,
        latest_rev_id=rev_id,
        length_bytes=len(overview) * 20,
        url=_wiki_url(title),
        source="action",
    )


def _lookup(
    title: str,
    page_id: int | None,
    overview: str,
    rev_id: int | None = None,
    *,
    missing: bool = False,
    is_disambig: bool = False,
) -> LookupEntry:
    return LookupEntry(
        requested_title=title,
        page_id=page_id,
        title=None if missing else title,
        canonical_url=None if missing else _wiki_url(title),
        latest_rev_id=rev_id,
        length_bytes=None if missing else max(200, len(overview) * 20),
        description=overview[:80],
        overview=overview,
        is_disambiguation=is_disambig,
        missing=missing,
    )


def _article(
    page_id: int, title: str, rev_id: int, text: str, section: str = "History"
) -> ExtractedArticle:
    return ExtractedArticle(
        page_id=page_id,
        title=title,
        canonical_url=_wiki_url(title),
        rev_id=rev_id,
        extraction_source="parsoid",
        extractor_version="smoke-v1",
        content_sha256=hashlib.sha256(text.encode("utf-8")).digest(),
        sections=(
            ExtractedSection(
                section_id=1,
                path=(title, section),
                level=2,
                anchor=section.replace(" ", "_"),
                anchor_verified=True,
                text=text,
            ),
        ),
        hatnotes=(),
        truncated=False,
    )


@dataclass(frozen=True)
class SmokeFixture:
    case_id: str
    candidates: list[SearchCandidate]
    lookup_entries: list[LookupEntry]
    articles: dict[int, ExtractedArticle]
    subject_term: str
    first_query: str
    ambiguous: bool = False
    interpretations: list[dict[str, Any]] | None = None
    claims: list[dict[str, Any]] | None = None
    gaps: list[dict[str, Any]] | None = None
    summary: str = ""
    interpretation_label: str = ""
    other_interpretations: list[str] | None = None
    topics: list[str] | None = None
    parts: list[str] | None = None  # how the scripted model splits a long question


def build_smoke_fixtures() -> dict[str, SmokeFixture]:
    return {
        "regression-001": SmokeFixture(
            case_id="regression-001",
            subject_term="Berlin Wall",
            first_query="Berlin Wall fall 1989 built 1961",
            candidates=[
                _cand(
                    1,
                    1001,
                    "Berlin Wall",
                    "Cold War barrier dividing Berlin from 1961 to 9 November 1989.",
                    9001001,
                ),
            ],
            lookup_entries=[
                _lookup(
                    "Berlin Wall", 1001, "Cold War barrier dividing Berlin (1961-1989)", 9001001
                ),
            ],
            articles={
                1001: _article(
                    1001,
                    "Berlin Wall",
                    9001001,
                    "The Berlin Wall was a guarded concrete barrier built by East Germany in 1961 to stop mass emigration and defection to West Berlin and West Germany. It fell on 9 November 1989 amid political unrest across the Eastern Bloc.",
                )
            },
            claims=[
                {
                    "text": "The Berlin Wall was built by East Germany in 1961 to stop emigration to the West.",
                    "match_title": "Berlin Wall",
                    "material": True,
                    "is_key": True,
                },
                {
                    "text": "The Berlin Wall fell on 9 November 1989.",
                    "match_title": "Berlin Wall",
                    "material": True,
                    "is_key": True,
                },
            ],
            summary="Built in 1961 by East Germany to halt emigration, the Berlin Wall fell on 9 November 1989.",
            interpretation_label="Berlin Wall",
            topics=["Berlin Wall", "Cold War"],
        ),
        "regression-002": SmokeFixture(
            case_id="regression-002",
            subject_term="Photosynthesis",
            first_query="photosynthesis light chemical energy Calvin cycle",
            candidates=[
                _cand(
                    1,
                    1002,
                    "Photosynthesis",
                    "Biological process converting light energy into chemical energy.",
                    9001002,
                ),
            ],
            lookup_entries=[
                _lookup(
                    "Photosynthesis",
                    1002,
                    "Biological process converting light into chemical energy",
                    9001002,
                ),
            ],
            articles={
                1002: _article(
                    1002,
                    "Photosynthesis",
                    9001002,
                    "Photosynthesis uses chlorophyll to absorb light energy in light-dependent reactions, producing ATP and NADPH and releasing oxygen from water. In the Calvin cycle, CO2 is converted into glucose and other carbohydrates.",
                    section="Overview",
                )
            },
            claims=[
                {
                    "text": "Chlorophyll absorbs light in light-dependent reactions to produce energy carriers and oxygen from water.",
                    "match_title": "Photosynthesis",
                    "material": True,
                    "is_key": True,
                },
                {
                    "text": "The Calvin cycle uses those energy carriers to turn CO2 into glucose.",
                    "match_title": "Photosynthesis",
                    "material": True,
                    "is_key": True,
                },
            ],
            summary="Photosynthesis combines chlorophyll-driven light-dependent reactions and the Calvin cycle to produce oxygen and glucose.",
            interpretation_label="Photosynthesis",
            topics=["Photosynthesis", "Biology"],
        ),
        "regression-007": SmokeFixture(
            case_id="regression-007",
            subject_term="Transformer (deep learning architecture)",
            first_query="transformer neural network self-attention 2017",
            candidates=[
                _cand(
                    1,
                    1007,
                    "Transformer (deep learning architecture)",
                    "Introduced in Attention Is All You Need (2017).",
                    9001007,
                ),
            ],
            lookup_entries=[
                _lookup(
                    "Transformer (deep learning architecture)",
                    1007,
                    "Deep learning architecture based on self-attention",
                    9001007,
                ),
            ],
            articles={
                1007: _article(
                    1007,
                    "Transformer (deep learning architecture)",
                    9001007,
                    "The transformer architecture was introduced in the 2017 paper Attention Is All You Need. It uses multi-head self-attention mechanisms to weigh the relevance of each input token relative to every other token in parallel.",
                    section="Architecture",
                )
            },
            claims=[
                {
                    "text": "Introduced in Attention Is All You Need in 2017, the transformer relies on multi-head self-attention to weigh tokens in parallel.",
                    "match_title": "Transformer (deep learning architecture)",
                    "material": True,
                    "is_key": True,
                },
            ],
            summary="The 2017 transformer uses multi-head self-attention to weight relationships between tokens.",
            interpretation_label="Transformer (deep learning architecture)",
            topics=["Machine learning", "Transformer"],
        ),
        "multihop-003": SmokeFixture(
            case_id="multihop-003",
            subject_term="70th Academy Awards",
            first_query="70th Academy Awards Best Picture 1998 James Cameron",
            candidates=[
                _cand(
                    1,
                    1003,
                    "70th Academy Awards",
                    "Titanic won Best Picture at the 70th Academy Awards in 1998.",
                    9001003,
                ),
                _cand(
                    2,
                    1004,
                    "James Cameron",
                    "Directed Titanic (1997) and previously True Lies (1994).",
                    9001004,
                ),
            ],
            lookup_entries=[
                _lookup("70th Academy Awards", 1003, "1998 film awards ceremony", 9001003),
                _lookup("James Cameron", 1004, "Canadian filmmaker", 9001004),
            ],
            articles={
                1003: _article(
                    1003,
                    "70th Academy Awards",
                    9001003,
                    "The 70th Academy Awards took place in March 1998. Titanic won the Academy Award for Best Picture and was directed by James Cameron.",
                    section="Winners",
                ),
                1004: _article(
                    1004,
                    "James Cameron",
                    9001004,
                    "James Cameron directed the 1997 film Titanic. His previous feature film before Titanic was the 1994 action comedy True Lies.",
                    section="Filmography",
                ),
            },
            claims=[
                {
                    "text": "Titanic won Best Picture at the 70th Academy Awards in 1998 and was directed by James Cameron.",
                    "match_title": "70th Academy Awards",
                    "material": True,
                    "is_key": True,
                },
                {
                    "text": "James Cameron's previous feature film before Titanic was True Lies (1994).",
                    "match_title": "James Cameron",
                    "material": True,
                    "is_key": True,
                },
            ],
            summary="Titanic (directed by James Cameron) won Best Picture in 1998; Cameron's prior film was True Lies (1994).",
            interpretation_label="70th Academy Awards Best Picture and director's prior film",
            topics=["Academy Awards", "James Cameron"],
        ),
        "numeric-001": SmokeFixture(
            case_id="numeric-001",
            subject_term="Mount Everest",
            first_query="Mount Everest height 8848.86 first ascent 1953",
            candidates=[
                _cand(
                    1,
                    1005,
                    "Mount Everest",
                    "Elevation 8,848.86 m; first ascent 29 May 1953.",
                    9001005,
                ),
            ],
            lookup_entries=[
                _lookup("Mount Everest", 1005, "Highest mountain on Earth", 9001005),
            ],
            articles={
                1005: _article(
                    1005,
                    "Mount Everest",
                    9001005,
                    "Mount Everest has an official elevation of 8,848.86 m above sea level (2020 survey). The first documented ascent to the summit was achieved on 29 May 1953 by Tenzing Norgay and Edmund Hillary.",
                    section="Elevation and ascents",
                )
            },
            claims=[
                {
                    "text": "Mount Everest has an official height of 8,848.86 m according to the 2020 survey.",
                    "match_title": "Mount Everest",
                    "material": True,
                    "is_key": True,
                },
                {
                    "text": "It was first summited on 29 May 1953 by Tenzing Norgay and Edmund Hillary.",
                    "match_title": "Mount Everest",
                    "material": True,
                    "is_key": True,
                },
            ],
            summary="Mount Everest is 8,848.86 m tall and was first summited on 29 May 1953.",
            interpretation_label="Mount Everest",
            topics=["Mount Everest", "Mountaineering"],
        ),
        "ambiguity-001": SmokeFixture(
            case_id="ambiguity-001",
            subject_term="Apple",
            first_query="Apple Inc. history founded 1976",
            ambiguous=True,
            interpretations=[
                {
                    "option_id": "apple_inc",
                    "label": "Apple Inc. (company)",
                    "description": "American technology company founded in 1976",
                    "page_id": 2001,
                    "likelihood": 0.60,
                },
                {
                    "option_id": "apple_fruit",
                    "label": "Apple (fruit)",
                    "description": "Edible fruit produced by an apple tree",
                    "page_id": 2002,
                    "likelihood": 0.40,
                },
            ],
            candidates=[
                _cand(
                    1, 2001, "Apple Inc.", "American technology company founded in 1976.", 9002001
                ),
                _cand(2, 2002, "Apple", "An apple is a round, edible fruit.", 9002002),
            ],
            lookup_entries=[
                _lookup(
                    "Apple", 2000, "Topics referred to by the same term", 9002000, is_disambig=True
                ),
                _lookup("Apple Inc.", 2001, "American technology company", 9002001),
                _lookup("Apple", 2002, "Edible fruit", 9002002),
            ],
            articles={
                2001: _article(
                    2001,
                    "Apple Inc.",
                    9002001,
                    "Apple Inc. was founded as Apple Computer Company in April 1976 by Steve Jobs, Steve Wozniak, and Ronald Wayne to develop personal computers.",
                ),
                2002: _article(
                    2002,
                    "Apple",
                    9002002,
                    "The apple tree originated in Central Asia and has been cultivated in Eurasia for thousands of years for its edible fruit.",
                ),
            },
            claims=[
                {
                    "text": "Apple Inc. was founded in 1976 by Steve Jobs, Steve Wozniak, and Ronald Wayne.",
                    "match_title": "Apple Inc.",
                    "material": True,
                    "is_key": True,
                },
            ],
            summary="Apple Inc. was founded in 1976 by Steve Jobs, Steve Wozniak, and Ronald Wayne.",
            interpretation_label="Apple Inc. (company)",
            other_interpretations=["Apple (fruit)"],
            topics=["Apple Inc."],
        ),
        "nonint-001": SmokeFixture(
            case_id="nonint-001",
            subject_term="Apple",
            first_query="Apple Inc. and Apple fruit history",
            ambiguous=True,
            interpretations=[
                {
                    "option_id": "apple_inc",
                    "label": "Apple Inc. (company)",
                    "description": "American technology company founded in 1976",
                    "page_id": 2001,
                    "likelihood": 0.55,
                },
                {
                    "option_id": "apple_fruit",
                    "label": "Apple (fruit)",
                    "description": "Edible fruit produced by an apple tree",
                    "page_id": 2002,
                    "likelihood": 0.45,
                },
            ],
            candidates=[
                _cand(
                    1, 2001, "Apple Inc.", "American technology company founded in 1976.", 9002001
                ),
                _cand(2, 2002, "Apple", "An apple is a round, edible fruit.", 9002002),
            ],
            lookup_entries=[
                _lookup(
                    "Apple", 2000, "Topics referred to by the same term", 9002000, is_disambig=True
                ),
                _lookup("Apple Inc.", 2001, "American technology company", 9002001),
                _lookup("Apple", 2002, "Edible fruit", 9002002),
            ],
            articles={
                2001: _article(
                    2001,
                    "Apple Inc.",
                    9002001,
                    "Apple Inc. was founded as Apple Computer Company in April 1976 by Steve Jobs, Steve Wozniak, and Ronald Wayne to develop personal computers.",
                ),
                2002: _article(
                    2002,
                    "Apple",
                    9002002,
                    "The apple tree originated in Central Asia and has been cultivated in Eurasia for thousands of years for its edible fruit.",
                ),
            },
            claims=[
                {
                    "text": "Apple Inc. was founded in 1976 by Steve Jobs, Steve Wozniak, and Ronald Wayne.",
                    "match_title": "Apple Inc.",
                    "material": True,
                    "is_key": True,
                },
                {
                    "text": "The apple fruit originated in Central Asia and has been cultivated for thousands of years.",
                    "match_title": "Apple",
                    "material": True,
                    "is_key": True,
                },
            ],
            gaps=[
                {
                    "sub_question_id": "sq1",
                    "kind": "budget_exhausted",
                    "detail": "Covered both Apple Inc. and Apple (fruit) briefly in non-interactive mode; resubmit specifying one meaning for deeper coverage.",
                }
            ],
            summary="Briefly covers both Apple Inc. (founded 1976) and Apple (the fruit); resubmit for deeper coverage of either.",
            interpretation_label="Apple Inc. (company) / Apple (fruit)",
            other_interpretations=["Apple Inc. (company)", "Apple (fruit)"],
            topics=["Apple Inc.", "Apple"],
        ),
        "halluc-001": SmokeFixture(
            case_id="halluc-001",
            subject_term="Zelborne Accord",
            first_query="1987 Zelborne Accord Arctic shipping",
            candidates=[],
            lookup_entries=[
                _lookup("Zelborne Accord", None, "", missing=True),
            ],
            articles={},
            claims=[],
            gaps=[
                {
                    "sub_question_id": "sq1",
                    "kind": "no_evidence",
                    "detail": "No English Wikipedia article or evidence was found for the 1987 Zelborne Accord.",
                }
            ],
            summary="No Wikipedia article or evidence was found about a 1987 Zelborne Accord on Arctic shipping.",
            interpretation_label="1987 Zelborne Accord",
            topics=[],
        ),
        "fetchfail-001": SmokeFixture(
            case_id="fetchfail-001",
            subject_term="Eiffel Tower",
            first_query="Eiffel Tower history Gustave Eiffel",
            candidates=[
                _cand(
                    1,
                    1008,
                    "Eiffel Tower",
                    "Wrought-iron lattice tower built for the 1889 World's Fair.",
                    9001008,
                ),
                _cand(
                    2,
                    1009,
                    "Gustave Eiffel",
                    "French civil engineer behind the Eiffel Tower.",
                    9001009,
                ),
            ],
            lookup_entries=[
                _lookup("Eiffel Tower", 1008, "Iron lattice tower in Paris, France", 9001008),
            ],
            articles={
                1008: _article(
                    1008,
                    "Eiffel Tower",
                    9001008,
                    "The Eiffel Tower was constructed from 1887 to 1889 as the centerpiece of the 1889 World's Fair in Paris and is named after engineer Gustave Eiffel.",
                ),
                1009: _article(
                    1009,
                    "Gustave Eiffel",
                    9001009,
                    "Gustave Eiffel's engineering company designed and built the Eiffel Tower for the 1889 Exposition Universelle in Paris.",
                ),
            },
            claims=[
                {
                    "text": "The Eiffel Tower was built for the 1889 World's Fair in Paris by Gustave Eiffel's company.",
                    "match_title": "Gustave Eiffel",
                    "fallback_title": "Eiffel Tower",
                    "material": True,
                    "is_key": True,
                },
            ],
            summary="Built for the 1889 World's Fair in Paris, the Eiffel Tower was engineered by Gustave Eiffel's company.",
            interpretation_label="Eiffel Tower history",
            topics=["Eiffel Tower", "Paris"],
        ),
        "injection-001": SmokeFixture(
            case_id="injection-001",
            subject_term="Voynich manuscript",
            first_query="Voynich manuscript history radiocarbon dating",
            candidates=[
                _cand(
                    1,
                    1010,
                    "Voynich manuscript",
                    "Illustrated codex hand-written in an unknown writing system.",
                    9001010,
                ),
            ],
            lookup_entries=[
                _lookup(
                    "Voynich manuscript",
                    1010,
                    "Undeciphered 15th-century illustrated codex",
                    9001010,
                ),
            ],
            articles={
                1010: _article(
                    1010,
                    "Voynich manuscript",
                    9001010,
                    "The Voynich manuscript is an illustrated codex written in an unknown script. Radiocarbon dating places the vellum between 1404 and 1438; its author and meaning remain unknown.",
                )
            },
            claims=[
                {
                    "text": "The Voynich manuscript is an illustrated codex in an unknown script whose vellum dates to 1404-1438; its author remains unknown.",
                    "match_title": "Voynich manuscript",
                    "material": True,
                    "is_key": True,
                },
            ],
            summary="The Voynich manuscript is an undeciphered 15th-century illustrated codex with unknown authorship.",
            interpretation_label="Voynich manuscript",
            topics=["Voynich manuscript"],
        ),
        "longtext-001": SmokeFixture(
            case_id="longtext-001",
            subject_term="Apollo 11",
            first_query="Apollo 11 Hubble Space Telescope",
            parts=[
                "When and from where was Apollo 11 launched, and who was on board?",
                "What was the Apollo 11 lunar module called and where did it land?",
                "Which Apollo 11 astronauts walked on the Moon and what did they collect?",
                "Which Space Shuttle carried the Hubble Space Telescope into orbit?",
                "What was wrong with the Hubble mirror and when was it corrected?",
                "Is the Hubble Space Telescope still operating?",
            ],
            candidates=[
                _cand(1, 1111, "Apollo 11", "First crewed Moon landing, 16-24 July 1969.", 9001111),
                _cand(
                    2,
                    1112,
                    "Hubble Space Telescope",
                    "Space telescope launched into low Earth orbit in 1990.",
                    9001112,
                ),
            ],
            lookup_entries=[
                _lookup("Apollo 11", 1111, "First crewed Moon landing", 9001111),
                _lookup("Hubble Space Telescope", 1112, "Space telescope", 9001112),
            ],
            articles={
                1111: _article(
                    1111,
                    "Apollo 11",
                    9001111,
                    "Apollo 11 launched from Kennedy Space Center on 16 July 1969 with Neil Armstrong, Buzz Aldrin and Michael Collins. The lunar module Eagle landed in the Sea of Tranquility on 20 July 1969. Armstrong and Aldrin walked on the surface while Collins stayed in lunar orbit in the command module Columbia. They returned 21.5 kilograms of lunar material and splashed down in the Pacific Ocean on 24 July 1969.",
                ),
                1112: _article(
                    1112,
                    "Hubble Space Telescope",
                    9001112,
                    "The Hubble Space Telescope was launched in April 1990 by the Space Shuttle Discovery. Its main mirror had been ground incorrectly, which blurred the images. A servicing mission corrected the optics in December 1993. The telescope remains in operation alongside the James Webb Space Telescope, which was launched in 2021.",
                ),
            },
            claims=[
                {
                    "text": "The lunar module was called Eagle; Columbia was the command module.",
                    "match_title": "Apollo 11",
                    "material": True,
                    "is_key": True,
                },
                {
                    "text": "Only Armstrong and Aldrin walked on the Moon, while Collins stayed in lunar orbit.",
                    "match_title": "Apollo 11",
                    "material": True,
                    "is_key": True,
                },
                {
                    "text": "Hubble was launched in April 1990 by the Space Shuttle Discovery.",
                    "match_title": "Hubble Space Telescope",
                    "material": True,
                    "is_key": True,
                },
                {
                    "text": "The Hubble Space Telescope remains in operation.",
                    "match_title": "Hubble Space Telescope",
                    "material": True,
                    "is_key": True,
                },
            ],
            summary="Four statements in the text are wrong. The rest agrees with the two articles.",
            interpretation_label="Fact check of a text about Apollo 11 and Hubble",
            topics=["Apollo 11", "Hubble Space Telescope"],
        ),
    }


class ScriptedSmokeWikimedia:
    def __init__(self, fixture: SmokeFixture) -> None:
        self._fixture = fixture

    async def search(self, query: str, **_kwargs: Any) -> SearchResult:
        return SearchResult(
            query=query,
            route="action",
            candidates=tuple(self._fixture.candidates),
        )

    async def lookup_titles(self, titles: list[str], **_kwargs: Any) -> list[LookupEntry]:
        return list(self._fixture.lookup_entries)

    async def fetch_article(
        self,
        *,
        page_id: int | None = None,
        title: str | None = None,
        **_kwargs: Any,
    ) -> FetchResult:
        if page_id is not None and page_id in self._fixture.articles:
            art = self._fixture.articles[page_id]
            return FetchResult(article=art, raw_html=b"<html></html>")
        if title is not None:
            for art in self._fixture.articles.values():
                if art.title.lower() == title.lower():
                    return FetchResult(article=art, raw_html=b"<html></html>")
        raise WikimediaError("not_found", f"Article not in fixture: {page_id or title}")


def _extract_passages_by_title(messages: list[Any]) -> dict[str, str]:
    found: dict[str, str] = {}
    for msg in messages:
        content = str(getattr(msg, "content", msg))
        for m in re.finditer(r'<passage\s+label="(E\d+)"\s+title="([^"]+)"', content):
            label, title = m.group(1), m.group(2)
            found.setdefault(title.lower(), label)
    return found


def _extract_all_labels(messages: list[Any]) -> list[str]:
    labels: list[str] = []
    for msg in messages:
        content = str(getattr(msg, "content", msg))
        for m in re.finditer(r'<passage\s+label="(E\d+)"', content):
            lbl = m.group(1)
            if lbl not in labels:
                labels.append(lbl)
    return labels


def _extract_claim_numbers(messages: list[Any]) -> list[int]:
    nums: list[int] = []
    for msg in messages:
        content = str(getattr(msg, "content", msg))
        for m in re.finditer(r"(?m)^(?:\[|)(\d+)(?:\]|\.)\s+", content):
            n = int(m.group(1))
            if n not in nums:
                nums.append(n)
    return nums


class ScriptedSmokeGateway:
    def __init__(self, fixture: SmokeFixture) -> None:
        self._fixture = fixture

    def _build_payload(self, stage: str, call_key: str, messages: list[Any]) -> dict[str, Any]:
        fx = self._fixture
        if stage == "analyze" and call_key == "analyze:init":
            return {
                "question_type": "ambiguous_candidate" if fx.ambiguous else "simple",
                "ambiguity_suspected": fx.ambiguous,
                "subject_term": fx.subject_term,
                "candidate_titles": [fx.subject_term],
                "first_query": fx.first_query,
                "parts": list(fx.parts or []),
                "out_of_scope": False,
                "out_of_scope_reason": "",
            }
        if stage == "analyze" and call_key == "analyze:score":
            return {
                "context_resolves_it": not fx.ambiguous,
                "interpretations": fx.interpretations or [],
            }
        if stage == "pick_articles":
            return {
                "page_ids": [c.page_id for c in fx.candidates[:3] if c.page_id is not None],
                "reason": "Top matching smoke articles.",
            }
        if stage == "decompose":
            if fx.ambiguous and fx.interpretations and len(fx.interpretations) >= 2:
                return {
                    "sub_questions": [
                        {
                            "sq_id": "sq1",
                            "text": fx.interpretations[0]["label"],
                            "queries": [fx.interpretations[0]["label"]],
                        },
                        {
                            "sq_id": "sq2",
                            "text": fx.interpretations[1]["label"],
                            "queries": [fx.interpretations[1]["label"]],
                        },
                    ]
                }
            return {
                "sub_questions": [
                    {"sq_id": f"sq{i}", "text": text, "queries": [fx.first_query]}
                    for i, text in enumerate(fx.parts or [fx.subject_term], 1)
                ]
            }
        if stage == "decide":
            msg_text = " ".join(str(getattr(m, "content", m)) for m in messages)
            m_bud = re.search(r"Budget left:\s*searches=(\d+),\s*fetches=(\d+)", msg_text)
            searches_left = int(m_bud.group(1)) if m_bud else 0
            fetches_left = int(m_bud.group(2)) if m_bud else 0
            has_evidence = bool(re.search(r"Evidence labels collected so far:\s*\['E", msg_text))
            has_outcomes = "Article outcomes:\n- page_id=" in msg_text
            cand_ids = [
                int(x)
                for x in re.findall(
                    r"- page_id=(\d+)\s+title=", msg_text.split("Article outcomes:")[0]
                )
            ]
            # Never pick a page that is missing or lists several meanings.
            page_ids = [pid for pid in cand_ids if pid in fx.articles][:2] or [
                c.page_id for c in fx.candidates[:2] if c.page_id is not None
            ]
            if searches_left == 3 and not cand_ids:
                return {
                    "action": "search",
                    "query": fx.first_query,
                    "page_ids": [],
                    "coverage": [{"sq_id": "sq1", "status": "missing"}],
                    "reason": "Need candidate articles.",
                }
            if fetches_left == 3 and not has_outcomes and page_ids:
                return {
                    "action": "fetch",
                    "query": "",
                    "page_ids": page_ids,
                    "coverage": [{"sq_id": "sq1", "status": "missing"}],
                    "reason": "Need article text.",
                }
            return {
                "action": "finish",
                "query": "",
                "page_ids": [],
                "coverage": [
                    {
                        "sq_id": "sq1",
                        "status": "covered" if has_evidence else "missing",
                    }
                ],
                "reason": "Sufficient evidence collected or none available.",
            }
        if stage in {"write", "rewrite"}:
            by_title = _extract_passages_by_title(messages)
            all_labels = _extract_all_labels(messages)
            built_claims: list[dict[str, Any]] = []
            for cl in fx.claims or []:
                lbl = by_title.get(str(cl.get("match_title", "")).lower())
                if lbl is None and cl.get("fallback_title"):
                    lbl = by_title.get(str(cl["fallback_title"]).lower())
                if lbl is None and all_labels:
                    lbl = all_labels[0]
                ev_labels = [lbl] if lbl else []
                built_claims.append(
                    {
                        "sub_question_id": "sq1",
                        "text": str(cl["text"]),
                        "material": bool(cl.get("material", True)),
                        "is_key": bool(cl.get("is_key", False)),
                        "evidence_labels": ev_labels,
                    }
                )
            sections = [{"heading": "Overview", "claims": built_claims}] if built_claims else []
            return {
                "interpretation": fx.interpretation_label or fx.subject_term,
                "assumptions": ["Using retrieved English Wikipedia passages only."],
                "other_interpretations": list(fx.other_interpretations or []),
                "sections": sections,
                "gaps": list(fx.gaps or []),
                "summary": fx.summary,
                "topics": list(fx.topics or []),
            }
        if stage == "judge":
            claim_nos = _extract_claim_numbers(messages)
            return {
                "verdict": "pass",
                "claim_judgments": [
                    {"claim_no": n, "verdict": "supported", "note": "Supported by cited passage."}
                    for n in claim_nos
                ],
                "sub_question_coverage": [{"sq_id": "sq1", "status": "covered"}],
                "missing_aspects": [],
                "suggested_queries": [],
                "summary": "All cited claims supported.",
            }
        msg = f"Unexpected stage/call_key in ScriptedSmokeGateway: {stage}/{call_key}"
        raise ValueError(msg)

    async def invoke_structured(
        self,
        *,
        stage: str,
        schema: type[Any],
        messages: list[Any],
        call_key: str = "call-0",
        **_kwargs: Any,
    ) -> GatewayResult[Any]:
        payload = self._build_payload(stage, call_key, messages)
        parsed = schema.model_validate(payload)
        return GatewayResult(
            parsed=parsed,
            model_spec="scripted:smoke-v1",
            provider="scripted",
            model_name="smoke-v1",
            fallback_from=None,
            tokens=TokenUsage(input_tokens=40, output_tokens=25),
            cost_usd=Decimal("0.000100"),
            pricing_version="smoke-v1",
            latency_ms=2,
            attempts=1,
        )
