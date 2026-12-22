"""Readable text from Wikipedia pages, checked against shapes taken from real ones."""

from __future__ import annotations

import pytest

from wikiwoowoo.indexing.chunker import CHUNK_TARGET_MAX, chunk_sections
from wikiwoowoo.sources.extractor import (
    ExtractedArticle,
    ExtractedSection,
    ExtractionError,
    build_anchor_url,
    extract_parsoid_html,
    extract_textextracts,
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


def test_article_text_keeps_content_and_drops_page_furniture() -> None:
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


def test_revision_must_match_and_long_tables_are_cut() -> None:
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

    # Only the first 50 rows are kept.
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


def test_long_articles_are_cut_and_plain_text_is_the_backup() -> None:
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
