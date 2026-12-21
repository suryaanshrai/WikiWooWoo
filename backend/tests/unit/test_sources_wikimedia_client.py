"""Wikimedia client: API errors, time limits and limiter etiquette (REL-3, NFR-3, D-40)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
import respx

from wikiwoowoo.sources.wikimedia import (
    ACTION_API_URL,
    REST_REVISION_HTML_TMPL,
    REST_SEARCH_URL,
    WikimediaClient,
    WikimediaError,
)

pytestmark = pytest.mark.unit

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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
@respx.mock
async def test_waiting_for_the_limiter_does_not_use_up_the_request_time() -> None:
    respx.get(ACTION_API_URL).mock(return_value=httpx.Response(200, json=LOOKUP_OK))
    async with httpx.AsyncClient() as http:
        client = _client(http, CountingLimiter(wait=0.3), deadline=0.2)
        assert (await client.lookup_titles(["Solar"]))[0].page_id == 5


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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
