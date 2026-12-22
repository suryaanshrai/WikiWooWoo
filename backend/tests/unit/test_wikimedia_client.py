"""The Wikipedia client: backups, API errors, time limits and permits."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
import respx

from wikiwoowoo.sources.tavily import (
    TAVILY_SEARCH_URL,
    TavilySearchClient,
    map_wikipedia_url_to_title,
)
from wikiwoowoo.sources.wiki_http import WikimediaError, build_user_agent, refuse_other_hosts
from wikiwoowoo.sources.wikimedia import (
    ACTION_API_URL,
    REST_REVISION_HTML_TMPL,
    REST_SEARCH_URL,
    WikimediaClient,
)

pytestmark = pytest.mark.unit


def test_only_english_wikipedia_article_links_are_accepted() -> None:
    assert map_wikipedia_url_to_title(
        "https://en.wikipedia.org/wiki/Python_(programming_language)"
    ) == ("Python (programming language)")
    assert map_wikipedia_url_to_title("https://en.wikipedia.org/wiki/Caf%C3%A9") == "Café"
    assert map_wikipedia_url_to_title("https://en.wikipedia.org/wiki/Special:Search") is None
    assert map_wikipedia_url_to_title("https://en.wikipedia.org/wiki/Talk:Python") is None
    assert map_wikipedia_url_to_title("https://fr.wikipedia.org/wiki/Python") is None
    assert map_wikipedia_url_to_title("https://example.com/wiki/Python") is None
    assert map_wikipedia_url_to_title("https://en.wikipedia.org/w/index.php?title=Foo") is None


@respx.mock
async def test_search_and_fetch_use_their_backups_and_report_errors() -> None:
    ua = build_user_agent("https://example.com; ops@example.com")
    assert ua.startswith("WikiWooWoo/0.1.0 (https://example.com; ops@example.com) httpx/")

    async with httpx.AsyncClient() as http_client:
        client = WikimediaClient(
            user_agent_contact="https://example.com; ops@example.com",
            http_client=http_client,
            retry_delays=(0.01, 0.01),
            background=True,
        )

        route = respx.get(ACTION_API_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "query": {
                        "searchinfo": {"totalhits": 2},
                        "pages": [
                            {
                                "index": 2,
                                "pageid": 20,
                                "ns": 0,
                                "title": "Apple",
                                "description": "Edible fruit",
                                "extract": "An apple is a fruit.",
                                "lastrevid": 200,
                                "length": 5000,
                                "canonicalurl": "https://en.wikipedia.org/wiki/Apple",
                            },
                            {
                                "index": 1,
                                "pageid": 10,
                                "ns": 0,
                                "title": "Apple Inc.",
                                "description": "Tech company",
                                "extract": "Apple Inc. is a company.",
                                "lastrevid": 100,
                                "length": 9000,
                                "canonicalurl": "https://en.wikipedia.org/wiki/Apple_Inc.",
                            },
                            {
                                "index": 3,
                                "pageid": 30,
                                "ns": 0,
                                "title": "Apple (disambiguation)",
                                "lastrevid": 300,
                                "length": 900,
                                "pageprops": {"disambiguation": ""},
                            },
                        ],
                    }
                },
            )
        )
        res = await client.search("Apple")
        assert res.route == "action"
        assert [(c.title, c.is_disambiguation) for c in res.candidates] == [
            ("Apple Inc.", False),
            ("Apple", False),
            ("Apple (disambiguation)", True),
        ]
        assert route.calls[0].request.headers["User-Agent"] == ua
        assert "maxlag=5" in unquote(str(route.calls[0].request.url))

        # The first search API is down: the second one is used.
        respx.get(ACTION_API_URL).mock(
            side_effect=[
                httpx.Response(503),
                httpx.Response(503),
                httpx.Response(503),
                httpx.Response(
                    200,
                    json={
                        "query": {
                            "pages": [
                                {
                                    "pageid": 30,
                                    "ns": 0,
                                    "title": "Python (programming language)",
                                    "lastrevid": 300,
                                    "length": 1000,
                                    "description": "Programming language",
                                    "extract": "Python is a language.",
                                    "canonicalurl": "https://en.wikipedia.org/wiki/Python_(programming_language)",
                                }
                            ]
                        }
                    },
                ),
            ]
        )
        respx.get(REST_SEARCH_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "pages": [
                        {
                            "title": "Python (programming language)",
                            "excerpt": "<span>Python</span> is high-level",
                            "description": "Language",
                        }
                    ]
                },
            )
        )
        fb = await client.search("Python")
        assert fb.route == "rest_fallback"
        assert fb.candidates[0].page_id == 30

        # A page known to be too large is not even requested.
        with pytest.raises(WikimediaError) as exc_big:
            await client.fetch_article(
                page_id=1,
                rev_id=1,
                title="Huge",
                canonical_url="https://en.wikipedia.org/wiki/Huge",
                length_bytes=2_000_000,
            )
        assert exc_big.value.reason == "too_large"

        # No HTML: the plain text API is used.
        respx.get(REST_REVISION_HTML_TMPL.format(rev_id=555)).mock(
            return_value=httpx.Response(
                200, headers={"content-revision-id": "555"}, text="<html></html>"
            )
        )
        respx.get(ACTION_API_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "query": {
                        "pages": [
                            {
                                "pageid": 55,
                                "extract": "Lead fallback text.\n\n== Section ==\nBody text.",
                                "revisions": [{"revid": 556}],
                            }
                        ]
                    }
                },
            )
        )
        fetched = await client.fetch_article(
            page_id=55,
            rev_id=555,
            title="FallbackPage",
            canonical_url="https://en.wikipedia.org/wiki/FallbackPage",
        )
        assert fetched.used_fallback is True
        assert fetched.article.extraction_source == "textextracts"
        assert fetched.article.rev_id == 556

        # Only Wikipedia hosts may be called.
        with pytest.raises(WikimediaError) as exc_host:
            refuse_other_hosts("https://evil.example.com/wiki/Foo")
        assert exc_host.value.reason == "off_wiki"

        respx.post(TAVILY_SEARCH_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {"url": "https://en.wikipedia.org/wiki/Special:Random", "content": "skip"},
                        {
                            "url": "https://en.wikipedia.org/wiki/Solar_power",
                            "content": "Solar overview",
                        },
                        {"url": "https://de.wikipedia.org/wiki/Sonne", "content": "skip de"},
                    ]
                },
            )
        )
        tav = TavilySearchClient(api_key="test-key", http_client=http_client)
        hits = await tav.search("solar power")
        assert len(hits) == 1
        assert hits[0].title == "Solar power"


# Real shape with errorformat=plaintext: HTTP 200 and an "errors" list, not "error".
API_ERROR = {"errors": [{"code": "cirrussearch-too-busy-error", "text": "Search is too busy."}]}
LOOKUP_OK = {
    "query": {"pages": [{"pageid": 5, "ns": 0, "title": "Solar", "lastrevid": 50, "length": 9}]}
}


class CountingLimiter:
    """Counts what a run takes from the shared limiter."""

    def __init__(self, wait: float = 0.0) -> None:
        self.tokens = 0
        self.holders: list[str] = []
        self._wait = wait

    @asynccontextmanager
    async def acquire(self, *, holder: str, **_: Any) -> AsyncIterator[None]:
        await asyncio.sleep(self._wait)
        self.holders.append(holder)
        self.tokens += 1
        yield

    async def wait_for_token(self, **_: Any) -> None:
        self.tokens += 1

    async def record_backoff(self, seconds: float) -> None:
        return None


def _client(http: httpx.AsyncClient, limiter: Any = None, deadline: float = 5.0) -> WikimediaClient:
    return WikimediaClient(
        user_agent_contact="https://example.com",
        http_client=http,
        limiter=limiter,
        retry_delays=(0.0,),
        op_deadline_seconds=deadline,
    )


async def _fetch(client: WikimediaClient) -> Any:
    return await client.fetch_article(page_id=5, rev_id=50, title="Solar", canonical_url="u")


@respx.mock
@pytest.mark.parametrize(
    "bad", [httpx.Response(200, json=API_ERROR), httpx.Response(200, text="<html>oops</html>")]
)
async def test_api_error_with_status_200_is_an_error_not_an_empty_result(
    bad: httpx.Response,
) -> None:
    respx.get(REST_SEARCH_URL).mock(
        return_value=httpx.Response(200, json={"pages": [{"title": "Solar"}]})
    )
    action = respx.get(ACTION_API_URL)
    async with httpx.AsyncClient() as http:
        client = _client(http)
        # A search that Wikipedia refused must use the fallback, not report "no results".
        action.mock(side_effect=[bad, httpx.Response(200, json=LOOKUP_OK)])
        result = await client.search("solar")
        assert (result.route, [c.page_id for c in result.candidates]) == ("rest_fallback", [5])

        # A fetch must not record the article as missing (a definitive failure).
        respx.get(REST_REVISION_HTML_TMPL.format(rev_id=50)).mock(return_value=httpx.Response(500))
        action.mock(side_effect=None, return_value=bad)
        with pytest.raises(WikimediaError) as exc:
            await _fetch(client)
        assert exc.value.reason == "upstream_error"


@respx.mock
async def test_waiting_for_the_limiter_does_not_use_up_the_request_time() -> None:
    respx.get(ACTION_API_URL).mock(return_value=httpx.Response(200, json=LOOKUP_OK))
    async with httpx.AsyncClient() as http:
        client = _client(http, CountingLimiter(wait=0.3), deadline=0.2)
        assert (await client.lookup_titles(["Solar"]))[0].page_id == 5


@respx.mock
async def test_a_slow_response_is_cut_at_the_operation_deadline() -> None:
    # The read timeout restarts with every byte, and the shared permit expires after 60 s.
    async def slow(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(2)
        return httpx.Response(200, json=LOOKUP_OK)

    respx.get(ACTION_API_URL).mock(side_effect=slow)
    async with httpx.AsyncClient() as http:
        with pytest.raises(WikimediaError) as exc:
            await _client(http, deadline=0.1).lookup_titles(["Solar"])
        assert exc.value.reason == "timeout"


@respx.mock
async def test_every_request_takes_a_token_and_every_permit_its_own_holder() -> None:
    respx.get(ACTION_API_URL).mock(
        side_effect=[httpx.Response(500), httpx.Response(200, json=LOOKUP_OK)]
    )
    respx.get(REST_SEARCH_URL).mock(
        return_value=httpx.Response(200, json={"pages": [{"title": "Solar"}]})
    )
    limiter = CountingLimiter()
    async with httpx.AsyncClient() as http:
        client = _client(http, limiter)
        # Action search, REST search, metadata lookup.
        assert (await client.search("solar")).route == "rest_fallback"
        assert respx.calls.call_count == limiter.tokens == 3

        respx.get(REST_REVISION_HTML_TMPL.format(rev_id=50)).mock(return_value=httpx.Response(500))
        respx.get(ACTION_API_URL).mock(
            side_effect=None,
            return_value=httpx.Response(
                200, json={"query": {"pages": [{"pageid": 5, "extract": "Solar text."}]}}
            ),
        )
        assert (await _fetch(client)).used_fallback
        assert respx.calls.call_count == limiter.tokens == 5
    # A late release by one holder must not free a permit that another one took over.
    assert len(set(limiter.holders)) == 2


@respx.mock
async def test_picture_comes_from_the_wikimedia_host_only() -> None:
    thumbnails: list[Any] = [
        "https://thumb.wikimedia.org/wikipedia/commons/thumb/c/ce/T.jpg/250px-T.jpg?utm_source=x",
        "https://upload.wikimedia.org.evil.example/T.jpg",
        "https://upload.wikimedia.org@evil.example/T.jpg",
        "http://upload.wikimedia.org/T.jpg",
        "javascript:alert(1)",
        "https://[broken",
        None,
    ]
    pages = [
        {
            "pageid": n,
            "ns": 0,
            "title": f"Page {n}",
            "pageimage": "T_(1912).jpg",
            "thumbnail": {"source": source, "width": 250, "height": 333},
        }
        for n, source in enumerate(thumbnails)
    ] + [{"pageid": 90, "ns": 0, "title": "Plain"}]
    route = respx.get(ACTION_API_URL).mock(
        return_value=httpx.Response(200, json={"query": {"pages": pages}})
    )
    client = WikimediaClient(user_agent_contact="https://example.com")
    entries = await client.lookup_titles([str(page["title"]) for page in pages])
    await client.aclose()
    assert entries[0].picture == {
        "url": "https://upload.wikimedia.org/wikipedia/commons/thumb/c/ce/T.jpg/250px-T.jpg",
        "width": 250,
        "height": 333,
        "page_url": "https://en.wikipedia.org/wiki/File:T_(1912).jpg",
    }
    assert [entry.picture for entry in entries[1:]] == [None] * len(entries[1:])
    assert not any(entry.missing for entry in entries)
    params = route.calls[0].request.url.params
    assert (params["pithumbsize"], params["pilicense"]) == ("250", "free")
