# Article extraction: from Wikipedia to clean sectioned text

Status: draft v0.1 (2026-12-21). Inputs come from the fetch defined in `recommendation.md` section 5. The output feeds section-based chunking and indexing (user design: "chunk based on sections (headers) of the page first, then split large chunks with overlap", `../00-frd/proposed-design.md`).

Requirements served: FR-2 (extract readable text, store passages with title and URL), FR-4 (citations with title + URL, ideally section), FR-12 (store revision so reuse is checkable), NFR-4 (extraction failures are visible), SEC-3 (article text is untrusted data).

## 1. Decision

**Parse Parsoid HTML from `GET /w/rest.php/v1/revision/{rev_id}/html` into a list of sections, each with a heading path, a URL anchor and clean text. Use TextExtracts plaintext only as a fallback. Do not parse wikitext.**

| Source format | How obtained | Section hierarchy | Anchors for deep links | Infobox / tables | Math | Templates expanded | Verdict |
|---|---|---|---|---|---|---|---|
| **Parsoid HTML** (chosen) | REST `/v1/revision/{id}/html` | Nested `<section data-mw-section-id>` with `<h2..h6>` | Heading `id` attribute is the exact fragment (`id="Etymology"`, duplicates get `_2`) | Explicit classes (`infobox`, `wikitable`, `navbox`) so we can keep or drop each | TeX source in `data-mw` (`"extsrc":"a^2 + b^2 = c^2 ."`) | Yes | Best fidelity; ~2.7 MB raw / 0.43 MB gzip for the longest articles |
| TextExtracts plaintext (fallback) | Action API `prop=extracts&explaintext&exsectionformat=wiki` | `== H ==`, `=== H ===` markers | Must be derived from heading text; approximate | Tables and infobox removed | Flattened (`a2+b2=c2`) | Yes | Small and simple, but lossy; extension "not actively maintained" |
| Wikitext | Action API `prop=revisions&rvprop=content` + `mwparserfromhell` | `==` markers | Derived; approximate | Raw template calls (`{{Infobox ...}}`) | Raw TeX | **No** (`{{convert}}`, `{{lang}}` etc. stay unresolved) | Not recommended |
| `action=parse` HTML (legacy parser) | Action API `action=parse&prop=text` | Flat headings, no section wrappers | Heading ids present | Classes present | Rendered MathML/SVG | Yes | Works, but no section wrappers; `parser=parsoid` variant equals REST HTML with extra JSON overhead |
| Third-party Markdown (Jina, Firecrawl) | External service | `#` headings | Lost | Partial | Varies | Yes | Rejected in `comparison.md` |

Evidence: measurements in `comparison.md` section 3.1; [REST API reference](https://www.mediawiki.org/wiki/API:REST_API/Reference); [Extension:TextExtracts](https://www.mediawiki.org/wiki/Extension:TextExtracts); Parsoid HTML spec version 2.8.0 announced in the response `content-type` profile (`https://www.mediawiki.org/wiki/Specs/HTML/2.8.0`). `mwparserfromhell` is maintained (0.7.3, 2026-12-09, PyPI JSON API) but cannot expand templates, which is the reason wikitext is rejected.

## 2. Parsoid HTML structure we rely on

Measured on "United States" (rev 1392658324), "Apple" and "Pythagorean theorem":

| Element | Example | Use |
|---|---|---|
| Revision | `<html about="//en.wikipedia.org/wiki/Special:Redirect/revision/1392658324">`, header `content-revision-id` | Verify `rev_id` |
| Page id | `<meta property="mw:pageId" content="3434750"/>` | Verify `page_id` |
| Canonical title | `<link rel="dc:isVersionOf" href="//en.wikipedia.org/wiki/United_States"/>` | URL |
| Disambiguation | `<meta property="mw:PageProp/disambiguation"/>` | Refuse to ingest |
| Lead section | `<section data-mw-section-id="0">` with no heading | Path = `[title]`, anchor = none |
| Sections | `<section data-mw-section-id="2"><h2 id="History">History</h2> ... <section data-mw-section-id="3"><h3 id="Indigenous_peoples">` | Nesting gives hierarchy; `id` gives anchor |
| Duplicate headings | `id="History_2"` under External links | Anchors are already unique |
| Footnote markers | `<sup class="mw-ref reference">` (777 in "United States") | Drop |
| Reference lists | `<div class="mw-references-wrap"><ol class="mw-references references">` | Drop |
| Infobox | `<table class="infobox ib-country vcard">` | Keep as key-value text (section 4) |
| Navboxes | `class="navbox"`, `role="navigation"` | Drop |
| Hatnotes | `<div class="hatnote">` ("For other uses, see ...") | Drop from text; keep as article metadata (useful for ambiguity) |
| Figures | `<figure>` with `<figcaption>` (40 in "United States") | Drop in v1 (Decision 3) |
| Inline styles | `<style>`, `<link rel="mw-deduplicated-inline-style">` | Drop |
| Empty transclusion markers | `<span class="mw-empty-elt">` | Drop |
| Math | `<math class="mwe-math-element" data-mw='{"name":"math",...,"body":{"extsrc":"a^2 + b^2 = c^2 ."}}'>` | Replace with `$<TeX>$` |

## 3. What to keep and what to drop

| Content | Keep? | Rule | Why |
|---|---|---|---|
| Lead (section 0) | Keep | Path `[Title]`, no anchor | Highest-value summary |
| Body prose (`p`, `blockquote`, `dl`) | Keep | Plain text, whitespace collapsed | Evidence |
| Lists (`ul`, `ol`) | Keep | One line per item, `- ` prefix (or `1. `), nested items indented two spaces | Lists often hold facts |
| Infobox | Keep, as its own pseudo-section | Path `[Title, "Infobox"]`, anchor none, lines `Label: value` | Many factual questions ("When was Apple Inc. founded?") are answered there; but it is not prose, so keep it separate (Decision 1) |
| Data tables (`table.wikitable`) | Keep, linearised | Each row as `Header1: v1; Header2: v2`; caption as first line; cap 50 rows per table; mark `has_table=true` | Tables carry facts; linearised rows embed better than grids |
| Layout / other tables | Drop | Any `table` without `wikitable` or `infobox` class | Usually layout, sidebars, charts |
| Math | Keep | `$TeX$` from `data-mw.body.extsrc` | Retains formulas TextExtracts destroys |
| `pre`, `code`, `syntaxhighlight` | Keep | Verbatim | Technical articles |
| Footnote markers `[1]` | Drop | `sup.reference`, `.mw-ref` | Noise in embeddings |
| References, Notes, Sources, Citations, Works cited, Bibliography, Further reading, External links, See also | Drop whole sections (and their subsections) | Match normalised heading text | Not evidence; lists of links |
| Navboxes, sidebars, side boxes, maintenance banners | Drop | `.navbox`, `[role=navigation]`, `.sidebar`, `.side-box`, `.metadata`, `.ambox`, `.noprint` | Navigation noise |
| Hatnotes | Drop from text, store in `article.hatnotes[]` | `.hatnote` | Signals ambiguity, not evidence |
| Figures and captions | Drop (v1) | `figure` | Low value, noise |
| Short description template | Drop from text | `.shortdescription` | Already stored from the search `description` |
| Coordinates, audio, galleries | Drop | `.geo`, `.gallery`, media elements | Noise |

All kept text is still **untrusted** (SEC-3): it is stored and later shown to the LLM only inside delimited data blocks; extraction never interprets it.

## 4. Section hierarchy and anchors (FR-4)

- Walk `section[data-mw-section-id]` elements in document order. A section's heading is its first child `h2`..`h6`. Its **level** is the heading number. Its **path** is the list of ancestor headings: `["United States", "History", "Indigenous peoples"]`.
- A section's `text` holds only its **own** direct content, not its subsections. Subsections become their own entries. This keeps chunks focused and citations precise; the path keeps the context.
- `anchor` is the heading's `id` attribute verbatim. The deep link is `canonical_url + "#" + anchor`. Browsers percent-encode non-ASCII characters themselves; when storing a ready-made link, percent-encode with `urllib.parse.quote(anchor, safe="_.-:()~,")` style rules. Lead and Infobox have `anchor = null` and link to the article top.
- Negative `data-mw-section-id` values mark pseudo-sections produced by templates; treat their content as part of the enclosing real section and never as a new heading.
- Sections with empty text after cleaning are kept in the list only if they have subsections (so paths stay intact) and are skipped by the chunker.
- **Fallback (TextExtracts):** split on lines matching `^(={2,6}) (.+?) \1$`; level = number of `=`; anchor = heading text with spaces replaced by `_`. Mark `anchor_verified = false`, because headings containing templates or duplicates may not match the real `id`. Citations from unverified anchors link to the article top plus the section name in text.

## 5. Size limits for very long articles

Longest articles are a few hundred KB of wikitext ("United States": 389,011 bytes wikitext, 2.72 MB Parsoid HTML, ~94k characters of prose in TextExtracts).

| Limit | Default | Behaviour |
|---|---|---|
| `MAX_ARTICLE_WIKITEXT_BYTES` (pre-download gate, from search `length`) | 1,000,000 | Larger: `fetch.skipped` reason `too_large`, no budget used |
| `MAX_HTML_BYTES` (streamed) | 10,000,000 raw | Abort download: `fetch.failed` reason `too_large` |
| `MAX_ARTICLE_TEXT_CHARS` (after cleaning) | 200,000 | Keep sections in document order until the cap; set `truncated=true` on the article and emit an `article.truncated` note in the run timeline |
| `MAX_TABLE_ROWS` | 50 per table | Extra rows dropped, `table_truncated=true` |
| `MAX_CHUNKS_PER_ARTICLE` | 400 | Guards embedding cost (MU-2); chunker stops and marks `truncated` |

Parsing 2.7 MB of HTML is CPU work; run it in a thread (`asyncio.to_thread`) so the event loop that streams run events (FR-5) stays responsive.

## 6. Output schema

Stored per article (Postgres; table design belongs to the data-model doc). Chunks reference `article_id` + `section.anchor` + `section.path`.

```json
{
  "article_id": "enwiki:3434750",
  "page_id": 3434750,
  "rev_id": 1392658324,
  "rev_timestamp": "2026-12-21T08:50:09Z",
  "title": "United States",
  "url": "https://en.wikipedia.org/wiki/United_States",
  "permalink": "https://en.wikipedia.org/w/index.php?oldid=1392658324",
  "description": "<short description from the search result>",
  "license": "CC BY-SA 4.0",
  "extraction_source": "parsoid",
  "extractor_version": "2",
  "content_sha256": "…",
  "hatnotes": ["<hatnote text, e.g. 'For other uses, see ...'>"],
  "truncated": false,
  "sections": [
    {
      "section_id": 0,
      "path": ["United States"],
      "level": 1,
      "anchor": null,
      "anchor_verified": true,
      "text": "The United States of America (USA), also known as ...",
      "has_table": false
    },
    {
      "section_id": null,
      "path": ["United States", "Infobox"],
      "level": 2,
      "anchor": null,
      "anchor_verified": true,
      "text": "Capital: ...\nLargest city: ...\n...",
      "has_table": true
    },
    {
      "section_id": 3,
      "path": ["United States", "History", "Indigenous peoples"],
      "level": 3,
      "anchor": "Indigenous_peoples",
      "anchor_verified": true,
      "text": "<cleaned prose of this subsection only>",
      "has_table": false
    }
  ]
}
```

`article_id` uses the stable `page_id`, so a re-fetch of a newer revision replaces the same article (FR-12, `recommendation.md` section 7).

Chunking guidance for the indexing doc: split each section's `text` on paragraph boundaries first; split further only above the size limit (state the unit as **tokens**, the design's "512" is ambiguous); prefix each chunk's embedding text with `Title > Section > Subsection` so short chunks keep their context.

## 7. Illustrative extractor (not run; shows the approach)

Library choice: `selectolax` (Lexbor engine, 1.0.2 released 2026-10-22 per PyPI JSON API) is fast on multi-megabyte HTML. `lxml` or BeautifulSoup would work too (Decision 2).

```python
import json
from selectolax.lexbor import LexborHTMLParser

DROP = ("style, link, meta, sup.reference, .mw-ref, .mw-empty-elt, .hatnote, .navbox, "
        "[role=navigation], .sidebar, .side-box, .metadata, .ambox, .noprint, "
        ".shortdescription, figure, .mw-references-wrap, .gallery, .geo")
SKIP = {"see also", "notes", "references", "sources", "citations", "works cited",
        "bibliography", "further reading", "external links"}

def rows(table, limit=50):
    out = []
    for tr in table.css("tr")[:limit]:
        cells = [c.text(separator=" ", strip=True) for c in tr.css("th, td")]
        out.append(": ".join(cells[:2]) if table.css_matches(".infobox") else "; ".join(cells))
    return "\n".join(c for c in out if c)

def extract(html: str, title: str) -> list[dict]:
    tree = LexborHTMLParser(html)
    for m in tree.css("math[data-mw]"):
        m.replace_with(" $" + json.loads(m.attributes["data-mw"])["body"]["extsrc"] + "$ ")
    infobox = tree.css_first("table.infobox")
    sections = [{"path": [title, "Infobox"], "anchor": None, "text": rows(infobox)}] if infobox else []
    for node in tree.css(DROP + ", table.infobox, table:not(.wikitable)"):
        node.decompose()
    path, skip_below = [title], None
    for sec in tree.css("section[data-mw-section-id]"):
        if int(sec.attributes["data-mw-section-id"]) < 0:
            continue  # pseudo-section: its text is collected by the parent below
        h = next((c for c in sec.iter() if c.tag in {"h2", "h3", "h4", "h5", "h6"}), None)
        level = int(h.tag[1]) if h else 1
        name = h.text(strip=True) if h else title
        if skip_below is not None and level > skip_below:
            continue  # subsection of a dropped section
        skip_below = level if name.lower() in SKIP else None
        if skip_below is not None:
            continue
        path = path[: level - 1] + [name] if h else [title]
        parts = []
        for child in sec.iter():  # direct children only; nested sections handled on their own
            if child.tag in {"section", "h2", "h3", "h4", "h5", "h6"}:
                continue
            if child.tag == "table":
                parts.append(rows(child))
            elif child.tag in {"ul", "ol"}:
                parts.extend("- " + li.text(separator=" ", strip=True) for li in child.css("li"))
            else:
                parts.append(child.text(separator=" ", strip=True))
        sections.append({"path": path, "anchor": h.attributes.get("id") if h else None,
                         "text": "\n".join(p for p in parts if p)})
    return sections
```

Known simplifications in the sketch: nested lists are flattened, pseudo-section text is skipped instead of merged, and `rows()` is naive for `rowspan`/`colspan`. The real extractor needs golden-file tests on a handful of fixed revisions (a country, a disambiguation page, a math article, a list-heavy article, a short stub) so changes to Parsoid output are caught.

## 8. Failure handling during extraction (NFR-4)

| Situation | Outcome |
|---|---|
| HTML parses but zero non-empty sections | Try TextExtracts fallback within the same fetch unit (`recommendation.md` section 5); if still empty, `fetch.failed` reason `empty_content` |
| Parser exception | Same as above, reason `parse_error`; log revision id for a regression fixture |
| `mw:pageId` or revision mismatch | `fetch.failed` reason `upstream_error` (do not store mismatched content) |
| Disambiguation meta tag found after download | Do not store; `fetch.failed` reason `disambiguation` (budget already used, per Decision 1 in `recommendation.md`) |
| Truncation | Store, set `truncated=true`, emit `article.truncated` note; the answer's gap list mentions it if the cited material may be in the dropped part |

## Open questions

1. Should captions of figures be kept as text? They sometimes hold facts (dates, places) but add noise. v1 drops them.
2. Do we need the article's hatnotes in the clarification step (FR-7)? They name alternative meanings ("For other uses, see ...") without a search, but only after a fetch.
3. How should quotes from tables be cited? Linearised rows cite the section anchor; there is no anchor for individual tables.
4. Which token limit and overlap does the chunker use? Owned by the indexing doc; this doc only fixes the section unit and the context prefix.

## Decisions needed

1. **Infobox handling.**
   - (a) Keep as a separate "Infobox" pseudo-section of `Label: value` lines.
   - (b) Drop infoboxes entirely.
   - (c) Merge infobox lines into the lead section.
   - **Recommendation: (a).** Infoboxes answer many factual questions; keeping them separate stops them diluting lead-section embeddings and makes citations honest ("Infobox").
2. **HTML parser library.**
   - (a) `selectolax` (Lexbor): fastest, small API.
   - (b) `lxml`: fast, full XPath, heavier API.
   - (c) BeautifulSoup + lxml: most familiar, slowest on 2.7 MB pages.
   - **Recommendation: (a).**
3. **Figures and captions.**
   - (a) Drop in v1.
   - (b) Keep captions as a line `Image: <caption>` in their section.
   - **Recommendation: (a)**, revisit if evals show missed facts.
4. **Data tables.**
   - (a) Linearise `wikitable` rows (cap 50 rows per table).
   - (b) Drop all tables.
   - (c) Keep tables as Markdown grids.
   - **Recommendation: (a).** Row-wise text embeds and retrieves better than grids, and the cap bounds cost.
5. **Truncation policy for very long articles.**
   - (a) Keep sections in document order up to 200,000 characters, mark truncated.
   - (b) Keep the lead plus the sections whose headings best match the run's question, up to the cap.
   - (c) No cap.
   - **Recommendation: (a)** for v1: deterministic and shared-collection friendly (the article is reused by other runs with other questions). (b) would make stored content depend on the first asker.
