"""Flagged Tavily search-only discovery fallback (D-63, D-79 C-7)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlparse

import httpx
from psycopg import AsyncConnection

from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.metrics import wk_tavily_fallback_total
from wikiwoowoo.db.repos.limits import check_fixed_window

logger = get_logger(__name__)

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
_ALLOWED_WIKI_HOST = "en.wikipedia.org"
_WIKI_PATH_PREFIX = "/wiki/"
_NON_ARTICLE_PREFIXES = (
    "special:",
    "talk:",
    "user:",
    "user_talk:",
    "wikipedia:",
    "wikipedia_talk:",
    "file:",
    "file_talk:",
    "mediawiki:",
    "mediawiki_talk:",
    "template:",
    "template_talk:",
    "help:",
    "help_talk:",
    "category:",
    "category_talk:",
    "portal:",
    "portal_talk:",
    "draft:",
    "draft_talk:",
    "module:",
    "module_talk:",
    "book:",
    "timedtext:",
    "media:",
)


@dataclass(frozen=True, slots=True)
class TavilyHit:
    """Mapped English Wikipedia article candidate from Tavily search (C-7)."""

    rank: int
    title: str
    url: str
    overview: str


class TavilyFallbackError(RuntimeError):
    """Raised when Tavily fallback fails or cannot be executed."""


def map_wikipedia_url_to_title(url: str) -> str | None:
    """Extract an article title from an ``en.wikipedia.org/wiki/...`` URL.

    Returns ``None`` for non-article namespaces (``Special:``, ``Talk:``, etc.),
    other hosts/languages, or malformed URLs.
    """
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    if (parsed.hostname or "").lower() != _ALLOWED_WIKI_HOST:
        return None
    if not parsed.path.startswith(_WIKI_PATH_PREFIX):
        return None
    raw_title = parsed.path[len(_WIKI_PATH_PREFIX) :]
    if not raw_title:
        return None
    title = unquote(raw_title).strip()
    if not title or "/" in title and title.lower().startswith("special:"):
        return None
    lower = title.lower().replace(" ", "_")
    if any(lower.startswith(prefix) for prefix in _NON_ARTICLE_PREFIXES):
        return None
    # Disallow Main_Page? No, let regular lookup decide.
    return title.replace("_", " ")


async def reserve_tavily_credit(
    conn: AsyncConnection[Any],
    *,
    daily_cap: int = 500,
    now: datetime | None = None,
) -> bool:
    """Atomically consume 1 daily Tavily credit using ``rate_counters``."""
    if daily_cap <= 0:
        return False
    ts = now if now is not None else datetime.now(UTC)
    day_start = datetime(ts.year, ts.month, ts.day, tzinfo=UTC)
    res = await check_fixed_window(
        conn,
        subject="service:tavily",
        bucket="daily_credits",
        limit=daily_cap,
        window_seconds=86400,
        now=day_start,
    )
    return res.allowed


class TavilySearchClient:
    """Search-only Tavily client restricted to ``en.wikipedia.org`` (D-63)."""

    def __init__(
        self,
        *,
        api_key: str,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 15.0,
        daily_credit_cap: int = 500,
    ) -> None:
        self._api_key = api_key
        self._external_client = http_client
        self._timeout = timeout_seconds
        self._daily_credit_cap = daily_credit_cap

    @property
    def daily_credit_cap(self) -> int:
        return self._daily_credit_cap

    async def search(
        self,
        query: str,
        *,
        max_results: int = 10,
    ) -> list[TavilyHit]:
        """Execute a basic Tavily search restricted to ``en.wikipedia.org``."""
        payload = {
            "query": query[:300],
            "search_depth": "basic",
            "include_domains": [_ALLOWED_WIKI_HOST],
            "max_results": max(1, min(20, max_results)),
            "include_answer": False,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        async def _do_post(client: httpx.AsyncClient) -> dict[str, Any]:
            resp = await client.post(
                TAVILY_SEARCH_URL,
                json=payload,
                headers=headers,
                timeout=self._timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                raise TavilyFallbackError("Unexpected Tavily response shape")
            return data

        try:
            if self._external_client is not None:
                data = await _do_post(self._external_client)
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    data = await _do_post(client)
        except Exception as exc:
            wk_tavily_fallback_total.labels(outcome="error").inc()
            logger.warning("tavily_fallback_failed", error_type=type(exc).__name__)
            raise TavilyFallbackError(f"Tavily search failed: {type(exc).__name__}") from exc

        hits: list[TavilyHit] = []
        seen_titles: set[str] = set()
        raw_results = data.get("results") or []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            raw_url = str(item.get("url") or "")
            title = map_wikipedia_url_to_title(raw_url)
            if not title:
                continue
            norm = title.lower()
            if norm in seen_titles:
                continue
            seen_titles.add(norm)
            canonical_url = f"https://{_ALLOWED_WIKI_HOST}/wiki/{title.replace(' ', '_')}"
            overview = str(item.get("content") or "").strip()[:600]
            hits.append(
                TavilyHit(
                    rank=len(hits) + 1,
                    title=title,
                    url=canonical_url,
                    overview=overview,
                )
            )
        wk_tavily_fallback_total.labels(outcome="ok").inc()
        return hits
