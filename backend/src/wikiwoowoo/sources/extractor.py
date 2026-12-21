"""Parsoid HTML and TextExtracts article extraction (09-sources/extraction.md, D-32)."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import quote

from selectolax.lexbor import LexborHTMLParser, LexborNode

EXTRACTOR_VERSION = "2"
MAX_ARTICLE_TEXT_CHARS = 200_000
MAX_TABLE_ROWS = 50

MAX_CELL_SPAN = 100

_DROP_SELECTORS = (
    "style, script, noscript, link, meta, sup.reference, .mw-ref, .mw-empty-elt, "
    ".navbox, [role=navigation], .sidebar, .side-box, .metadata, .ambox, .noprint, "
    ".shortdescription, figure, .mw-references-wrap, .gallery, .geo, .mw-editsection"
)

_SKIP_HEADINGS = frozenset(
    {
        "see also",
        "notes",
        "references",
        "sources",
        "citations",
        "works cited",
        "bibliography",
        "further reading",
        "external links",
    }
)

_TEXTEXTRACTS_HEADING_RE = re.compile(r"^(={2,6})\s+(.+?)\s+\1$")
_WS_RE = re.compile(r"\s+")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u2060\ufeff]")
# Superscripts that are not exponents: ordinals (20th) and bare symbols (Na+).
_PLAIN_SUP_RE = re.compile(r"[A-Za-z]{2,}\.?|\W+")
_MULTI_NL_RE = re.compile(r"\n{3,}")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


class ExtractionError(ValueError):
    """Raised when article content cannot be extracted or fails identity validation."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ExtractedSection:
    """Single extracted article section with path and deep-link anchor."""

    section_id: int | None
    path: tuple[str, ...]
    level: int
    anchor: str | None
    anchor_verified: bool
    text: str
    has_table: bool = False


@dataclass(frozen=True, slots=True)
class ExtractedArticle:
    """Structured output of Parsoid HTML or TextExtracts extraction."""

    page_id: int
    rev_id: int
    title: str
    canonical_url: str
    extraction_source: Literal["parsoid", "textextracts"]
    extractor_version: str
    content_sha256: bytes
    hatnotes: tuple[str, ...] = ()
    truncated: bool = False
    sections: tuple[ExtractedSection, ...] = field(default_factory=tuple)


def sanitize_text(text: str) -> str:
    """Strip NUL bytes and normalize Unicode to NFC (pitfalls.md 3.8)."""
    if not text:
        return ""
    return unicodedata.normalize("NFC", text.replace("\x00", ""))


def strip_html_tags(text: str) -> str:
    """Remove simple inline HTML tags (e.g. REST search ``searchmatch`` spans)."""
    return sanitize_text(_HTML_TAG_RE.sub("", text)).strip()


def _collapse_inline(text: str) -> str:
    return _WS_RE.sub(" ", _ZERO_WIDTH_RE.sub("", sanitize_text(text))).strip()


_BLOCK_TAGS = frozenset(
    "address article aside blockquote br caption center dd div dl dt h1 h2 h3 h4 h5 h6 hr li "
    "ol p pre section syntaxhighlight table tbody td tfoot th thead tr ul".split()
)
# A block holding none of these is one run of text.
_STRUCTURE_SELECTOR = (
    "section, table, ul, ol, pre, syntaxhighlight, p, blockquote, div, h1, h2, h3, h4, h5, h6"
)


def _children(node: LexborNode) -> Iterator[LexborNode]:
    child = node.child
    while child is not None:
        yield child
        child = child.next


def _is_text(node: LexborNode) -> bool:
    return node.tag is None or node.tag == "-text"


def _append_text(node: LexborNode, out: list[str]) -> None:
    """Append raw text as a browser lays it out: only block elements separate words."""
    if _is_text(node):
        out.append(node.text_content or "")
    elif node.tag == "sup":
        sup = _node_text(node)
        out.append(sup if not sup or _PLAIN_SUP_RE.fullmatch(sup) else f"^{sup}")
    elif node.tag in ("ul", "ol"):
        items = [_node_text(li) for li in _children(node) if li.tag == "li"]
        out.append(f" {', '.join(item for item in items if item)} ")
    else:
        style = (node.attributes.get("style") or "").replace(" ", "")
        block = node.tag in _BLOCK_TAGS or "display:block" in style
        if block:
            out.append(" ")
        for child in _children(node):
            _append_text(child, out)
        if block:
            out.append(" ")


def _node_text(node: LexborNode) -> str:
    out: list[str] = []
    for child in _children(node):
        _append_text(child, out)
    return _collapse_inline("".join(out))


def build_anchor_url(
    canonical_url: str,
    anchor: str | None,
    *,
    anchor_verified: bool,
) -> str:
    """Build a D-52 deep link URL; only appends fragment when anchor is verified."""
    if anchor and anchor_verified:
        return f"{canonical_url}#{quote(anchor, safe='_.-:()~,')}"
    return canonical_url


def build_permalink(rev_id: int) -> str:
    """Build Wikipedia permanent revision URL."""
    return f"https://en.wikipedia.org/w/index.php?oldid={rev_id}"


def _infobox_text(table: LexborNode) -> str:
    """Linearize an infobox as ``Label: value`` lines."""
    lines = [_node_text(caption) for caption in table.css("caption")]
    for tr in table.css("tr"):
        # Rows of a table nested in a cell follow as their own ``tr`` matches.
        cells = [
            _node_text(c)
            for c in _children(tr)
            if c.tag in ("th", "td") and c.css_first("table") is None
        ]
        cells = [c for c in cells if c]
        if len(cells) > 1:
            lines.append(f"{cells[0]}: {' '.join(cells[1:])}")
        else:
            lines.extend(cells)
    return "\n".join(line for line in lines if line)


def _span(cell: LexborNode, attr: str) -> int:
    raw = (cell.attributes.get(attr) or "").strip()
    return max(1, min(MAX_CELL_SPAN, int(raw))) if raw.isdecimal() else 1


def _wikitable_text(table: LexborNode) -> str:
    """Linearize a data table as ``Header: value; ...`` lines, capped at ``MAX_TABLE_ROWS``."""
    lines: list[str] = []
    trs: list[LexborNode] = []
    for child in _children(table):
        if child.tag == "caption":
            lines.append(_node_text(child))
        elif child.tag == "tr":
            trs.append(child)
        elif child.tag in ("thead", "tbody", "tfoot"):
            trs.extend(tr for tr in _children(child) if tr.tag == "tr")

    # Leading all-``th`` rows are the header; it may take several rows ("Height" over "m", "ft").
    cells_by_row = [[c for c in _children(tr) if c.tag in ("th", "td")] for tr in trs]
    n_header = 0
    while n_header < len(trs) and all(c.tag == "th" for c in cells_by_row[n_header]):
        n_header += 1
    if n_header == len(trs):
        n_header = 0
    kept = cells_by_row[: n_header + MAX_TABLE_ROWS]

    headers: dict[int, list[str]] = {}
    # column -> (rows still covered, first column of the cell, text)
    open_cells: dict[int, tuple[int, int, str]] = {}
    for row_no, cells in enumerate(kept):
        row = {col: (first, text) for col, (_, first, text) in open_cells.items()}
        open_cells = {c: (n - 1, first, t) for c, (n, first, t) in open_cells.items() if n > 1}
        col = 0
        for cell in cells:
            while col in row:
                col += 1
            text = _node_text(cell)
            rowspan = _span(cell, "rowspan")
            for c in range(col, col + _span(cell, "colspan")):
                if c not in row:
                    row[c] = (col, text)
                    if rowspan > 1:
                        open_cells[c] = (rowspan - 1, col, text)

        if row_no < n_header:
            if len({first for first, _ in row.values()}) == 1 and len(row) > 1:
                lines.append(row[0][1])  # A title spanning the whole table, not a column name.
                continue
            for c, (_, text) in row.items():
                if text and text not in headers.setdefault(c, []):
                    headers[c].append(text)
            continue
        values = [
            f"{' '.join(headers[c])}: {text}" if headers.get(c) else text
            for c, (first, text) in sorted(row.items())
            if c == first and text
        ]
        lines.append("; ".join(values))

    total = len(trs) - n_header
    if total > MAX_TABLE_ROWS:
        lines.append(f"(Table shortened: {MAX_TABLE_ROWS} of {total} rows kept.)")
    return "\n".join(line for line in lines if line)


def _render_list(list_node: LexborNode, *, depth: int = 0) -> list[str]:
    """Render ``ul``/``ol`` preserving nested indentation."""
    lines: list[str] = []
    items = (child for child in _children(list_node) if child.tag == "li")
    for idx, item in enumerate(items, start=1):
        direct: list[str] = []
        nested_lines: list[str] = []
        for sub in _children(item):
            if sub.tag in ("ul", "ol"):
                nested_lines.extend(_render_list(sub, depth=depth + 1))
            else:
                _append_text(sub, direct)
        text = _collapse_inline("".join(direct))
        if text:
            bullet = f"{idx}." if list_node.tag == "ol" else "-"
            lines.append(f"{'  ' * depth}{bullet} {text}")
        lines.extend(nested_lines)
    return lines


def _collect_section_parts(node: LexborNode, parts: list[str]) -> bool:
    """Recursively collect direct content of a Parsoid section (skipping nested sections)."""
    has_table = False
    inline: list[str] = []

    def _flush_inline() -> None:
        text = _collapse_inline("".join(inline))
        inline.clear()
        if text:
            parts.append(text)

    for child in _children(node):
        tag = child.tag
        if _is_text(child) or (
            tag not in _BLOCK_TAGS and child.css_first(_STRUCTURE_SELECTOR) is None
        ):
            _append_text(child, inline)
            continue
        _flush_inline()

        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            continue

        if tag == "section":
            raw_sec_id = (child.attributes.get("data-mw-section-id") or "").strip()
            try:
                sec_id = int(raw_sec_id)
            except ValueError:
                sec_id = -1
            # Negative section id = template pseudo-section; fold into parent.
            # Positive section ids are processed separately in document order.
            if sec_id < 0 and _collect_section_parts(child, parts):
                has_table = True
        elif tag == "table":
            # Non-wikitable / infobox tables are already handled or dropped.
            if "wikitable" in (child.attributes.get("class") or "").split():
                tbl_text = _wikitable_text(child)
                if tbl_text:
                    parts.append(tbl_text)
                    has_table = True
        elif tag in ("ul", "ol"):
            parts.append("\n".join(_render_list(child)))
        elif tag in ("pre", "syntaxhighlight"):
            parts.append(sanitize_text(child.text()).strip("\n"))
        elif tag == "p" or child.css_first(_STRUCTURE_SELECTOR) is None:
            parts.append(_node_text(child))
        elif _collect_section_parts(child, parts):
            has_table = True

    _flush_inline()
    return has_table


def _replace_math_nodes(tree: LexborHTMLParser) -> None:
    """Replace Parsoid ``<math data-mw=...>`` elements with inline ``$TeX$``."""
    for math_node in tree.css("math[data-mw]"):
        raw_attr = math_node.attributes.get("data-mw")
        if not raw_attr:
            continue
        try:
            payload = json.loads(raw_attr)
            tex = payload.get("body", {}).get("extsrc", "")
        except (ValueError, AttributeError, TypeError):
            continue
        if isinstance(tex, str) and tex.strip():
            clean_tex = sanitize_text(tex).strip()
            math_node.replace_with(f"${clean_tex}$")


def _verify_parsoid_identity(
    tree: LexborHTMLParser,
    *,
    expected_page_id: int,
    expected_rev_id: int,
    header_rev_id: int | None = None,
) -> None:
    """Validate ``content-revision-id``, ``mw:pageId``, and disambiguation meta tag."""
    if header_rev_id is not None and header_rev_id != expected_rev_id:
        raise ExtractionError(
            "upstream_error",
            f"Revision header mismatch: expected {expected_rev_id}, got {header_rev_id}",
        )

    page_meta = tree.css_first('meta[property="mw:pageId"]')
    if page_meta is not None:
        raw_pid = page_meta.attributes.get("content") or ""
        if raw_pid.isdigit() and int(raw_pid) != expected_page_id:
            raise ExtractionError(
                "upstream_error",
                f"mw:pageId mismatch: expected {expected_page_id}, got {raw_pid}",
            )

    if tree.css_first('meta[property="mw:PageProp/disambiguation"]') is not None:
        raise ExtractionError("disambiguation", "Article is a disambiguation page")


def _truncate_sections(
    sections: list[ExtractedSection],
    *,
    max_chars: int = MAX_ARTICLE_TEXT_CHARS,
) -> tuple[tuple[ExtractedSection, ...], bool]:
    kept: list[ExtractedSection] = []
    total = 0
    truncated = False

    for sec in sections:
        sec_len = len(sec.text)
        if total + sec_len <= max_chars:
            kept.append(sec)
            total += sec_len
            continue
        remaining = max_chars - total
        if remaining > 0:
            clipped = sec.text[:remaining].rstrip()
            if clipped:
                kept.append(
                    ExtractedSection(
                        section_id=sec.section_id,
                        path=sec.path,
                        level=sec.level,
                        anchor=sec.anchor,
                        anchor_verified=sec.anchor_verified,
                        text=clipped,
                        has_table=sec.has_table,
                    )
                )
        truncated = True
        break

    return tuple(kept), truncated


def _compute_sha256(sections: tuple[ExtractedSection, ...]) -> bytes:
    hasher = hashlib.sha256()
    for sec in sections:
        hasher.update(" > ".join(sec.path).encode("utf-8"))
        hasher.update(b"\n")
        hasher.update(sec.text.encode("utf-8"))
        hasher.update(b"\n\n")
    return hasher.digest()


def extract_parsoid_html(
    html: str,
    *,
    page_id: int,
    rev_id: int,
    title: str,
    canonical_url: str,
    header_rev_id: int | None = None,
    max_chars: int = MAX_ARTICLE_TEXT_CHARS,
) -> ExtractedArticle:
    """Parse Parsoid HTML into cleaned, section-ordered ``ExtractedArticle``."""
    clean_html = sanitize_text(html)
    tree = LexborHTMLParser(clean_html)

    _verify_parsoid_identity(
        tree,
        expected_page_id=page_id,
        expected_rev_id=rev_id,
        header_rev_id=header_rev_id,
    )

    _replace_math_nodes(tree)

    # Before any text is read: infobox cells and hatnotes hold footnote markers and CSS too.
    for node in tree.css(_DROP_SELECTORS):
        node.decompose()

    hatnotes = [txt for hn in tree.css(".hatnote") if (txt := _node_text(hn))]

    infobox_sections: list[ExtractedSection] = []
    infobox_lines = [txt for ib in tree.css("table.infobox") if (txt := _infobox_text(ib))]
    if infobox_lines:
        infobox_sections.append(
            ExtractedSection(
                section_id=None,
                path=(title, "Infobox"),
                level=2,
                anchor=None,
                anchor_verified=True,
                text="\n\n".join(infobox_lines),
                has_table=True,
            )
        )

    # Drop hatnotes, infoboxes, and non-wikitable layout tables
    for node in tree.css(".hatnote, table.infobox, table:not(.wikitable)"):
        node.decompose()

    sections: list[ExtractedSection] = []
    path_stack: list[str] = [title]
    skip_below_level: int | None = None

    for sec in tree.css("section[data-mw-section-id]"):
        raw_id = (sec.attributes.get("data-mw-section-id") or "").strip()
        try:
            sec_id = int(raw_id)
        except ValueError:
            continue
        if sec_id < 0:
            continue

        heading = None
        child = sec.child
        while child is not None:
            if child.tag in ("h2", "h3", "h4", "h5", "h6"):
                heading = child
                break
            child = child.next

        if heading is not None:
            tag = heading.tag or "h2"
            level = int(tag[1])
            heading_text = _node_text(heading)
            anchor = heading.attributes.get("id") or None
        else:
            level = 1
            heading_text = title
            anchor = None

        norm_heading = heading_text.lower()
        if skip_below_level is not None:
            if level > skip_below_level:
                continue
            skip_below_level = None

        if heading is not None and norm_heading in _SKIP_HEADINGS:
            skip_below_level = level
            continue

        if heading is not None:
            path_stack = path_stack[: level - 1]
            while len(path_stack) < level - 1:
                path_stack.append("")
            path_stack.append(heading_text)
            sec_path = tuple(p for p in path_stack if p)
        else:
            path_stack = [title]
            sec_path = (title,)

        parts: list[str] = []
        has_table = _collect_section_parts(sec, parts)
        text = _MULTI_NL_RE.sub("\n\n", "\n\n".join(p for p in parts if p)).strip()
        if not text:
            continue

        sections.append(
            ExtractedSection(
                section_id=sec_id,
                path=sec_path,
                level=level,
                anchor=anchor,
                anchor_verified=True,
                text=text,
                has_table=has_table,
            )
        )

    # Insert Infobox pseudo-section right after lead section (if present)
    if infobox_sections:
        insert_at = 1 if sections and sections[0].level == 1 else 0
        sections = sections[:insert_at] + infobox_sections + sections[insert_at:]

    if not sections:
        raise ExtractionError("empty_content", "No usable sections extracted from Parsoid HTML")

    kept, truncated = _truncate_sections(sections, max_chars=max_chars)
    if not kept:
        raise ExtractionError("empty_content", "No usable text after truncation")

    return ExtractedArticle(
        page_id=page_id,
        rev_id=rev_id,
        title=title,
        canonical_url=canonical_url,
        extraction_source="parsoid",
        extractor_version=EXTRACTOR_VERSION,
        content_sha256=_compute_sha256(kept),
        hatnotes=tuple(hatnotes),
        truncated=truncated,
        sections=kept,
    )


def extract_textextracts(
    plaintext: str,
    *,
    page_id: int,
    rev_id: int,
    title: str,
    canonical_url: str,
    max_chars: int = MAX_ARTICLE_TEXT_CHARS,
) -> ExtractedArticle:
    """Parse Action API TextExtracts plaintext (``exsectionformat=wiki``) fallback."""
    clean = sanitize_text(plaintext)
    if not clean.strip():
        raise ExtractionError("empty_content", "TextExtracts returned empty content")

    sections: list[ExtractedSection] = []
    path_stack: list[str] = [title]
    current_level = 1
    current_anchor: str | None = None
    current_path: tuple[str, ...] = (title,)
    current_lines: list[str] = []
    skip_below_level: int | None = None
    ordinal = 0

    def _flush() -> None:
        nonlocal ordinal
        body = _MULTI_NL_RE.sub("\n\n", "\n".join(current_lines)).strip()
        if body and skip_below_level is None:
            sections.append(
                ExtractedSection(
                    section_id=ordinal,
                    path=current_path,
                    level=current_level,
                    anchor=current_anchor,
                    anchor_verified=False,
                    text=body,
                    has_table=False,
                )
            )
            ordinal += 1

    for raw_line in clean.splitlines():
        line = raw_line.strip()
        m = _TEXTEXTRACTS_HEADING_RE.match(line)
        if m:
            _flush()
            current_lines = []
            level = len(m.group(1))
            heading_text = _collapse_inline(m.group(2))
            if skip_below_level is not None:
                if level > skip_below_level:
                    continue
                skip_below_level = None
            if heading_text.lower() in _SKIP_HEADINGS:
                skip_below_level = level
                continue
            path_stack = path_stack[: level - 1]
            while len(path_stack) < level - 1:
                path_stack.append("")
            path_stack.append(heading_text)
            current_level = level
            current_path = tuple(p for p in path_stack if p)
            current_anchor = heading_text.replace(" ", "_") or None
        else:
            if skip_below_level is None and line:
                current_lines.append(line)

    _flush()
    if not sections:
        raise ExtractionError("empty_content", "No usable sections extracted from TextExtracts")

    kept, truncated = _truncate_sections(sections, max_chars=max_chars)
    return ExtractedArticle(
        page_id=page_id,
        rev_id=rev_id,
        title=title,
        canonical_url=canonical_url,
        extraction_source="textextracts",
        extractor_version=EXTRACTOR_VERSION,
        content_sha256=_compute_sha256(kept),
        hatnotes=(),
        truncated=truncated,
        sections=kept,
    )
