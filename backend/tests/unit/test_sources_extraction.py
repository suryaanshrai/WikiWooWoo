"""Readable-text rules checked against shapes taken from real Parsoid pages."""

from __future__ import annotations

import pytest

from wikiwoowoo.indexing.chunker import CHUNK_TARGET_MAX, chunk_sections
from wikiwoowoo.sources.extractor import ExtractedArticle, ExtractedSection, extract_parsoid_html

pytestmark = pytest.mark.unit


def _extract(body: str, title: str = "T") -> ExtractedArticle:
    return extract_parsoid_html(
        f'<html><body><section data-mw-section-id="0">{body}</section></body></html>',
        page_id=1,
        rev_id=2,
        title=title,
        canonical_url="https://en.wikipedia.org/wiki/T",
    )


def _lead(body: str) -> str:
    return _extract(body).sections[0].text


def test_inline_markup_does_not_insert_spaces() -> None:
    # Jupiter / Marie Curie leads: every link used to be padded with spaces.
    assert (
        _lead(
            '<p>Jupiter is the fifth planet from the <a href="./Sun">Sun</a>, larger than '
            '<a href="./Saturn">Saturn</a>\'s disc and <a href="./N">naturalised</a>-French\n'
            "(778.5&nbsp;<abbr>Gm</abbr>).</p>"
        )
        == "Jupiter is the fifth planet from the Sun, larger than Saturn's disc and "
        "naturalised-French (778.5 Gm)."
    )


def test_exponents_stay_distinct_from_the_base_number() -> None:
    assert (
        _lead(
            "<p>Mass 1.898 × 10<sup>27</sup> kg, 6 km<sup>2</sup>, CO<sub>2</sub>, 2<sup>n</sup>, "
            "20<sup>th</sup> century, Na<sup>+</sup>.</p>"
        )
        == "Mass 1.898 × 10^27 kg, 6 km^2, CO2, 2^n, 20th century, Na+."
    )


def test_stacked_label_is_not_glued_to_the_formula_above_it() -> None:
    # {{underset}} on the Photosynthesis page.
    stacked = (
        '<span><span style="display:block;padding:0">CO<sub>2</sub></span>'
        '<span style="display: block">carbon<br/>dioxide</span></span>'
    )
    math = '<math data-mw=\'{"body":{"extsrc":"a^2"}}\'></math>'
    assert _lead(f"<p>{stacked} + {math}, so</p>") == "CO2 carbon dioxide + $a^2$, so"


def test_infobox_and_hatnote_drop_footnotes_and_separate_list_items() -> None:
    ref = '<sup class="mw-ref reference"><a><span>[</span>5<span>]</span></a></sup>'
    article = _extract(
        f'<div class="hatnote">See <a>Foo</a>.{ref}</div>'
        '<table class="infobox"><tbody>'
        f"<tr><th>Eccentricity</th><td>0.0489{ref}</td></tr>"
        '<tr><th>Children</th><td><div class="plainlist"><ul><li><a>Irène</a></li>'
        "<li><a>Ève</a></li></ul></div></td></tr>"
        "<tr><th>Moons</th><td>115 (as of 2026<sup class='noprint'>[update]</sup>)</td></tr>"
        "</tbody></table><p>Lead.</p>"
    )
    assert article.hatnotes == ("See Foo.",)
    assert article.sections[1].text == (
        "Eccentricity: 0.0489\nChildren: Irène, Ève\nMoons: 115 (as of 2026)"
    )


def test_table_rowspan_colspan_and_two_line_header_keep_every_value_labelled() -> None:
    # Shape of "List of tallest buildings": Height spans m/ft, tied rows share rank and height.
    text = _lead(
        '<table class="wikitable"><caption>Tallest</caption><thead>'
        '<tr><th rowspan="2">Rank</th><th rowspan="2">Building</th><th colspan="2">Height</th></tr>'
        "<tr><th>m</th><th>ft</th></tr></thead><tbody>"
        '<tr><td rowspan="2">8</td><td>Guangzhou CTF</td><td rowspan="2">530</td>'
        '<td rowspan="2">1,739</td></tr>'
        "<tr><td>Tianjin CTF</td></tr>"
        '<tr><td></td><td>Planned Tower</td><td colspan="2">TBA</td></tr>'
        "</tbody></table>"
    )
    assert text.splitlines() == [
        "Tallest",
        "Rank: 8; Building: Guangzhou CTF; Height m: 530; Height ft: 1,739",
        "Rank: 8; Building: Tianjin CTF; Height m: 530; Height ft: 1,739",
        "Building: Planned Tower; Height m: TBA",
    ]


def test_long_table_says_that_rows_were_left_out() -> None:
    rows = "".join(f"<tr><td>r{i}</td></tr>" for i in range(70))
    text = _lead(f'<table class="wikitable"><tr><th>K</th></tr>{rows}</table>')
    assert text.splitlines()[-1] == "(Table shortened: 50 of 70 rows kept.)"


def test_absurd_spans_do_not_blow_up() -> None:
    text = _lead(
        '<table class="wikitable"><tr><td rowspan="99999999" colspan="99999999">a</td></tr>'
        '<tr><td rowspan="x">b</td></tr></table>'
    )
    assert "a" in text and "b" in text


def test_containers_loose_text_and_code_keep_their_flow() -> None:
    text = _lead(
        "Loose <b>lead</b> text.<div>A <i>quoted</i> line.</div>"
        '<div class="mw-highlight"><pre><span>def</span> <span>f</span>():\n'
        "    <span>return</span> 1</pre></div>"
        "<ul><li>Won the <a>Nobel Prize</a>, twice<ul><li>1903</li></ul></li></ul>"
        "<dl><dd><table class='wikitable'><tr><th>Y</th></tr><tr><td>1</td></tr></table></dd></dl>"
    )
    assert text.split("\n\n") == [
        "Loose lead text.",
        "A quoted line.",
        "def f():\n    return 1",
        "- Won the Nobel Prize, twice\n  - 1903",
        "Y: 1",
    ]


def _section(text: str) -> ExtractedSection:
    return ExtractedSection(
        section_id=0, path=("T",), level=1, anchor=None, anchor_verified=True, text=text
    )


def test_long_paragraph_is_not_broken_into_one_paragraph_per_sentence() -> None:
    para = " ".join(f"Sentence {i} says that the river is long." for i in range(120))
    chunks = chunk_sections([_section(para)]).chunks
    assert len(chunks) > 1
    assert all("\n" not in c.text for c in chunks)
    assert chunks[0].text in para


def test_table_rows_are_never_split_between_chunks() -> None:
    row = "Rank: {i}; Building: Tower {i}; Notes: Opened late. Tallest in its city. City: C{i}"
    rows = [row.format(i=i) for i in range(60)]
    chunks = chunk_sections([_section("\n".join(rows))]).chunks
    assert len(chunks) > 1
    for r in rows:
        assert any(r in c.text for c in chunks), r
    # The overlap must not start with half a row: its values would lose the building's name.
    assert all(line in rows for c in chunks for line in c.text.splitlines())
    assert all(c.token_count <= CHUNK_TARGET_MAX for c in chunks)
