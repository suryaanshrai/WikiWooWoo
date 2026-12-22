"""Splits article sections into chunks that fit the embedding model."""

from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from dataclasses import dataclass

import tiktoken
from langchain_text_splitters import RecursiveCharacterTextSplitter

from wikiwoowoo.sources.extractor import ExtractedSection, sanitize_text

CHUNK_TARGET_MAX = 450
CHUNK_HARD_MAX = 512
OVERLAP_MAX_TOKENS = 70
PREFIX_MAX_TOKENS = 128
MAX_CHUNKS_PER_ARTICLE = 400
TOKENIZER_NAME = "cl100k_base"

# The dot after these does not end a sentence.
_ABBREV_RE = re.compile(
    r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|Mt|vs|etc|e\.g|i\.e|cf|al|no|vol|fig|approx|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|u\.s|u\.k|u\.n)|(?:\b[A-Z]))\.$",
    re.IGNORECASE,
)
_SENTENCE_BOUNDARY_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[$])")


@dataclass(frozen=True, slots=True)
class ChunkResult:
    section_index: int
    ordinal: int
    context_prefix: str
    text: str
    token_count: int


@dataclass(frozen=True, slots=True)
class ChunkingOutput:
    chunks: tuple[ChunkResult, ...]
    truncated: bool = False


@functools.lru_cache(maxsize=1)
def _get_encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding(TOKENIZER_NAME)


def count_tokens(text: str) -> int:
    return len(_get_encoding().encode(text, disallowed_special=()))


def _truncate_to_tokens(text: str, max_tokens: int) -> str:
    enc = _get_encoding()
    toks = enc.encode(text, disallowed_special=())
    if len(toks) <= max_tokens:
        return text
    return enc.decode(toks[:max_tokens]).strip()


def split_sentences(text: str) -> list[str]:
    sentences: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = _SENTENCE_BOUNDARY_RE.split(line)
        merged: list[str] = []
        for part in parts:
            stripped = part.strip()
            if not stripped:
                continue
            if merged and _ABBREV_RE.search(merged[-1]):
                merged[-1] = f"{merged[-1]} {stripped}"
            else:
                merged.append(stripped)
        sentences.extend(merged)
    return sentences


def _select_overlap(prev_text: str) -> str:
    """Return the last one or two sentences, to repeat at the start of the next chunk."""
    chosen: list[str] = []
    total = 0
    for sentence in reversed(split_sentences(prev_text)[-2:]):
        total += count_tokens(sentence)
        if total > OVERLAP_MAX_TOKENS:
            break
        chosen.insert(0, sentence)
    overlap = " ".join(chosen)
    return overlap if count_tokens(overlap) <= OVERLAP_MAX_TOKENS else ""


def _split_oversized_unit(unit: str, max_tokens: int) -> list[str]:
    """Cut one sentence or table row that alone is larger than a chunk."""
    splitter = RecursiveCharacterTextSplitter.from_tiktoken_encoder(
        encoding_name=TOKENIZER_NAME, chunk_size=max_tokens, chunk_overlap=50
    )
    return [p.strip() for p in splitter.split_text(unit) if p.strip()]


def _split_into_units(text: str, prefix: str) -> list[tuple[str, str]]:
    """Return ``(text that joins it to the unit before, unit)`` for the parts of a section.

    A table row or list item stays whole if it fits into a chunk.
    """

    def size(body: str) -> int:
        return count_tokens(prefix + body)

    units: list[tuple[str, str]] = []
    for para in filter(None, (p.strip() for p in re.split(r"\n{2,}", text))):
        if size(para) <= CHUNK_TARGET_MAX:
            units.append(("\n\n", para))
            continue
        for line_no, line in enumerate(para.splitlines()):
            line_sep = "\n" if line_no else "\n\n"
            if size(line) <= CHUNK_TARGET_MAX:
                units.append((line_sep, line))
                continue
            for sent_no, sent in enumerate(split_sentences(line)):
                sep = " " if sent_no else line_sep
                if size(sent) <= CHUNK_HARD_MAX:
                    units.append((sep, sent))
                else:
                    pieces = _split_oversized_unit(sent, CHUNK_HARD_MAX - count_tokens(prefix))
                    units.extend((sep, piece) for piece in pieces)
    return units


def _join_units(units: list[tuple[str, str]], prefix: str) -> list[str]:
    """Fill chunks up to the target size; each one starts with the end of the one before."""
    bodies: list[str] = []
    current = ""
    for sep, unit in units:
        longer = f"{current}{sep}{unit}" if current else unit
        if not current or count_tokens(prefix + longer) <= CHUNK_TARGET_MAX:
            current = longer
            continue
        bodies.append(current)
        # Repeat the last sentences (or the whole row above) if there is room for them.
        if sep == "\n":
            overlap = current.rsplit("\n", 1)[-1]
            if count_tokens(overlap) > OVERLAP_MAX_TOKENS:
                overlap = ""
        else:
            overlap = _select_overlap(current)
        current = f"{overlap}{sep}{unit}"
        if not overlap or count_tokens(prefix + current) > CHUNK_HARD_MAX:
            current = unit
    return [*bodies, current]


def chunk_sections(sections: Sequence[ExtractedSection]) -> ChunkingOutput:
    """Split sections into chunks; a chunk never crosses a section border.

    ``token_count`` includes the context prefix and is at most ``CHUNK_HARD_MAX``.
    """
    chunks: list[ChunkResult] = []
    for section_index, section in enumerate(sections):
        if len(chunks) >= MAX_CHUNKS_PER_ARTICLE:
            return ChunkingOutput(tuple(chunks), truncated=True)
        text = sanitize_text(section.text).strip()
        if not text:
            continue
        path = " > ".join(sanitize_text(p).strip() for p in section.path if p.strip())
        context_prefix = _truncate_to_tokens(path, PREFIX_MAX_TOKENS)
        prefix = f"{context_prefix}\n\n" if context_prefix else ""

        for body in _join_units(_split_into_units(text, prefix), prefix):
            if len(chunks) >= MAX_CHUNKS_PER_ARTICLE:
                return ChunkingOutput(tuple(chunks), truncated=True)
            body = body.strip()
            if not body:
                continue
            # Joining prefix and text can change the token count by a little.
            limit = CHUNK_HARD_MAX - count_tokens(prefix)
            while count_tokens(prefix + body) > CHUNK_HARD_MAX:
                body = _truncate_to_tokens(body, limit)
                limit -= 1
            chunks.append(
                ChunkResult(
                    section_index=section_index,
                    ordinal=len(chunks),
                    context_prefix=context_prefix,
                    text=body,
                    token_count=count_tokens(prefix + body),
                )
            )
    return ChunkingOutput(tuple(chunks))
