"""Search, title lookup and article download from English Wikipedia."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote, urlsplit
from uuid import UUID

import httpx

from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.sources.extractor import (
    ExtractedArticle,
    ExtractionError,
    extract_parsoid_html,
    extract_textextracts,
    sanitize_text,
    strip_html_tags,
)
from wikiwoowoo.sources.limiter import SearchFallbackTriggered, WikiLimiter
from wikiwoowoo.sources.tavily import TavilyFallbackError, TavilySearchClient
from wikiwoowoo.sources.wiki_http import (
    OPERATION_DEADLINE_SECONDS,
    RETRY_DELAYS_SECONDS,
    WIKI_HOST,
    WikimediaError,
    WikimediaHttp,
)

logger = get_logger(__name__)

ACTION_API_URL = f"https://{WIKI_HOST}/w/api.php"
REST_SEARCH_URL = f"https://{WIKI_HOST}/w/rest.php/v1/search/page"
REST_REVISION_HTML_TMPL = f"https://{WIKI_HOST}/w/rest.php/v1/revision/{{rev_id}}/html"

READ_TIMEOUT_HTML_SECONDS = 30.0
MAX_SEARCH_QUERY_CHARS = 300
MAX_SEARCH_RESULTS = 20
MAX_LOOKUP_TITLES = 50
# Wikimedia refuses thumbnail widths that are not on its list of standard sizes.
PICTURE_WIDTH = 250
PICTURE_HOST = "upload.wikimedia.org"
MAX_HTML_BYTES = 10_000_000
MAX_WIKITEXT_BYTES = 1_000_000

type OnWaiting = Callable[[float], Awaitable[None]]
type SearchRoute = Literal["action", "rest_fallback", "tavily_fallback"]


@dataclass(frozen=True, slots=True)
class SearchCandidate:
    rank: int
    page_id: int | None
    title: str
    description: str
    overview: str
    is_disambiguation: bool
    latest_rev_id: int | None
    length_bytes: int | None
    url: str
    source: SearchRoute = "action"
    picture: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class SearchResult:
    query: str
    route: SearchRoute
    candidates: tuple[SearchCandidate, ...]


@dataclass(frozen=True, slots=True)
class LookupEntry:
    requested_title: str
    page_id: int | None = None
    title: str | None = None
    canonical_url: str | None = None
    latest_rev_id: int | None = None
    length_bytes: int | None = None
    description: str = ""
    overview: str = ""
    is_disambiguation: bool = False
    missing: bool = False
    picture: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class FetchResult:
    article: ExtractedArticle
    raw_html: bytes | None = None
    used_fallback: bool = False


class WikimediaClient:
    def __init__(
        self,
        *,
        user_agent_contact: str,
        limiter: WikiLimiter | None = None,
        http_client: httpx.AsyncClient | None = None,
        tavily_client: TavilySearchClient | None = None,
        tavily_credit_check: Callable[[], Awaitable[bool]] | None = None,
        tavily_fallback_wait_seconds: float = 5.0,
        max_html_bytes: int = MAX_HTML_BYTES,
        max_wikitext_bytes: int = MAX_WIKITEXT_BYTES,
        search_candidates: int = 10,
        overview_chars: int = 600,
        retry_delays: tuple[float, ...] = RETRY_DELAYS_SECONDS,
        op_deadline_seconds: float = OPERATION_DEADLINE_SECONDS,
        background: bool = False,
    ) -> None:
        self._http = WikimediaHttp(
            user_agent_contact=user_agent_contact,
            limiter=limiter,
            http_client=http_client,
            retry_delays=retry_delays,
            deadline_seconds=op_deadline_seconds,
        )
        self._tavily_client = tavily_client
        self._tavily_credit_check = tavily_credit_check
        self._tavily_fallback_wait_seconds = tavily_fallback_wait_seconds
        self._max_html_bytes = max_html_bytes
        self._max_wikitext_bytes = max_wikitext_bytes
        self._search_candidates = search_candidates
        self._overview_chars = max(100, min(1200, overview_chars))
        self._background = background

    async def aclose(self) -> None:
        await self._http.aclose()

    async def search(
        self,
        query: str,
        *,
        limit: int | None = None,
        run_id: UUID | None = None,
        on_waiting: OnWaiting | None = None,
        on_tavily_fallback: OnWaiting | None = None,
    ) -> SearchResult:
        """Try the Action API, then the REST API, then the backup search if it is on."""
        query = sanitize_text(query).strip()[:MAX_SEARCH_QUERY_CHARS]
        if not query:
            return SearchResult(query="", route="action", candidates=())
        limit = max(1, min(MAX_SEARCH_RESULTS, limit or self._search_candidates))

        async def search_wikipedia(deadline: float) -> SearchResult:
            try:
                return await self._search_action_api(query, limit, deadline)
            except WikimediaError as exc:
                if exc.reason in ("blocked", "off_wiki") or time.monotonic() >= deadline:
                    raise
                logger.warning("wiki_search_action_failed_trying_rest", reason=exc.reason)
                return await self._search_rest_api(query, limit, deadline)

        max_wait = self._tavily_fallback_wait_seconds if self._tavily_client is not None else None
        try:
            return await self._http.with_permit(
                search_wikipedia,
                op="search",
                run_id=run_id,
                on_waiting=on_waiting,
                fallback_wait_seconds=max_wait,
            )
        except SearchFallbackTriggered as waited_too_long:
            result = await self._search_tavily(query, limit)
            if result is not None:
                if on_tavily_fallback is not None:
                    await on_tavily_fallback(waited_too_long.waited_seconds)
                return result
            # No backup either: keep waiting for Wikipedia.
            return await self._http.with_permit(
                search_wikipedia, op="search", run_id=run_id, on_waiting=on_waiting
            )

    async def _search_action_api(self, query: str, limit: int, deadline: float) -> SearchResult:
        data = await self._call_action_api(
            {
                "generator": "search",
                "gsrsearch": query,
                "gsrnamespace": "0",
                "gsrlimit": str(limit),
                "redirects": "1",
                **self._metadata_params(),
            },
            op="search",
            deadline=deadline,
        )
        pages = sorted(_pages(data), key=lambda page: int(page.get("index", 9999)))
        candidates = []
        for rank, page in enumerate(pages, start=1):
            entry = _read_page(page, requested_title="")
            if entry.missing or not entry.title:
                continue
            candidates.append(_to_candidate(entry, rank=rank, route="action"))
        return SearchResult(query=query, route="action", candidates=tuple(candidates))

    async def _search_rest_api(self, query: str, limit: int, deadline: float) -> SearchResult:
        response = await self._http.get(
            REST_SEARCH_URL,
            op="search_rest_fallback",
            params={"q": query, "limit": str(limit)},
            deadline=deadline,
            has_token=False,
        )
        hits = {
            sanitize_text(str(hit["title"])): hit
            for hit in _load_json(response.body).get("pages") or []
            if hit.get("title")
        }
        entries = await self._lookup(list(hits), deadline=deadline, has_token=False)
        candidates = []
        for rank, entry in enumerate(entries, start=1):
            if entry.missing or entry.page_id is None:
                continue
            hit = hits.get(entry.requested_title) or {}
            candidates.append(
                _to_candidate(
                    entry,
                    rank=rank,
                    route="rest_fallback",
                    description=sanitize_text(str(hit.get("description") or "")),
                    overview=strip_html_tags(str(hit.get("excerpt") or "")),
                )
            )
        return SearchResult(query=query, route="rest_fallback", candidates=tuple(candidates))

    async def _search_tavily(self, query: str, limit: int) -> SearchResult | None:
        if self._tavily_client is None:
            return None
        if self._tavily_credit_check is not None and not await self._tavily_credit_check():
            return None
        try:
            hits = await self._tavily_client.search(query, max_results=limit)
        except TavilyFallbackError:
            return None
        candidates = tuple(
            SearchCandidate(
                rank=hit.rank,
                page_id=None,  # looked up when the article is fetched
                title=hit.title,
                description="",
                overview=hit.overview,
                is_disambiguation=False,
                latest_rev_id=None,
                length_bytes=None,
                url=hit.url,
                source="tavily_fallback",
            )
            for hit in hits
        )
        return SearchResult(query=query, route="tavily_fallback", candidates=candidates)

    async def lookup_titles(
        self,
        titles: list[str],
        *,
        run_id: UUID | None = None,
        on_waiting: OnWaiting | None = None,
    ) -> list[LookupEntry]:
        """Resolve titles: follow redirects and mark disambiguation pages and missing articles."""
        return await self._http.with_permit(
            lambda deadline: self._lookup(titles, deadline=deadline),
            op="lookup",
            run_id=run_id,
            on_waiting=on_waiting,
        )

    async def _lookup(
        self, titles: list[str], *, deadline: float, has_token: bool = True
    ) -> list[LookupEntry]:
        titles = [sanitize_text(t).strip() for t in titles if t.strip()][:MAX_LOOKUP_TITLES]
        if not titles:
            return []
        data = await self._call_action_api(
            {"titles": "|".join(titles), "redirects": "1", **self._metadata_params()},
            op="lookup",
            deadline=deadline,
            has_token=has_token,
        )
        query = data.get("query") or {}
        normalized = _renames(query.get("normalized"))
        redirects = _renames(query.get("redirects"))
        pages = {sanitize_text(str(page.get("title") or "")): page for page in _pages(data)}

        entries = []
        for requested in titles:
            title = normalized.get(requested, requested)
            followed: set[str] = set()
            while title in redirects and title not in followed:
                followed.add(title)
                title = redirects[title]
            entries.append(_read_page(pages.get(title), requested_title=requested))
        return entries

    async def fetch_article(
        self,
        *,
        page_id: int,
        rev_id: int,
        title: str,
        canonical_url: str,
        length_bytes: int | None = None,
        run_id: UUID | None = None,
        on_waiting: OnWaiting | None = None,
    ) -> FetchResult:
        """Download one revision; if its HTML has no usable text, take the plain-text version."""
        if length_bytes is not None and length_bytes > self._max_wikitext_bytes:
            raise WikimediaError(
                "too_large", f"Article {title!r} exceeds {self._max_wikitext_bytes} bytes"
            )

        async def fetch(deadline: float) -> FetchResult:
            try:
                return await self._fetch_html(page_id, rev_id, title, canonical_url, deadline)
            except _NoUsableHtml as exc:
                logger.warning(
                    "wiki_html_unusable_trying_plain_text",
                    page_id=page_id,
                    rev_id=rev_id,
                    reason=exc.reason,
                )
                return await self._fetch_plain_text(page_id, rev_id, title, canonical_url, deadline)

        return await self._http.with_permit(fetch, op="fetch", run_id=run_id, on_waiting=on_waiting)

    async def _fetch_html(
        self, page_id: int, rev_id: int, title: str, canonical_url: str, deadline: float
    ) -> FetchResult:
        try:
            response = await self._http.get(
                REST_REVISION_HTML_TMPL.format(rev_id=rev_id),
                op="fetch_html",
                read_timeout=READ_TIMEOUT_HTML_SECONDS,
                max_bytes=self._max_html_bytes,
                deadline=deadline,
            )
        except WikimediaError as exc:
            if exc.reason in ("blocked", "too_large", "not_found", "off_wiki"):
                raise
            raise _NoUsableHtml(exc.reason) from exc

        sent_rev_id = response.headers.get("content-revision-id", "")
        try:
            article = await asyncio.to_thread(
                extract_parsoid_html,
                response.body.decode("utf-8", errors="replace"),
                page_id=page_id,
                rev_id=rev_id,
                title=title,
                canonical_url=canonical_url,
                header_rev_id=int(sent_rev_id) if sent_rev_id.isdigit() else None,
            )
        except ExtractionError as exc:
            if exc.reason in ("disambiguation", "upstream_error"):
                raise WikimediaError(exc.reason, str(exc)) from exc
            raise _NoUsableHtml(exc.reason) from exc
        except Exception as exc:
            raise _NoUsableHtml(f"parse_error: {type(exc).__name__}") from exc
        return FetchResult(article=article, raw_html=response.body)

    async def _fetch_plain_text(
        self, page_id: int, rev_id: int, title: str, canonical_url: str, deadline: float
    ) -> FetchResult:
        data = await self._call_action_api(
            {
                "prop": "extracts|revisions",
                "rvprop": "ids",
                "pageids": str(page_id),
                "explaintext": "1",
                "exsectionformat": "wiki",
            },
            op="fetch_textextracts",
            deadline=deadline,
            has_token=False,
        )
        pages = _pages(data)
        if not pages or pages[0].get("missing"):
            raise WikimediaError("not_found", f"Article page_id={page_id} not found")
        # This API always sends the newest revision, which may not be the one we asked for.
        revisions = pages[0].get("revisions") or [{}]
        try:
            article = await asyncio.to_thread(
                extract_textextracts,
                str(pages[0].get("extract") or ""),
                page_id=page_id,
                rev_id=int(revisions[0].get("revid", rev_id)),
                title=title,
                canonical_url=canonical_url,
            )
        except ExtractionError as exc:
            raise WikimediaError(exc.reason, str(exc)) from exc
        return FetchResult(article=article, used_fallback=True)

    async def _call_action_api(
        self, params: dict[str, str], *, op: str, deadline: float, has_token: bool = True
    ) -> dict[str, Any]:
        common = {
            "action": "query",
            "format": "json",
            "formatversion": "2",
            "errorformat": "plaintext",
        }
        if self._background:
            common["maxlag"] = "5"
        response = await self._http.get(
            ACTION_API_URL,
            op=op,
            params=common | params,
            deadline=deadline,
            has_token=has_token,
        )
        return _load_json(response.body)

    def _metadata_params(self) -> dict[str, str]:
        return {
            "prop": "info|pageprops|description|extracts|pageimages",
            "inprop": "url",
            "ppprop": "disambiguation",
            "exintro": "1",
            "explaintext": "1",
            "exchars": str(self._overview_chars),
            "exlimit": "max",
            "piprop": "thumbnail|name",
            "pithumbsize": str(PICTURE_WIDTH),
            "pilimit": "max",
            "pilicense": "free",
        }


class _NoUsableHtml(Exception):
    """The HTML version failed in a way that the plain-text version may not."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _load_json(body: bytes) -> dict[str, Any]:
    """Parse an API body. Action API errors arrive with HTTP 200 and an ``errors`` list."""
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise WikimediaError("upstream_error", "Wikimedia returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise WikimediaError("upstream_error", "Unexpected Wikimedia response shape")
    if data.get("errors"):
        raise WikimediaError("upstream_error", f"Action API error: {data['errors'][0]}"[:300])
    return data


def _pages(data: dict[str, Any]) -> list[dict[str, Any]]:
    pages = (data.get("query") or {}).get("pages")
    return [page for page in pages if isinstance(page, dict)] if isinstance(pages, list) else []


def _renames(items: list[dict[str, Any]] | None) -> dict[str, str]:
    return {
        sanitize_text(item["from"]): sanitize_text(item["to"])
        for item in items or []
        if "from" in item and "to" in item
    }


def _read_page(page: dict[str, Any] | None, *, requested_title: str) -> LookupEntry:
    """Metadata of one page; anything but an article counts as missing."""
    if page is None or page.get("missing"):
        return LookupEntry(requested_title=requested_title, missing=True)
    title = sanitize_text(str(page.get("title") or ""))
    if int(page.get("ns", 0)) != 0:
        return LookupEntry(requested_title=requested_title, title=title, missing=True)
    return LookupEntry(
        requested_title=requested_title,
        page_id=int(page["pageid"]) if "pageid" in page else None,
        title=title,
        canonical_url=str(page.get("canonicalurl") or _article_url(title)),
        latest_rev_id=int(page["lastrevid"]) if "lastrevid" in page else None,
        length_bytes=int(page["length"]) if "length" in page else None,
        description=sanitize_text(str(page.get("description") or "")),
        overview=sanitize_text(str(page.get("extract") or "")),
        is_disambiguation="disambiguation" in (page.get("pageprops") or {}),
        picture=_read_picture(page),
    )


def _read_picture(page: dict[str, Any]) -> dict[str, Any] | None:
    """The lead picture of a page, or None if there is none or it is not on Wikimedia's host."""
    try:
        thumbnail = page["thumbnail"]
        link = urlsplit(thumbnail["source"])
        width, height = int(thumbnail["width"]), int(thumbnail["height"])
        file_name = str(page["pageimage"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    # The API may name thumb.wikimedia.org: the other host has the same files, and one is enough.
    known_host = link.netloc in (PICTURE_HOST, "thumb.wikimedia.org")
    if link.scheme != "https" or not known_host or min(width, height) < 1:
        return None
    return {
        "url": f"https://{PICTURE_HOST}{link.path}",
        "width": width,
        "height": height,
        "page_url": _article_url(f"File:{file_name}"),
    }


def _to_candidate(
    entry: LookupEntry,
    *,
    rank: int,
    route: SearchRoute,
    description: str = "",
    overview: str = "",
) -> SearchCandidate:
    """``description`` and ``overview`` fill in for texts that the entry does not have."""
    title = entry.title or entry.requested_title
    return SearchCandidate(
        rank=rank,
        page_id=entry.page_id,
        title=title,
        description=entry.description or description,
        overview=entry.overview or overview,
        is_disambiguation=entry.is_disambiguation,
        latest_rev_id=entry.latest_rev_id,
        length_bytes=entry.length_bytes,
        url=entry.canonical_url or _article_url(title),
        source=route,
        picture=entry.picture,
    )


def _article_url(title: str) -> str:
    return f"https://{WIKI_HOST}/wiki/{quote(title.replace(' ', '_'), safe='/:()_.-,~')}"
