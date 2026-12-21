"""Raw httpx Wikimedia client (D-50, D-79 C-1/C-2, SEC-3, REL-3)."""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx

from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.metrics import wk_wiki_requests_total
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

logger = get_logger(__name__)

WIKI_HOST = "en.wikipedia.org"
ACTION_API_URL = f"https://{WIKI_HOST}/w/api.php"
REST_SEARCH_URL = f"https://{WIKI_HOST}/w/rest.php/v1/search/page"
REST_REVISION_HTML_TMPL = f"https://{WIKI_HOST}/w/rest.php/v1/revision/{{rev_id}}/html"

CONNECT_TIMEOUT_SECONDS = 5.0
READ_TIMEOUT_DEFAULT_SECONDS = 15.0
READ_TIMEOUT_HTML_SECONDS = 30.0
OP_DEADLINE_SECONDS = 45.0
MAX_RETRIES = 2
MAX_RETRY_AFTER_SECONDS = 10.0
MAX_SEARCH_QUERY_CHARS = 300
MAX_HTML_BYTES = 10_000_000
MAX_WIKITEXT_BYTES = 1_000_000

_RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})


class WikimediaError(RuntimeError):
    """Classified error from Wikimedia APIs matching recommendation.md §8."""

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        attempts: int = 1,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.attempts = attempts
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class SearchCandidate:
    """Candidate article returned by Wikipedia search or Tavily fallback."""

    rank: int
    page_id: int | None
    title: str
    description: str
    overview: str
    is_disambiguation: bool
    latest_rev_id: int | None
    length_bytes: int | None
    url: str
    in_collection: dict[str, Any] | None = None
    source: Literal["action", "rest_fallback", "tavily_fallback"] = "action"


@dataclass(frozen=True, slots=True)
class SearchResult:
    """Outcome of a single search unit."""

    query: str
    route: Literal["action", "rest_fallback", "tavily_fallback"]
    candidates: tuple[SearchCandidate, ...]
    total_hits: int | None = None
    suggestion: str | None = None


@dataclass(frozen=True, slots=True)
class LookupEntry:
    """Metadata lookup result for a requested title."""

    requested_title: str
    page_id: int | None
    title: str | None
    canonical_url: str | None
    latest_rev_id: int | None
    length_bytes: int | None
    description: str = ""
    overview: str = ""
    is_disambiguation: bool = False
    missing: bool = False
    redirected_from: str | None = None


@dataclass(frozen=True, slots=True)
class FetchResult:
    """Result of downloading and extracting one Wikipedia article."""

    article: ExtractedArticle
    raw_html: bytes | None = None
    raw_bytes: int = 0
    attempts: int = 1
    used_fallback: bool = False
    warnings: tuple[str, ...] = field(default_factory=tuple)


def build_user_agent(contact: str, *, app_version: str = "0.1.0") -> str:
    """Build Wikimedia policy-compliant User-Agent (D-79 C-2)."""
    clean_contact = sanitize_text(contact).strip()
    return f"WikiWooWoo/{app_version} ({clean_contact}) httpx/{httpx.__version__}"


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw.strip()))
    except ValueError:
        return None


def _canonical_url_from_title(title: str) -> str:
    return f"https://{WIKI_HOST}/wiki/{quote(title.replace(' ', '_'), safe='/:()_.-,~')}"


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


def _status_class(status_code: int) -> str:
    if 200 <= status_code < 300:
        return "2xx"
    if 400 <= status_code < 500:
        return "4xx"
    if 500 <= status_code < 600:
        return "5xx"
    return "other"


class WikimediaClient:
    """Async httpx client for English Wikipedia Action & REST APIs."""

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
        app_version: str = "0.1.0",
        max_retries: int = MAX_RETRIES,
        retry_delays: tuple[float, ...] = (1.0, 3.0),
        op_deadline_seconds: float = OP_DEADLINE_SECONDS,
        background: bool = False,
        holder: str = "worker",
    ) -> None:
        self._user_agent = build_user_agent(user_agent_contact, app_version=app_version)
        self._limiter = limiter
        self._external_client = http_client
        self._owned_client: httpx.AsyncClient | None = None
        self._tavily_client = tavily_client
        self._tavily_credit_check = tavily_credit_check
        self._tavily_fallback_wait_seconds = tavily_fallback_wait_seconds
        self._max_html_bytes = max_html_bytes
        self._max_wikitext_bytes = max_wikitext_bytes
        self._search_candidates = max(1, min(20, search_candidates))
        self._overview_chars = max(100, min(1200, overview_chars))
        self._max_retries = max_retries
        self._retry_delays = retry_delays
        self._op_deadline_seconds = op_deadline_seconds
        self._background = background
        self._holder = holder

    def _get_client(self) -> httpx.AsyncClient:
        if self._external_client is not None:
            return self._external_client
        if self._owned_client is None:
            self._owned_client = httpx.AsyncClient(
                http2=True,
                headers={
                    "User-Agent": self._user_agent,
                    "Accept-Encoding": "gzip",
                },
                timeout=httpx.Timeout(
                    connect=CONNECT_TIMEOUT_SECONDS,
                    read=READ_TIMEOUT_DEFAULT_SECONDS,
                    write=10.0,
                    pool=10.0,
                ),
                follow_redirects=False,
            )
        return self._owned_client

    async def aclose(self) -> None:
        if self._owned_client is not None:
            await self._owned_client.aclose()
            self._owned_client = None

    def _assert_allowed_url(self, url: str) -> None:
        parsed = httpx.URL(url)
        if parsed.scheme != "https" or parsed.host != WIKI_HOST:
            raise WikimediaError("off_wiki", f"Refused disallowed host: {parsed.host}")

    async def _request_with_retries(
        self,
        *,
        op: str,
        url: str,
        params: dict[str, Any] | None = None,
        read_timeout: float = READ_TIMEOUT_DEFAULT_SECONDS,
        stream_limit_bytes: int | None = None,
        deadline: float,
        has_token: bool = True,
    ) -> tuple[bytes, httpx.Headers, int]:
        self._assert_allowed_url(url)
        client = self._get_client()
        timeout = httpx.Timeout(
            connect=CONNECT_TIMEOUT_SECONDS,
            read=read_timeout,
            write=10.0,
            pool=10.0,
        )
        headers = {"User-Agent": self._user_agent, "Accept-Encoding": "gzip"}
        attempts = 0
        last_err: WikimediaError | None = None

        while attempts <= self._max_retries:
            attempts += 1
            if time.monotonic() >= deadline:
                raise WikimediaError(
                    "timeout",
                    f"Operation deadline exceeded for {op}",
                    attempts=attempts,
                )

            # The permit came with one token; retries and fallback requests need their own.
            if (attempts > 1 or not has_token) and self._limiter is not None:
                rem = max(0.1, deadline - time.monotonic())
                await self._limiter.wait_for_token(op=op, max_wait_seconds=rem)

            req_start = time.monotonic()
            try:
                if stream_limit_bytes is not None:
                    async with client.stream(
                        "GET", url, params=params, headers=headers, timeout=timeout
                    ) as resp:
                        status_code = resp.status_code
                        resp_headers = resp.headers
                        if status_code == 200:
                            chunks: list[bytes] = []
                            total = 0
                            async for part in resp.aiter_bytes():
                                total += len(part)
                                if total > stream_limit_bytes:
                                    wk_wiki_requests_total.labels(
                                        op=op, status_class="too_large"
                                    ).inc()
                                    raise WikimediaError(
                                        "too_large",
                                        f"Response exceeded {stream_limit_bytes} bytes",
                                        attempts=attempts,
                                        status_code=status_code,
                                    )
                                chunks.append(part)
                            body = b"".join(chunks)
                        else:
                            body = await resp.aread()
                else:
                    resp = await client.get(url, params=params, headers=headers, timeout=timeout)
                    status_code = resp.status_code
                    resp_headers = resp.headers
                    body = resp.content
            except WikimediaError:
                raise
            except httpx.TimeoutException as exc:
                wk_wiki_requests_total.labels(op=op, status_class="timeout").inc()
                last_err = WikimediaError("timeout", f"Timeout on {op}", attempts=attempts)
                logger.warning(
                    "wiki_request_error",
                    op=op,
                    reason="timeout",
                    attempt=attempts,
                    error_type=type(exc).__name__,
                )
            except httpx.RequestError as exc:
                wk_wiki_requests_total.labels(op=op, status_class="conn_err").inc()
                last_err = WikimediaError(
                    "upstream_error", f"Connection error on {op}", attempts=attempts
                )
                logger.warning(
                    "wiki_request_error",
                    op=op,
                    reason="connection_error",
                    attempt=attempts,
                    error_type=type(exc).__name__,
                )
            else:
                latency_ms = int((time.monotonic() - req_start) * 1000)
                wk_wiki_requests_total.labels(op=op, status_class=_status_class(status_code)).inc()
                logger.info(
                    "wiki_request",
                    op=op,
                    status_code=status_code,
                    latency_ms=latency_ms,
                    attempt=attempts,
                    bytes=len(body),
                )

                # Background maxlag returns HTTP 200 with header mediawiki-api-error: maxlag
                if status_code == 200 and resp_headers.get("mediawiki-api-error") == "maxlag":
                    retry_after = _parse_retry_after(resp_headers) or 5.0
                    if self._limiter is not None:
                        await self._limiter.record_backoff(retry_after)
                    if retry_after > MAX_RETRY_AFTER_SECONDS:
                        raise WikimediaError(
                            "maxlag",
                            f"Wikimedia maxlag Retry-After {retry_after}s exceeds cap",
                            attempts=attempts,
                            status_code=status_code,
                        )
                    last_err = WikimediaError(
                        "maxlag", "Wikimedia maxlag refusal", attempts=attempts, status_code=200
                    )
                    if attempts <= self._max_retries:
                        await asyncio.sleep(
                            min(retry_after, max(0.05, deadline - time.monotonic()))
                        )
                        continue
                    raise last_err

                if status_code == 200:
                    return body, resp_headers, attempts

                if status_code == 403:
                    raise WikimediaError(
                        "blocked",
                        f"HTTP 403 blocked by Wikimedia on {op}",
                        attempts=attempts,
                        status_code=403,
                    )

                if status_code == 404:
                    raise WikimediaError(
                        "not_found",
                        f"HTTP 404 not found on {op}",
                        attempts=attempts,
                        status_code=404,
                    )

                if status_code in _RETRYABLE_STATUSES:
                    ra_header = _parse_retry_after(resp_headers)
                    delay_override: float | None = None
                    if status_code == 429 or (status_code == 503 and ra_header is not None):
                        backoff_s = ra_header if ra_header is not None else 2.0
                        delay_override = backoff_s
                        if self._limiter is not None:
                            await self._limiter.record_backoff(backoff_s)
                        if ra_header is not None and ra_header > MAX_RETRY_AFTER_SECONDS:
                            raise WikimediaError(
                                "rate_limited",
                                f"Retry-After {ra_header}s exceeds "
                                f"{MAX_RETRY_AFTER_SECONDS}s cap",
                                attempts=attempts,
                                status_code=status_code,
                            )
                        reason = "rate_limited"
                    else:
                        reason = "upstream_error"
                    last_err = WikimediaError(
                        reason,
                        f"Wikimedia HTTP {status_code} on {op}",
                        attempts=attempts,
                        status_code=status_code,
                    )
                    if attempts <= self._max_retries:
                        delay = (
                            delay_override
                            if delay_override is not None
                            else self._backoff_delay(attempts - 1)
                        )
                        await asyncio.sleep(min(delay, max(0.05, deadline - time.monotonic())))
                        continue
                    raise last_err

                raise WikimediaError(
                    "upstream_error",
                    f"Unexpected HTTP {status_code} on {op}",
                    attempts=attempts,
                    status_code=status_code,
                )

            if attempts <= self._max_retries:
                await asyncio.sleep(
                    min(self._backoff_delay(attempts - 1), max(0.05, deadline - time.monotonic()))
                )

        if last_err is not None:
            raise last_err
        raise WikimediaError("upstream_error", f"Failed {op}", attempts=attempts)

    def _backoff_delay(self, retry_idx: int) -> float:
        base = self._retry_delays[min(retry_idx, len(self._retry_delays) - 1)]
        jitter = random.uniform(0.0, min(0.5, base * 0.25))  # noqa: S311
        return base + jitter

    def _base_action_params(self) -> dict[str, Any]:
        params: dict[str, Any] = {
            "action": "query",
            "format": "json",
            "formatversion": "2",
            "errorformat": "plaintext",
        }
        if self._background:
            params["maxlag"] = "5"
        return params

    async def _run_with_limiter[T](
        self,
        *,
        op: str,
        run_id: UUID | None,
        on_waiting: Callable[[float], Awaitable[None]] | None,
        fallback_wait_seconds: float | None,
        fn: Callable[[float], Awaitable[T]],
    ) -> T:
        """Run ``fn(deadline)`` under a shared permit; its time starts once the permit is held."""

        async def _timed() -> T:
            # Also ends a slow download: the read timeout restarts with every byte, and the
            # operation must finish before the permit lease (60 s) runs out.
            async with asyncio.timeout(self._op_deadline_seconds):
                return await fn(time.monotonic() + self._op_deadline_seconds)

        try:
            if self._limiter is None:
                return await _timed()
            async with self._limiter.acquire(
                # Unique, so that a late release cannot free a slot someone else has taken over.
                holder=f"{self._holder}:{uuid4().hex}",
                op=op,
                run_id=run_id,
                on_waiting=on_waiting,
                fallback_wait_seconds=fallback_wait_seconds,
            ):
                return await _timed()
        except TimeoutError as exc:  # The limiter wait or the operation itself.
            raise WikimediaError("timeout", str(exc) or f"Operation timed out: {op}") from exc

    def _parse_action_pages(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        query = data.get("query") or {}
        pages = query.get("pages") or []
        if not isinstance(pages, list):
            return []
        return [p for p in pages if isinstance(p, dict)]

    async def search(
        self,
        query: str,
        *,
        limit: int | None = None,
        run_id: UUID | None = None,
        on_waiting: Callable[[float], Awaitable[None]] | None = None,
        on_tavily_fallback: Callable[[float], Awaitable[None]] | None = None,
    ) -> SearchResult:
        """Search English Wikipedia (Action API primary, REST fallback, optional Tavily)."""
        clean_query = sanitize_text(query).strip()[:MAX_SEARCH_QUERY_CHARS]
        if not clean_query:
            return SearchResult(query="", route="action", candidates=(), total_hits=0)

        gsrlimit = max(1, min(20, limit or self._search_candidates))

        async def _action_search(deadline: float) -> SearchResult:
            params = self._base_action_params()
            params.update(
                {
                    "generator": "search",
                    "gsrsearch": clean_query,
                    "gsrnamespace": "0",
                    "gsrlimit": str(gsrlimit),
                    "gsrinfo": "totalhits|suggestion",
                    "prop": "extracts|pageprops|info|description",
                    "exintro": "1",
                    "explaintext": "1",
                    "exchars": str(self._overview_chars),
                    "exlimit": "max",
                    "ppprop": "disambiguation",
                    "inprop": "url",
                    "redirects": "1",
                }
            )
            body, _, _ = await self._request_with_retries(
                op="search",
                url=ACTION_API_URL,
                params=params,
                read_timeout=READ_TIMEOUT_DEFAULT_SECONDS,
                deadline=deadline,
            )

            data = _load_json(body)
            pages = self._parse_action_pages(data)
            pages.sort(key=lambda p: int(p.get("index", 9999)))

            candidates: list[SearchCandidate] = []
            for idx, page in enumerate(pages, start=1):
                if int(page.get("ns", 0)) != 0 or page.get("missing"):
                    continue
                title = sanitize_text(str(page.get("title") or ""))
                if not title:
                    continue
                pageprops = page.get("pageprops") or {}
                candidates.append(
                    SearchCandidate(
                        rank=idx,
                        page_id=int(page["pageid"]) if "pageid" in page else None,
                        title=title,
                        description=sanitize_text(str(page.get("description") or "")),
                        overview=sanitize_text(str(page.get("extract") or "")),
                        is_disambiguation="disambiguation" in pageprops,
                        latest_rev_id=int(page["lastrevid"]) if "lastrevid" in page else None,
                        length_bytes=int(page["length"]) if "length" in page else None,
                        url=str(page.get("canonicalurl") or _canonical_url_from_title(title)),
                        source="action",
                    )
                )
            searchinfo = (data.get("query") or {}).get("searchinfo") or {}
            return SearchResult(
                query=clean_query,
                route="action",
                candidates=tuple(candidates),
                total_hits=int(searchinfo["totalhits"]) if "totalhits" in searchinfo else None,
                suggestion=searchinfo.get("suggestion"),
            )

        async def _rest_search_fallback(deadline: float) -> SearchResult:

            body, _, _ = await self._request_with_retries(
                op="search_rest_fallback",
                url=REST_SEARCH_URL,
                params={"q": clean_query, "limit": str(gsrlimit)},
                read_timeout=READ_TIMEOUT_DEFAULT_SECONDS,
                deadline=deadline,
                has_token=False,
            )
            data = _load_json(body)
            raw_pages = data.get("pages") or []
            titles = [sanitize_text(str(p.get("title") or "")) for p in raw_pages if p.get("title")]
            excerpts = {
                sanitize_text(str(p.get("title") or "")): strip_html_tags(
                    str(p.get("excerpt") or "")
                )
                for p in raw_pages
            }
            descs = {
                sanitize_text(str(p.get("title") or "")): sanitize_text(
                    str(p.get("description") or "")
                )
                for p in raw_pages
            }
            if not titles:
                return SearchResult(query=clean_query, route="rest_fallback", candidates=())

            entries = await self._lookup_unlocked(titles, deadline=deadline, has_token=False)
            by_title = {e.requested_title: e for e in entries}
            candidates: list[SearchCandidate] = []
            for idx, title in enumerate(titles, start=1):
                entry = by_title.get(title)
                if entry is None or entry.missing or entry.page_id is None:
                    continue
                resolved_title = entry.title or title
                candidates.append(
                    SearchCandidate(
                        rank=idx,
                        page_id=entry.page_id,
                        title=resolved_title,
                        description=entry.description or descs.get(title, ""),
                        overview=entry.overview or excerpts.get(title, ""),
                        is_disambiguation=entry.is_disambiguation,
                        latest_rev_id=entry.latest_rev_id,
                        length_bytes=entry.length_bytes,
                        url=entry.canonical_url or _canonical_url_from_title(resolved_title),
                        source="rest_fallback",
                    )
                )
            return SearchResult(
                query=clean_query,
                route="rest_fallback",
                candidates=tuple(candidates),
            )

        async def _try_tavily(waited_s: float) -> SearchResult | None:
            if self._tavily_client is None:
                return None
            if self._tavily_credit_check is not None:
                allowed = await self._tavily_credit_check()
                if not allowed:
                    return None
            try:
                hits = await self._tavily_client.search(clean_query, max_results=gsrlimit)
            except TavilyFallbackError:
                return None
            if on_tavily_fallback is not None:
                await on_tavily_fallback(waited_s)
            candidates = tuple(
                SearchCandidate(
                    rank=hit.rank,
                    page_id=None,  # Resolved at fetch time per D-79 C-7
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
            return SearchResult(
                query=clean_query,
                route="tavily_fallback",
                candidates=candidates,
            )

        fallback_wait = (
            self._tavily_fallback_wait_seconds if self._tavily_client is not None else None
        )

        async def _execute_search(deadline: float) -> SearchResult:
            try:
                return await _action_search(deadline)
            except WikimediaError as exc:
                if exc.reason in ("blocked", "too_large", "off_wiki"):
                    raise
                if time.monotonic() >= deadline:
                    raise
                logger.warning("wiki_search_action_failed_trying_rest", reason=exc.reason)
                return await _rest_search_fallback(deadline)

        try:
            return await self._run_with_limiter(
                op="search",
                run_id=run_id,
                on_waiting=on_waiting,
                fallback_wait_seconds=fallback_wait,
                fn=_execute_search,
            )
        except SearchFallbackTriggered as trig:
            tavily_result = await _try_tavily(trig.waited_seconds)
            if tavily_result is not None:
                return tavily_result
            # Tavily unavailable or failed -> continue waiting on Wikimedia limiter
            return await self._run_with_limiter(
                op="search",
                run_id=run_id,
                on_waiting=on_waiting,
                fallback_wait_seconds=None,
                fn=_execute_search,
            )

    async def _lookup_unlocked(
        self,
        titles: list[str],
        *,
        deadline: float,
        has_token: bool = True,
    ) -> list[LookupEntry]:

        cleaned = [sanitize_text(t).strip() for t in titles if t.strip()][:50]
        if not cleaned:
            return []
        params = self._base_action_params()
        params.update(
            {
                "titles": "|".join(cleaned),
                "redirects": "1",
                "prop": "info|pageprops|description|extracts",
                "inprop": "url",
                "ppprop": "disambiguation",
                "exintro": "1",
                "explaintext": "1",
                "exchars": str(self._overview_chars),
                "exlimit": "max",
            }
        )
        body, _, _ = await self._request_with_retries(
            op="lookup",
            url=ACTION_API_URL,
            params=params,
            read_timeout=READ_TIMEOUT_DEFAULT_SECONDS,
            deadline=deadline,
            has_token=has_token,
        )
        data = _load_json(body)
        pages = self._parse_action_pages(data)
        query_obj = data.get("query") or {}

        normalized_map = {
            sanitize_text(n["from"]): sanitize_text(n["to"])
            for n in (query_obj.get("normalized") or [])
            if isinstance(n, dict) and "from" in n and "to" in n
        }
        redirect_map = {
            sanitize_text(r["from"]): sanitize_text(r["to"])
            for r in (query_obj.get("redirects") or [])
            if isinstance(r, dict) and "from" in r and "to" in r
        }
        page_by_title = {sanitize_text(str(p.get("title") or "")): p for p in pages}

        results: list[LookupEntry] = []
        for req_title in cleaned:
            cur_title = normalized_map.get(req_title, req_title)
            redirected_from: str | None = None
            seen: set[str] = set()
            while cur_title in redirect_map and cur_title not in seen:
                seen.add(cur_title)
                if redirected_from is None:
                    redirected_from = cur_title
                cur_title = redirect_map[cur_title]

            page = page_by_title.get(cur_title)
            if page is None or page.get("missing"):
                results.append(
                    LookupEntry(
                        requested_title=req_title,
                        page_id=None,
                        title=None,
                        canonical_url=None,
                        latest_rev_id=None,
                        length_bytes=None,
                        missing=True,
                        redirected_from=redirected_from,
                    )
                )
                continue

            if int(page.get("ns", 0)) != 0:
                results.append(
                    LookupEntry(
                        requested_title=req_title,
                        page_id=None,
                        title=sanitize_text(str(page.get("title") or cur_title)),
                        canonical_url=None,
                        latest_rev_id=None,
                        length_bytes=None,
                        missing=True,
                        redirected_from=redirected_from,
                    )
                )
                continue

            resolved_title = sanitize_text(str(page.get("title") or cur_title))
            pageprops = page.get("pageprops") or {}
            results.append(
                LookupEntry(
                    requested_title=req_title,
                    page_id=int(page["pageid"]) if "pageid" in page else None,
                    title=resolved_title,
                    canonical_url=str(
                        page.get("canonicalurl") or _canonical_url_from_title(resolved_title)
                    ),
                    latest_rev_id=int(page["lastrevid"]) if "lastrevid" in page else None,
                    length_bytes=int(page["length"]) if "length" in page else None,
                    description=sanitize_text(str(page.get("description") or "")),
                    overview=sanitize_text(str(page.get("extract") or "")),
                    is_disambiguation="disambiguation" in pageprops,
                    missing=False,
                    redirected_from=redirected_from,
                )
            )
        return results

    async def lookup_titles(
        self,
        titles: list[str],
        *,
        run_id: UUID | None = None,
        on_waiting: Callable[[float], Awaitable[None]] | None = None,
    ) -> list[LookupEntry]:
        """Resolve Wikipedia article titles (redirects, disambiguation, latest rev_id)."""
        return await self._run_with_limiter(
            op="lookup",
            run_id=run_id,
            on_waiting=on_waiting,
            fallback_wait_seconds=None,
            fn=lambda deadline: self._lookup_unlocked(titles, deadline=deadline),
        )

    async def fetch_article(
        self,
        *,
        page_id: int,
        rev_id: int,
        title: str,
        canonical_url: str,
        length_bytes: int | None = None,
        run_id: UUID | None = None,
        on_waiting: Callable[[float], Awaitable[None]] | None = None,
    ) -> FetchResult:
        """Fetch and extract an article pinned to ``rev_id``, with TextExtracts fallback."""
        if length_bytes is not None and length_bytes > self._max_wikitext_bytes:
            raise WikimediaError(
                "too_large",
                f"Article {title!r} exceeds MAX_ARTICLE_WIKITEXT_BYTES "
                f"({self._max_wikitext_bytes})",
                attempts=0,
            )

        async def _fetch_textextracts(
            fallback_reason: str, prior_attempts: int, deadline: float
        ) -> FetchResult:

            params = self._base_action_params()
            params.update(
                {
                    "prop": "extracts|revisions",
                    "rvprop": "ids",
                    "pageids": str(page_id),
                    "explaintext": "1",
                    "exsectionformat": "wiki",
                }
            )
            body, _, fb_attempts = await self._request_with_retries(
                op="fetch_textextracts",
                url=ACTION_API_URL,
                params=params,
                read_timeout=READ_TIMEOUT_DEFAULT_SECONDS,
                deadline=deadline,
                has_token=False,
            )
            data = _load_json(body)
            pages = self._parse_action_pages(data)
            if not pages or pages[0].get("missing"):
                raise WikimediaError(
                    "not_found",
                    f"Article page_id={page_id} not found",
                    attempts=prior_attempts + fb_attempts,
                )
            page = pages[0]
            revs = page.get("revisions") or []
            actual_rev_id = int(revs[0]["revid"]) if revs and "revid" in revs[0] else rev_id
            plaintext = str(page.get("extract") or "")
            try:
                article = await asyncio.to_thread(
                    extract_textextracts,
                    plaintext,
                    page_id=page_id,
                    rev_id=actual_rev_id,
                    title=title,
                    canonical_url=canonical_url,
                )
            except ExtractionError as exc:
                raise WikimediaError(
                    exc.reason,
                    str(exc),
                    attempts=prior_attempts + fb_attempts,
                ) from exc
            return FetchResult(
                article=article,
                raw_html=None,
                raw_bytes=0,
                attempts=prior_attempts + fb_attempts,
                used_fallback=True,
                warnings=(f"parsoid_fallback:{fallback_reason}",),
            )

        async def _do_fetch(deadline: float) -> FetchResult:
            url = REST_REVISION_HTML_TMPL.format(rev_id=rev_id)
            try:
                body, headers, attempts = await self._request_with_retries(
                    op="fetch_html",
                    url=url,
                    read_timeout=READ_TIMEOUT_HTML_SECONDS,
                    stream_limit_bytes=self._max_html_bytes,
                    deadline=deadline,
                )
            except WikimediaError as exc:
                if exc.reason in ("blocked", "too_large", "not_found", "off_wiki"):
                    raise
                logger.warning(
                    "wiki_parsoid_fetch_failed_trying_textextracts",
                    page_id=page_id,
                    rev_id=rev_id,
                    reason=exc.reason,
                )
                return await _fetch_textextracts(exc.reason, exc.attempts, deadline)

            header_rev_raw = headers.get("content-revision-id")
            header_rev = (
                int(header_rev_raw) if header_rev_raw and header_rev_raw.isdigit() else None
            )
            html = body.decode("utf-8", errors="replace")

            try:
                article = await asyncio.to_thread(
                    extract_parsoid_html,
                    html,
                    page_id=page_id,
                    rev_id=rev_id,
                    title=title,
                    canonical_url=canonical_url,
                    header_rev_id=header_rev,
                )
            except ExtractionError as exc:
                if exc.reason == "disambiguation":
                    raise WikimediaError(
                        "disambiguation",
                        str(exc),
                        attempts=attempts,
                    ) from exc
                if exc.reason == "upstream_error":
                    raise WikimediaError(
                        "upstream_error",
                        str(exc),
                        attempts=attempts,
                    ) from exc
                # empty_content / parse_error -> fallback to TextExtracts inside same unit
                logger.warning(
                    "wiki_parsoid_extract_failed_trying_textextracts",
                    page_id=page_id,
                    rev_id=rev_id,
                    reason=exc.reason,
                )
                return await _fetch_textextracts(exc.reason, attempts, deadline)
            except Exception as exc:
                logger.warning(
                    "wiki_parsoid_parse_exception_trying_textextracts",
                    page_id=page_id,
                    rev_id=rev_id,
                    error_type=type(exc).__name__,
                )
                return await _fetch_textextracts("parse_error", attempts, deadline)

            return FetchResult(
                article=article,
                raw_html=body,
                raw_bytes=len(body),
                attempts=attempts,
                used_fallback=False,
            )

        return await self._run_with_limiter(
            op="fetch",
            run_id=run_id,
            on_waiting=on_waiting,
            fallback_wait_seconds=None,
            fn=_do_fetch,
        )
