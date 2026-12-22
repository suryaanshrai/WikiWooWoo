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
    if not text:
        return 0
    return len(_get_encoding().encode(text, disallowed_special=()))


def _truncate_to_tokens(text: str, max_tokens: int) -> str:
    if max_tokens <= 0:
        return ""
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


def _select_overlap(prev_text: str, max_tokens: int = OVERLAP_MAX_TOKENS) -> str:
    """Return the last one or two sentences, to repeat at the start of the next chunk."""
    sents = split_sentences(prev_text)
    if not sents or max_tokens <= 0:
        return ""
    chosen: list[str] = []
    total = 0
    for sent in reversed(sents[-2:]):
        stoks = count_tokens(sent)
        if chosen and total + stoks > max_tokens:
            break
        if not chosen and stoks > max_tokens:
            return ""
        chosen.insert(0, sent)
        total += stoks
    overlap = " ".join(chosen).strip()
    if count_tokens(overlap) > max_tokens:
        return ""
    return overlap


def _split_oversized_unit(unit: str, body_max_tokens: int) -> list[str]:
    """Cut one sentence or table row that alone is larger than a chunk."""
    splitter = RecursiveCharacterTextSplitter.from_tiktoken_encoder(
        encoding_name=TOKENIZER_NAME,
        chunk_size=max(1, body_max_tokens),
        chunk_overlap=min(50, max(0, body_max_tokens // 4)),
    )
    pieces = [p.strip() for p in splitter.split_text(unit) if p.strip()]
    out: list[str] = []
    for piece in pieces:
        if count_tokens(piece) <= body_max_tokens:
            out.append(piece)
        else:
            clipped = _truncate_to_tokens(piece, body_max_tokens)
            if clipped:
                out.append(clipped)
    return out


def chunk_sections(sections: Sequence[ExtractedSection]) -> ChunkingOutput:
    """Split sections into chunks; a chunk never crosses a section border.

    ``token_count`` includes the context prefix and is at most ``CHUNK_HARD_MAX``.
    """
    chunks: list[ChunkResult] = []
    truncated = False
    ordinal = 0

    for sec_idx, sec in enumerate(sections):
        if len(chunks) >= MAX_CHUNKS_PER_ARTICLE:
            truncated = True
            break

        clean_text = sanitize_text(sec.text).strip()
        if not clean_text:
            continue

        raw_prefix = " > ".join(sanitize_text(p).strip() for p in sec.path if p.strip())
        prefix = _truncate_to_tokens(raw_prefix, max(16, CHUNK_HARD_MAX // 4)) if raw_prefix else ""
        sep_tokens = count_tokens(f"{prefix}\n\n") if prefix else 0

        def _total_tokens(body: str, _prefix: str = prefix) -> int:
            if _prefix:
                return count_tokens(f"{_prefix}\n\n{body}")
            return count_tokens(body)

        body_target = max(32, CHUNK_TARGET_MAX - sep_tokens)
        body_hard = max(32, CHUNK_HARD_MAX - sep_tokens)

        paragraphs = [p.strip() for p in re.split(r"\n{2,}", clean_text) if p.strip()]
        # (text that joins it to the unit before, unit). A table row or list item stays whole.
        units: list[tuple[str, str]] = []
        for para in paragraphs:
            if _total_tokens(para) <= CHUNK_TARGET_MAX:
                units.append(("\n\n", para))
                continue
            for line_no, line in enumerate(para.splitlines()):
                line_sep = "\n" if line_no else "\n\n"
                if _total_tokens(line) <= CHUNK_TARGET_MAX:
                    units.append((line_sep, line))
                    continue
                for sent_no, sent in enumerate(split_sentences(line)):
                    sep = " " if sent_no else line_sep
                    if _total_tokens(sent) <= CHUNK_HARD_MAX:
                        units.append((sep, sent))
                    else:
                        units.extend((sep, p) for p in _split_oversized_unit(sent, body_hard))

        sec_bodies: list[str] = []
        current = ""

        for sep, unit in units:
            if current and _total_tokens(f"{current}{sep}{unit}") > CHUNK_TARGET_MAX:
                sec_bodies.append(current)
                # Repeat the last sentences (or the whole row above) if there is room for them.
                overlap_max = min(OVERLAP_MAX_TOKENS, max(0, body_target // 3))
                if sep == "\n":
                    overlap = current.rsplit("\n", 1)[-1]
                    if count_tokens(overlap) > overlap_max:
                        overlap = ""
                else:
                    overlap = _select_overlap(current, max_tokens=overlap_max)
                if overlap and _total_tokens(f"{overlap}{sep}{unit}") <= CHUNK_HARD_MAX:
                    current = f"{overlap}{sep}{unit}"
                else:
                    current = unit
            else:
                current = f"{current}{sep}{unit}" if current else unit

        if current:
            sec_bodies.append(current)

        for body in sec_bodies:
            if len(chunks) >= MAX_CHUNKS_PER_ARTICLE:
                truncated = True
                break
            final_body = body.strip()
            if not final_body:
                continue
            tok_count = _total_tokens(final_body)
            if tok_count > CHUNK_HARD_MAX:
                final_body = _truncate_to_tokens(final_body, body_hard)
                tok_count = _total_tokens(final_body)
            if not final_body or tok_count < 1:
                continue
            # Joining prefix and text can change the token count by a little.
            while tok_count > CHUNK_HARD_MAX and len(final_body) > 1:
                final_body = _truncate_to_tokens(
                    final_body, max(1, body_hard - (tok_count - CHUNK_HARD_MAX) - 1)
                )
                tok_count = _total_tokens(final_body)
            if tok_count < 1:
                continue
            chunks.append(
                ChunkResult(
                    section_index=sec_idx,
                    ordinal=ordinal,
                    context_prefix=prefix,
                    text=final_body,
                    token_count=min(CHUNK_HARD_MAX, tok_count),
                )
            )
            ordinal += 1

    return ChunkingOutput(chunks=tuple(chunks), truncated=truncated)
