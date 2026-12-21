"""Cassette record/replay for Wikipedia and LLM gateway calls (D-59, M7)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from evals.common import read_json, stable_hash, write_json
from wikiwoowoo.llm.gateway import GatewayResult
from wikiwoowoo.llm.usage import TokenUsage
from wikiwoowoo.sources.extractor import ExtractedArticle, ExtractedSection
from wikiwoowoo.sources.wikimedia import (
    FetchResult,
    LookupEntry,
    SearchCandidate,
    SearchResult,
    WikimediaError,
)


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", text.strip().lower()).strip("_")
    return cleaned[:80] or "item"


def _serialize_article(article: ExtractedArticle) -> dict[str, Any]:
    return {
        "page_id": article.page_id,
        "title": article.title,
        "canonical_url": article.canonical_url,
        "rev_id": article.rev_id,
        "extraction_source": article.extraction_source,
        "extractor_version": article.extractor_version,
        "content_sha256": article.content_sha256.hex(),
        "sections": [
            {
                "section_id": s.section_id,
                "path": list(s.path),
                "level": s.level,
                "anchor": s.anchor,
                "anchor_verified": s.anchor_verified,
                "text": s.text,
            }
            for s in article.sections
        ],
        "hatnotes": list(article.hatnotes),
        "truncated": article.truncated,
    }


def _deserialize_article(data: dict[str, Any]) -> ExtractedArticle:
    sha_hex = str(data.get("content_sha256") or "")
    sections = tuple(
        ExtractedSection(
            section_id=int(s["section_id"]),
            path=tuple(str(p) for p in s["path"]),
            level=int(s["level"]),
            anchor=str(s["anchor"]) if s.get("anchor") is not None else None,
            anchor_verified=bool(s.get("anchor_verified", False)),
            text=str(s["text"]),
        )
        for s in data.get("sections") or []
    )
    if sha_hex:
        digest = bytes.fromhex(sha_hex)
    else:
        joined = "\n".join(s.text for s in sections).encode("utf-8")
        digest = hashlib.sha256(joined).digest()
    return ExtractedArticle(
        page_id=int(data["page_id"]),
        title=str(data["title"]),
        canonical_url=str(data["canonical_url"]),
        rev_id=int(data["rev_id"]),
        extraction_source="textextracts"
        if data.get("extraction_source") == "textextracts"
        else "parsoid",
        extractor_version=str(data.get("extractor_version", "cassette-v1")),
        content_sha256=digest,
        sections=sections,
        hatnotes=tuple(str(h) for h in data.get("hatnotes") or ()),
        truncated=bool(data.get("truncated", False)),
    )


def _serialize_search_result(result: SearchResult) -> dict[str, Any]:
    return {
        "query": result.query,
        "route": result.route,
        "total_hits": result.total_hits,
        "suggestion": result.suggestion,
        "candidates": [
            {
                "rank": c.rank,
                "page_id": c.page_id,
                "title": c.title,
                "description": c.description,
                "overview": c.overview,
                "is_disambiguation": c.is_disambiguation,
                "latest_rev_id": c.latest_rev_id,
                "length_bytes": c.length_bytes,
                "url": c.url,
                "source": c.source,
            }
            for c in result.candidates
        ],
    }


def _deserialize_search_result(data: dict[str, Any]) -> SearchResult:
    candidates = tuple(
        SearchCandidate(
            rank=int(c.get("rank", i + 1)),
            page_id=int(c["page_id"]) if c.get("page_id") is not None else None,
            title=str(c["title"]),
            description=str(c.get("description", "")),
            overview=str(c.get("overview", "")),
            is_disambiguation=bool(c.get("is_disambiguation", False)),
            latest_rev_id=(int(c["latest_rev_id"]) if c.get("latest_rev_id") is not None else None),
            length_bytes=(int(c["length_bytes"]) if c.get("length_bytes") is not None else None),
            url=str(c.get("url", "")),
            source=(
                "rest_fallback"
                if c.get("source") == "rest_fallback"
                else ("tavily_fallback" if c.get("source") == "tavily_fallback" else "action")
            ),
        )
        for i, c in enumerate(data.get("candidates") or [])
    )
    raw_route = data.get("route", "action")
    route: Any = (
        "rest_fallback"
        if raw_route == "rest_fallback"
        else ("tavily_fallback" if raw_route == "tavily_fallback" else "action")
    )
    return SearchResult(
        query=str(data["query"]),
        route=route,
        candidates=candidates,
        total_hits=(
            int(data["total_hits"]) if data.get("total_hits") is not None else len(candidates)
        ),
        suggestion=str(data["suggestion"]) if data.get("suggestion") is not None else None,
    )


def _serialize_lookup(entries: list[LookupEntry]) -> list[dict[str, Any]]:
    return [
        {
            "requested_title": e.requested_title,
            "page_id": e.page_id,
            "title": e.title,
            "canonical_url": e.canonical_url,
            "latest_rev_id": e.latest_rev_id,
            "length_bytes": e.length_bytes,
            "description": e.description,
            "overview": e.overview,
            "is_disambiguation": e.is_disambiguation,
            "missing": e.missing,
            "redirected_from": e.redirected_from,
        }
        for e in entries
    ]


def _deserialize_lookup(items: list[dict[str, Any]]) -> list[LookupEntry]:
    return [
        LookupEntry(
            requested_title=str(e["requested_title"]),
            page_id=int(e["page_id"]) if e.get("page_id") is not None else None,
            title=str(e["title"]) if e.get("title") is not None else None,
            canonical_url=(str(e["canonical_url"]) if e.get("canonical_url") is not None else None),
            latest_rev_id=(int(e["latest_rev_id"]) if e.get("latest_rev_id") is not None else None),
            length_bytes=(int(e["length_bytes"]) if e.get("length_bytes") is not None else None),
            description=str(e.get("description", "")),
            overview=str(e.get("overview", "")),
            is_disambiguation=bool(e.get("is_disambiguation", False)),
            missing=bool(e.get("missing", False)),
            redirected_from=(
                str(e["redirected_from"]) if e.get("redirected_from") is not None else None
            ),
        )
        for e in items
    ]


class CassetteMissError(RuntimeError):
    """Raised in replay mode when a requested cassette entry is absent."""


@dataclass
class CassetteStore:
    """JSON cassette directory for deterministic offline Wikipedia + LLM replay."""

    root: Path
    mode: str = "replay"  # "replay" | "record"
    _data: dict[str, dict[str, Any]] = field(default_factory=dict)

    def _path(self, bucket: str, key: str) -> Path:
        return self.root / bucket / f"{_slug(key)}.json"

    def load(self, bucket: str, key: str) -> dict[str, Any] | None:
        cache_key = f"{bucket}:{key}"
        if cache_key in self._data:
            return self._data[cache_key]
        path = self._path(bucket, key)
        if not path.exists():
            return None
        payload = read_json(path)
        if not isinstance(payload, dict):
            return None
        self._data[cache_key] = payload
        return payload

    def save(self, bucket: str, key: str, payload: dict[str, Any]) -> Path:
        path = self._path(bucket, key)
        write_json(path, payload)
        self._data[f"{bucket}:{key}"] = payload
        return path

    def get_or_raise(self, bucket: str, key: str) -> dict[str, Any]:
        found = self.load(bucket, key)
        if found is None:
            msg = f"Missing cassette [{bucket}] key={key!r} under {self.root}"
            raise CassetteMissError(msg)
        return found


class DeterministicFakeEmbeddings:
    """Zero-cost deterministic 1536-d embedding backend for offline eval replays."""

    def __init__(self, dims: int = 1536) -> None:
        self._dims = dims

    def _vec(self, text: str) -> list[float]:
        vec = [0.0] * self._dims
        tokens = re.findall(r"[a-z0-9]+", text.lower()) or ["empty"]
        for tok in tokens:
            digest = hashlib.sha256(tok.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % self._dims
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vec[idx] += sign
        norm = sum(v * v for v in vec) ** 0.5
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec

    async def aembed_documents(
        self, texts: list[str], *_args: Any, **_kwargs: Any
    ) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    async def aembed_query(self, text: str, *_args: Any, **_kwargs: Any) -> list[float]:
        return self._vec(text)


class CassetteWikimediaClient:
    """Wraps a WikimediaClient (or None in pure replay) with cassette record/replay."""

    def __init__(
        self,
        store: CassetteStore,
        *,
        inner: Any | None = None,
        fail_counts: dict[str, int] | None = None,
        article_text_appends: dict[str, str] | None = None,
    ) -> None:
        self._store = store
        self._inner = inner
        self._fail_counts: dict[str, int] = dict(fail_counts or {})
        self._appends: dict[str, str] = dict(article_text_appends or {})
        self.search_calls: list[str] = []
        self.lookup_calls: list[list[str]] = []
        self.fetch_calls: list[tuple[int | None, str | None]] = []

    def _check_injected_failure(self, title: str, page_id: int | None) -> None:
        keys = [title, title.lower()]
        if page_id is not None:
            keys.append(str(page_id))
        for k in keys:
            rem = self._fail_counts.get(k, 0)
            if rem > 0:
                self._fail_counts[k] = rem - 1
                raise WikimediaError("upstream_error", f"Injected fetch failure for {title}")

    def _apply_append(self, article: ExtractedArticle) -> ExtractedArticle:
        extra = self._appends.get(article.title) or self._appends.get(article.title.lower())
        if not extra or not article.sections:
            return article
        last = article.sections[-1]
        new_text = f"{last.text}\n\n{extra}"
        new_sections = (
            *article.sections[:-1],
            ExtractedSection(
                section_id=last.section_id,
                path=last.path,
                level=last.level,
                anchor=last.anchor,
                anchor_verified=last.anchor_verified,
                text=new_text,
            ),
        )
        digest = hashlib.sha256("\n".join(s.text for s in new_sections).encode("utf-8")).digest()
        return ExtractedArticle(
            page_id=article.page_id,
            title=article.title,
            canonical_url=article.canonical_url,
            rev_id=article.rev_id,
            extraction_source=article.extraction_source,
            extractor_version=article.extractor_version,
            content_sha256=digest,
            sections=new_sections,
            hatnotes=article.hatnotes,
            truncated=article.truncated,
        )

    async def search(self, query: str, **kwargs: Any) -> SearchResult:
        self.search_calls.append(query)
        key = f"search_{stable_hash(query.strip().lower())}"
        if self._store.mode == "replay":
            entry = self._store.get_or_raise("wiki", key)
            return _deserialize_search_result(entry["result"])
        if self._inner is None:
            msg = "Cannot record wiki search without an inner Wikimedia client"
            raise RuntimeError(msg)
        res = await self._inner.search(query, **kwargs)
        self._store.save(
            "wiki", key, {"kind": "search", "query": query, "result": _serialize_search_result(res)}
        )
        return res

    async def lookup_titles(self, titles: list[str], **kwargs: Any) -> list[LookupEntry]:
        self.lookup_calls.append(list(titles))
        norm = sorted(t.strip().lower() for t in titles)
        key = f"lookup_{stable_hash(norm)}"
        if self._store.mode == "replay":
            entry = self._store.get_or_raise("wiki", key)
            return _deserialize_lookup(entry["entries"])
        if self._inner is None:
            msg = "Cannot record wiki lookup without an inner Wikimedia client"
            raise RuntimeError(msg)
        entries = await self._inner.lookup_titles(titles, **kwargs)
        self._store.save(
            "wiki", key, {"kind": "lookup", "titles": titles, "entries": _serialize_lookup(entries)}
        )
        return entries

    async def fetch_article(
        self,
        *,
        page_id: int | None = None,
        title: str | None = None,
        **kwargs: Any,
    ) -> FetchResult:
        self.fetch_calls.append((page_id, title))
        ident = str(page_id) if page_id is not None else (title or "unknown").strip().lower()
        key = f"fetch_{_slug(ident)}"

        if self._store.mode == "replay":
            entry = self._store.get_or_raise("wiki", key)
            if entry.get("error"):
                raise WikimediaError(
                    str(entry["error"]), str(entry.get("message", "cassette error"))
                )
            art = _deserialize_article(entry["article"])
            self._check_injected_failure(art.title, art.page_id)
            art = self._apply_append(art)
            raw_html = entry.get("raw_html", "<html></html>").encode("utf-8")
            return FetchResult(article=art, raw_html=raw_html, raw_bytes=len(raw_html))

        if self._inner is None:
            msg = "Cannot record wiki fetch without an inner Wikimedia client"
            raise RuntimeError(msg)
        res = await self._inner.fetch_article(page_id=page_id, title=title, **kwargs)
        self._store.save(
            "wiki",
            key,
            {
                "kind": "fetch",
                "article": _serialize_article(res.article),
                "raw_html": res.raw_html.decode("utf-8", errors="replace"),
            },
        )
        self._check_injected_failure(res.article.title, res.article.page_id)
        return FetchResult(
            article=self._apply_append(res.article),
            raw_html=res.raw_html,
            raw_bytes=res.raw_bytes,
        )


def llm_cassette_key(case_id: str, mode: str, stage: str, call_key: str) -> str:
    return f"{case_id}__{mode}__{stage}__{call_key}"


class CassetteGateway:
    """Wraps a real or scripted ModelGateway with JSON cassette record/replay."""

    def __init__(
        self,
        store: CassetteStore,
        *,
        case_id: str,
        mode: str,
        inner: Any | None = None,
    ) -> None:
        self._store = store
        self._case_id = case_id
        self._mode = mode
        self._inner = inner
        self.calls: list[tuple[str, str]] = []

    async def invoke_structured(
        self,
        *,
        stage: str,
        schema: type[Any],
        messages: list[Any],
        call_key: str = "call-0",
        **kwargs: Any,
    ) -> GatewayResult[Any]:
        self.calls.append((stage, call_key))
        key = llm_cassette_key(self._case_id, self._mode, stage, call_key)

        if self._store.mode == "replay":
            entry = self._store.get_or_raise("llm", key)
            parsed = schema.model_validate(entry["parsed"])
            tok = entry.get("tokens") or {}
            return GatewayResult(
                parsed=parsed,
                model_spec=str(entry.get("model_spec", "cassette:replay")),
                provider=str(entry.get("provider", "cassette")),
                model_name=str(entry.get("model_name", "replay")),
                fallback_from=entry.get("fallback_from"),
                tokens=TokenUsage(
                    input_tokens=int(tok.get("input_tokens", 10)),
                    output_tokens=int(tok.get("output_tokens", 10)),
                ),
                cost_usd=Decimal(str(entry.get("cost_usd", "0.000100"))),
                pricing_version=str(entry.get("pricing_version", "cassette-v1")),
                latency_ms=int(entry.get("latency_ms", 1)),
                attempts=int(entry.get("attempts", 1)),
            )

        if self._inner is None:
            msg = "Cannot record LLM cassette without an inner gateway"
            raise RuntimeError(msg)

        result: GatewayResult[Any] = await self._inner.invoke_structured(
            stage=stage,
            schema=schema,
            messages=messages,
            call_key=call_key,
            **kwargs,
        )
        parsed_dump = (
            result.parsed.model_dump()
            if hasattr(result.parsed, "model_dump")
            else dict(result.parsed)
        )
        self._store.save(
            "llm",
            key,
            {
                "case_id": self._case_id,
                "mode": self._mode,
                "stage": stage,
                "call_key": call_key,
                "parsed": parsed_dump,
                "model_spec": result.model_spec,
                "provider": result.provider,
                "model_name": result.model_name,
                "fallback_from": result.fallback_from,
                "tokens": {
                    "input_tokens": result.tokens.input_tokens,
                    "output_tokens": result.tokens.output_tokens,
                },
                "cost_usd": str(result.cost_usd),
                "pricing_version": result.pricing_version,
                "latency_ms": result.latency_ms,
                "attempts": result.attempts,
            },
        )
        return result
