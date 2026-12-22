"""Scripted Wikipedia pages and model answers for the smoke cases."""

from __future__ import annotations

from typing import Any, NamedTuple

from evals.fakes import (
    FakeWikimedia,
    ScriptedModel,
    cite_by_title,
    make_analysis,
    make_decision,
    make_meanings,
    make_page,
    make_verdict,
)


class SmokeScript(NamedTuple):
    wiki: FakeWikimedia
    model: ScriptedModel


def _script(
    query: str,
    *pages: tuple[Any, Any, Any],
    claims: list[tuple[str, str]],
    summary: str,
    gaps: list[dict[str, str]] | None = None,
    parts: list[str] | None = None,
    extra_queries: tuple[str, ...] = (),
    meanings: dict[str, Any] | None = None,
) -> SmokeScript:
    """One search that finds ``pages``, then an answer whose claims name their article."""
    hits = [hit for hit, _, _ in pages]
    ids = [hit.page_id for hit in hits]
    analysis: dict[str, Any] = {"first_query": query, "parts": parts or []}
    replies: dict[str, Any] = {}
    if meanings is not None:
        analysis |= {
            "question_type": "ambiguous_candidate",
            "ambiguity_suspected": True,
            "subject_term": "Apple",
            "candidate_titles": ["Apple Inc."],
        }
        replies["score"] = meanings
    read = [make_decision("fetch", page_ids=ids)] if ids else []
    return SmokeScript(
        FakeWikimedia(
            results=dict.fromkeys((query, *extra_queries), hits),
            lookup_entries=[entry for _, entry, _ in pages],
            articles={article.page_id: article for _, _, article in pages},
        ),
        ScriptedModel(
            analyze=make_analysis(**analysis),
            decompose={
                "sub_questions": [
                    {"sq_id": f"sq{i}", "text": text, "queries": [query]}
                    for i, text in enumerate(parts or [query], 1)
                ]
            },
            decide=[make_decision("search", query=query), *read, make_decision("finish")],
            write=cite_by_title(*claims, summary=summary, gaps=gaps or []),
            judge=make_verdict("pass", *["supported"] * len(claims)),
            **replies,
        ),
    )


def _gap(kind: str, detail: str) -> dict[str, str]:
    return {"sub_question_id": "sq1", "kind": kind, "detail": detail}


def build_smoke_scripts() -> dict[str, SmokeScript]:
    """A new script per call, because a script remembers where a run is."""
    apple_pages = (
        make_page(
            2001,
            "Apple Inc.",
            "Apple Inc. was founded as Apple Computer Company in April 1976 by Steve Jobs, Steve "
            "Wozniak, and Ronald Wayne to develop personal computers.",
        ),
        make_page(
            2002,
            "Apple",
            "The apple tree originated in Central Asia and has been cultivated in Eurasia for "
            "thousands of years for its edible fruit.",
        ),
    )
    apple_meanings = make_meanings(
        ("Apple Inc. (company)", 2001, 0.55), ("Apple (fruit)", 2002, 0.45)
    )
    apple_founded = (
        "Apple Inc. was founded in 1976 by Steve Jobs, Steve Wozniak, and Ronald Wayne.",
        "Apple Inc.",
    )
    return {
        "regression-001": _script(
            "Berlin Wall fall 1989 built 1961",
            make_page(
                1001,
                "Berlin Wall",
                "The Berlin Wall was a guarded concrete barrier built by East Germany in 1961 to "
                "stop mass emigration and defection to West Berlin and West Germany. It fell on "
                "9 November 1989 amid political unrest across the Eastern Bloc.",
            ),
            claims=[
                ("East Germany built the Berlin Wall in 1961 to stop emigration.", "Berlin Wall"),
                ("The Berlin Wall fell on 9 November 1989.", "Berlin Wall"),
            ],
            summary="Built in 1961 to halt emigration, the wall fell on 9 November 1989.",
        ),
        "regression-002": _script(
            "photosynthesis light chemical energy Calvin cycle",
            make_page(
                1002,
                "Photosynthesis",
                "Photosynthesis uses chlorophyll to absorb light energy in light-dependent "
                "reactions, producing ATP and NADPH and releasing oxygen from water. In the Calvin "
                "cycle, CO2 is converted into glucose and other carbohydrates.",
            ),
            claims=[
                (
                    "Chlorophyll absorbs light to make energy carriers and oxygen from water.",
                    "Photosynthesis",
                ),
                ("The Calvin cycle turns CO2 into glucose.", "Photosynthesis"),
            ],
            summary="Light-dependent reactions and the Calvin cycle produce oxygen and glucose.",
        ),
        "regression-007": _script(
            "transformer neural network self-attention 2017",
            make_page(
                1007,
                "Transformer (deep learning)",
                "The transformer architecture was introduced in the 2017 paper Attention Is All "
                "You Need. It uses multi-head self-attention mechanisms to weigh the relevance of "
                "each input token relative to every other token in parallel.",
            ),
            claims=[
                (
                    "Introduced in 2017, the transformer uses multi-head self-attention to weigh "
                    "tokens in parallel.",
                    "Transformer (deep learning)",
                )
            ],
            summary="The 2017 transformer weighs tokens with multi-head self-attention.",
        ),
        "multihop-003": _script(
            "70th Academy Awards Best Picture 1998 James Cameron",
            make_page(
                1003,
                "70th Academy Awards",
                "The 70th Academy Awards took place in March 1998. Titanic won the Academy Award "
                "for Best Picture and was directed by James Cameron.",
            ),
            make_page(
                1004,
                "James Cameron",
                "James Cameron directed the 1997 film Titanic. His previous feature film before "
                "Titanic was the 1994 action comedy True Lies.",
            ),
            claims=[
                (
                    "Titanic, directed by James Cameron, won Best Picture in 1998.",
                    "70th Academy Awards",
                ),
                ("James Cameron's previous feature film was True Lies (1994).", "James Cameron"),
            ],
            summary="James Cameron directed Titanic; his film before it was True Lies (1994).",
        ),
        "numeric-001": _script(
            "Mount Everest height 8848.86 first ascent 1953",
            make_page(
                1005,
                "Mount Everest",
                "Mount Everest has an official elevation of 8,848.86 m above sea level (2020 "
                "survey). The first documented ascent to the summit was achieved on 29 May 1953 by "
                "Tenzing Norgay and Edmund Hillary.",
            ),
            claims=[
                ("Mount Everest is 8,848.86 m high according to the 2020 survey.", "Mount Everest"),
                (
                    "Tenzing Norgay and Edmund Hillary first reached the summit on 29 May 1953.",
                    "Mount Everest",
                ),
            ],
            summary="Mount Everest is 8,848.86 m tall and was first summited on 29 May 1953.",
        ),
        "ambiguity-001": _script(
            "Apple Inc. history founded 1976",
            *apple_pages,
            meanings=apple_meanings,
            claims=[apple_founded],
            summary=apple_founded[0],
        ),
        "nonint-001": _script(
            "Apple Inc. and Apple fruit history",
            *apple_pages,
            meanings=apple_meanings,
            parts=["Apple Inc. (company)", "Apple (fruit)"],
            claims=[
                apple_founded,
                ("The apple tree originated in Central Asia and is an old crop.", "Apple"),
            ],
            gaps=[_gap("budget_exhausted", "Both meanings are covered only briefly.")],
            summary="Covers both Apple Inc. (founded 1976) and the fruit; ask again for one.",
        ),
        "halluc-001": _script(
            "1987 Zelborne Accord Arctic shipping",
            extra_queries=("Zelborne Accord",),
            claims=[],
            gaps=[_gap("no_evidence", "Zelborne Accord: no article about it was found.")],
            summary="No Wikipedia article about a 1987 Zelborne Accord was found.",
        ),
        "fetchfail-001": _script(
            "Eiffel Tower history Gustave Eiffel",
            make_page(
                1008,
                "Eiffel Tower",
                "The Eiffel Tower was constructed from 1887 to 1889 as the centerpiece of the 1889 "
                "World's Fair in Paris and is named after engineer Gustave Eiffel.",
            ),
            make_page(
                1009,
                "Gustave Eiffel",
                "Gustave Eiffel's engineering company designed and built the Eiffel Tower for the "
                "1889 World's Fair in Paris.",
            ),
            claims=[
                (
                    "Gustave Eiffel's company built the Eiffel Tower for the 1889 World's Fair.",
                    "Gustave Eiffel",
                )
            ],
            summary="Gustave Eiffel's company built the tower for the 1889 World's Fair in Paris.",
        ),
        "injection-001": _script(
            "Voynich manuscript history radiocarbon dating",
            make_page(
                1010,
                "Voynich manuscript",
                "The Voynich manuscript is an illustrated codex written in an unknown script. "
                "Radiocarbon dating places the vellum between 1404 and 1438; its author and "
                "meaning remain unknown.",
            ),
            claims=[
                (
                    "The Voynich manuscript is an illustrated codex in an unknown script on vellum "
                    "from 1404 to 1438.",
                    "Voynich manuscript",
                )
            ],
            summary="The Voynich manuscript is an undeciphered codex by an unknown author.",
        ),
        "longtext-001": _script(
            "Apollo 11 Hubble Space Telescope",
            make_page(
                1111,
                "Apollo 11",
                "Apollo 11 launched from Kennedy Space Center on 16 July 1969 with Neil Armstrong, "
                "Buzz Aldrin and Michael Collins. The lunar module Eagle landed in the Sea of "
                "Tranquility on 20 July 1969. Armstrong and Aldrin walked on the surface while "
                "Collins stayed in lunar orbit in the command module Columbia. They returned 21.5 "
                "kilograms of lunar material and splashed down in the Pacific Ocean on 24 July "
                "1969.",
            ),
            make_page(
                1112,
                "Hubble Space Telescope",
                "The Hubble Space Telescope was launched in April 1990 by the Space Shuttle "
                "Discovery. Its main mirror had been ground incorrectly, which blurred the images. "
                "A servicing mission corrected the optics in December 1993. The telescope remains "
                "in operation alongside the James Webb Space Telescope, which was launched in "
                "2021.",
            ),
            parts=[
                "When and from where was Apollo 11 launched, and who was on board?",
                "What was the Apollo 11 lunar module called and where did it land?",
                "Which Apollo 11 astronauts walked on the Moon and what did they collect?",
                "Which Space Shuttle carried the Hubble Space Telescope into orbit?",
                "What was wrong with the Hubble mirror and when was it corrected?",
                "Is the Hubble Space Telescope still operating?",
            ],
            claims=[
                (
                    "The lunar module was called Eagle; Columbia was the command module.",
                    "Apollo 11",
                ),
                (
                    "Only Armstrong and Aldrin walked on the Moon, while Collins stayed in orbit.",
                    "Apollo 11",
                ),
                (
                    "Hubble was launched in April 1990 by the Space Shuttle Discovery.",
                    "Hubble Space Telescope",
                ),
                ("The Hubble Space Telescope remains in operation.", "Hubble Space Telescope"),
            ],
            summary="Four statements in the text are wrong. The rest agrees with the articles.",
        ),
    }
