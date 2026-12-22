"""Requests to Wikipedia: shared permit, time limits, retries and back-off."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx
from structlog.contextvars import bound_contextvars

from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.metrics import wk_wiki_requests_total
from wikiwoowoo.core.text import one_line
from wikiwoowoo.sources.limiter import WikiLimiter

logger = get_logger(__name__)

WIKI_HOST = "en.wikipedia.org"
APP_VERSION = "0.1.0"

CONNECT_TIMEOUT_SECONDS = 5.0
READ_TIMEOUT_SECONDS = 15.0
OPERATION_DEADLINE_SECONDS = 45.0
MAX_ATTEMPTS = 3
RETRY_DELAYS_SECONDS = (1.0, 3.0)
MAX_RETRY_AFTER_SECONDS = 10.0


class WikimediaError(RuntimeError):
    """``reason`` is a short code that ends up in events and gaps."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def build_user_agent(contact: str) -> str:
    """Wikimedia asks every client to name itself and a contact."""
    return f"WikiWooWoo/{APP_VERSION} ({one_line(contact)}) httpx/{httpx.__version__}"


@dataclass(frozen=True, slots=True)
class WikiResponse:
    status: int
    headers: httpx.Headers
    body: bytes


class WikimediaHttp:
    def __init__(
        self,
        *,
        user_agent_contact: str,
        limiter: WikiLimiter | None,
        http_client: httpx.AsyncClient | None,
        retry_delays: tuple[float, ...],
        deadline_seconds: float,
    ) -> None:
        self._limiter = limiter
        self._given_client = http_client
        self._own_client: httpx.AsyncClient | None = None
        self._retry_delays = retry_delays
        self._deadline_seconds = deadline_seconds
        self._headers = {
            "User-Agent": build_user_agent(user_agent_contact),
            "Accept-Encoding": "gzip",
        }

    def _client(self) -> httpx.AsyncClient:
        if self._given_client is not None:
            return self._given_client
        if self._own_client is None:
            self._own_client = httpx.AsyncClient(http2=True, follow_redirects=False)
        return self._own_client

    async def aclose(self) -> None:
        if self._own_client is not None:
            await self._own_client.aclose()
            self._own_client = None

    async def with_permit[T](
        self,
        operation: Callable[[float], Awaitable[T]],
        *,
        op: str,
        run_id: UUID | None,
        on_waiting: Callable[[float], Awaitable[None]] | None,
    ) -> T:
        """Run ``operation(deadline)`` under a shared permit; its time starts with the permit."""

        async def timed() -> T:
            # Also ends a slow download: the read timeout restarts with every byte, and the
            # operation must finish before the permit lease (60 s) runs out.
            async with asyncio.timeout(self._deadline_seconds):
                return await operation(time.monotonic() + self._deadline_seconds)

        try:
            if self._limiter is None:
                return await timed()
            async with self._limiter.acquire(
                # Unique, so that a late release cannot free a slot someone else has taken over.
                holder=f"worker:{uuid4().hex}",
                op=op,
                run_id=run_id,
                on_waiting=on_waiting,
            ) as permit:
                # Bound, so that the log line of each request below has it.
                with bound_contextvars(waited_ms=int(permit.waited_seconds * 1000)):
                    return await timed()
        except TimeoutError as exc:  # the wait for the permit, or the operation itself
            raise WikimediaError("timeout", str(exc) or f"Operation timed out: {op}") from exc

    async def get(
        self,
        url: str,
        *,
        op: str,
        deadline: float,
        params: dict[str, str] | None = None,
        read_timeout: float = READ_TIMEOUT_SECONDS,
        max_bytes: int | None = None,
        has_token: bool = True,
    ) -> WikiResponse:
        """Return a response with status 200, or raise ``WikimediaError``.

        The permit came with one token; retries and later requests must take their own.
        """
        refuse_other_hosts(url)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if time.monotonic() >= deadline:
                raise WikimediaError("timeout", f"Operation deadline exceeded for {op}")
            if (attempt > 1 or not has_token) and self._limiter is not None:
                await self._limiter.wait_for_token(
                    op=op, max_wait_seconds=max(0.1, deadline - time.monotonic())
                )
            delay: float | None = None
            started = time.monotonic()
            try:
                response = await self._send(
                    url, op=op, params=params, read_timeout=read_timeout, max_bytes=max_bytes
                )
            except httpx.TimeoutException as exc:
                error = WikimediaError("timeout", f"Timeout on {op}")
                _log_failed_request(op, "timeout", attempt, exc)
            except httpx.RequestError as exc:
                error = WikimediaError("upstream_error", f"Connection error on {op}")
                _log_failed_request(op, "connection_error", attempt, exc)
            else:
                status_class = _status_class(response.status)
                wk_wiki_requests_total.labels(op=op, status_class=status_class).inc()
                logger.info(
                    "wiki_request",
                    op=op,
                    status_code=response.status,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    attempt=attempt,
                    bytes=len(response.body),
                )
                if response.status == 200 and not _is_overloaded(response):
                    return response
                error, delay = await self._check_refusal(response, op)

            if attempt < MAX_ATTEMPTS:
                if delay is None:
                    delay = self._retry_delay(attempt)
                await asyncio.sleep(min(delay, max(0.05, deadline - time.monotonic())))
        raise error

    async def _send(
        self,
        url: str,
        *,
        op: str,
        params: dict[str, str] | None,
        read_timeout: float,
        max_bytes: int | None,
    ) -> WikiResponse:
        timeout = httpx.Timeout(
            connect=CONNECT_TIMEOUT_SECONDS, read=read_timeout, write=10.0, pool=10.0
        )
        async with self._client().stream(
            "GET", url, params=params, headers=self._headers, timeout=timeout
        ) as response:
            body = bytearray()
            async for part in response.aiter_bytes():
                body += part
                if max_bytes is not None and response.status_code == 200 and len(body) > max_bytes:
                    wk_wiki_requests_total.labels(op=op, status_class="too_large").inc()
                    raise WikimediaError("too_large", f"Response exceeded {max_bytes} bytes")
        return WikiResponse(response.status_code, response.headers, bytes(body))

    async def _check_refusal(
        self, response: WikiResponse, op: str
    ) -> tuple[WikimediaError, float | None]:
        """Return the error and how long Wikipedia asks us to wait; raise if waiting is no use."""
        status = response.status
        if status == 403:
            raise WikimediaError("blocked", f"HTTP 403 blocked by Wikimedia on {op}")
        if status == 404:
            raise WikimediaError("not_found", f"HTTP 404 not found on {op}")

        asked_wait = _parse_retry_after(response.headers)
        if status == 200:
            reason, wait = "maxlag", asked_wait or 5.0
        elif status == 429 or (status == 503 and asked_wait is not None):
            reason, wait = "rate_limited", 2.0 if asked_wait is None else asked_wait
        elif status in (502, 503, 504):
            return WikimediaError("upstream_error", f"Wikimedia HTTP {status} on {op}"), None
        else:
            raise WikimediaError("upstream_error", f"Unexpected HTTP {status} on {op}")

        if self._limiter is not None:
            await self._limiter.record_backoff(wait)
        if wait > MAX_RETRY_AFTER_SECONDS:
            raise WikimediaError(reason, f"Wikimedia asks to wait {wait}s on {op}")
        return WikimediaError(reason, f"Wikimedia refused {op} (HTTP {status})"), wait

    def _retry_delay(self, attempt: int) -> float:
        base = self._retry_delays[min(attempt, len(self._retry_delays)) - 1]
        return base + random.uniform(0.0, min(0.5, base * 0.25))  # noqa: S311


def refuse_other_hosts(url: str) -> None:
    parsed = httpx.URL(url)
    if parsed.scheme != "https" or parsed.host != WIKI_HOST:
        raise WikimediaError("off_wiki", f"Refused disallowed host: {parsed.host}")


def _is_overloaded(response: WikiResponse) -> bool:
    """An overloaded server answers with HTTP 200 and names the error in a header."""
    return bool(response.headers.get("mediawiki-api-error") == "maxlag")


def _log_failed_request(op: str, reason: str, attempt: int, exc: Exception) -> None:
    status_class = "timeout" if reason == "timeout" else "conn_err"
    wk_wiki_requests_total.labels(op=op, status_class=status_class).inc()
    logger.warning(
        "wiki_request_error",
        op=op,
        reason=reason,
        attempt=attempt,
        error_type=type(exc).__name__,
    )


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    try:
        return max(0.0, float(headers["retry-after"]))
    except (KeyError, ValueError):
        return None


def _status_class(status_code: int) -> str:
    first_digit = status_code // 100
    return f"{first_digit}xx" if first_digit in (2, 4, 5) else "other"
