"""Reverse-proxy SSE streaming self-test endpoint and verifier (D-64, D-79 C-3)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog
import typer
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from psycopg import AsyncConnection

from wikiwoowoo.api.deps import StateDep
from wikiwoowoo.api.sse import SSE_HEADERS, format_sse_frame
from wikiwoowoo.core.config import load_settings
from wikiwoowoo.core.errors import NotFoundError
from wikiwoowoo.core.metrics import wk_stream_selftest_ok
from wikiwoowoo.db.repos.limits import TokenBucketLimiter

logger = structlog.get_logger(__name__)

router = APIRouter(tags=["selftest"])

SELFTEST_HEADER = "X-WK-Selftest"
SELFTEST_WINDOW_SECONDS = 60
SELFTEST_TICK_SECONDS = 2.0  # D-79 C-3: 3 ticks at t=0s, 2s, 4s
SELFTEST_TICK_COUNT = 3
_selftest_rate_limiter = TokenBucketLimiter(capacity=10, window_seconds=60)


class NonceReplayCache:
    """Thread-safe single-use nonce cache for ``X-WK-Selftest``."""

    def __init__(self, ttl_seconds: int = 120) -> None:
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}

    def consume(self, nonce: str, *, now: float | None = None) -> bool:
        ts = time.time() if now is None else now
        with self._lock:
            expired = [k for k, v in self._seen.items() if ts - v > self._ttl]
            for k in expired:
                del self._seen[k]
            if nonce in self._seen:
                return False
            self._seen[nonce] = ts
            return True


_nonce_cache = NonceReplayCache()


def sign_selftest_header(
    selftest_key: str,
    *,
    timestamp: int | None = None,
    nonce: str | None = None,
) -> str:
    """Build ``<ts>.<nonce>.<hex_hmac>`` header value."""
    ts = int(time.time()) if timestamp is None else timestamp
    tok = nonce if nonce is not None else secrets.token_hex(16)
    msg = f"{ts}.{tok}".encode()
    sig = hmac.new(selftest_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{ts}.{tok}.{sig}"


def verify_selftest_header(
    header_value: str | None,
    selftest_key: str | None,
    *,
    now: float | None = None,
    nonce_cache: NonceReplayCache | None = None,
    window_seconds: int = SELFTEST_WINDOW_SECONDS,
) -> bool:
    """Verify HMAC signature, timestamp window, and single-use nonce."""
    if not header_value or not selftest_key:
        return False
    parts = header_value.strip().split(".")
    if len(parts) != 3:
        return False
    ts_str, nonce, provided_sig = parts
    if not nonce or len(nonce) > 128 or not provided_sig:
        return False
    try:
        ts = int(ts_str)
    except ValueError:
        return False
    current = time.time() if now is None else now
    if abs(current - ts) > window_seconds:
        return False

    msg = f"{ts}.{nonce}".encode()
    expected_sig = hmac.new(selftest_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_sig, provided_sig):
        return False

    cache = nonce_cache if nonce_cache is not None else _nonce_cache
    return cache.consume(nonce, now=current)


@router.get("/v1/_selftest/stream")
async def selftest_stream(request: Request, state: StateDep) -> StreamingResponse:
    """Emit 3 SSE ticks at 0s, 2s, 4s (D-79 C-3); rejects bad HMAC with 404."""
    selftest_key = (
        state.settings.secrets.selftest_key.get_secret_value()
        if state.settings.secrets.selftest_key is not None
        else None
    )
    if not verify_selftest_header(request.headers.get(SELFTEST_HEADER), selftest_key):
        raise NotFoundError("Not found.")

    rl = _selftest_rate_limiter.check("selftest")
    request.state.rate_limit_headers = rl.headers()
    rl.raise_if_limited("Selftest rate limit exceeded.")

    client_ip = request.client.host if request.client else "unknown"
    http_version = request.scope.get("http_version", "1.1")
    tick_interval = float(
        request.app.state.selftest_tick_seconds
        if hasattr(request.app.state, "selftest_tick_seconds")
        else SELFTEST_TICK_SECONDS
    )

    async def event_gen() -> AsyncIterator[str]:
        yield "retry: 3000\n\n"
        for idx in range(SELFTEST_TICK_COUNT):
            if idx > 0:
                await asyncio.sleep(tick_interval)
            yield format_sse_frame(
                event="selftest.tick",
                event_id=idx + 1,
                data={
                    "tick": idx + 1,
                    "server_time": datetime.now(UTC).isoformat(),
                    "client_ip": client_ip,
                    "http_version": http_version,
                },
            )

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers=dict(SSE_HEADERS),
    )


async def run_selftest_check(
    *,
    base_url: str,
    selftest_key: str,
    min_gap_seconds: float = 1.5,
    max_first_byte_seconds: float = 1.5,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Hit ``GET {base_url}/v1/_selftest/stream`` and validate unbuffered SSE delivery."""
    url = f"{base_url.rstrip('/')}/v1/_selftest/stream"
    headers = {SELFTEST_HEADER: sign_selftest_header(selftest_key)}
    checks: dict[str, Any] = {}
    ticks: list[float] = []
    start = time.monotonic()

    owned_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0)
    try:
        async with client.stream("GET", url, headers=headers) as resp:
            checks["status_code"] = resp.status_code
            checks["content_type"] = resp.headers.get("content-type", "")
            checks["content_encoding"] = resp.headers.get("content-encoding")
            checks["http_version"] = resp.http_version
            if resp.status_code != 200:
                ok = False
                checks["error"] = f"unexpected_status_{resp.status_code}"
            else:
                first_byte_at: float | None = None
                async for line in resp.aiter_lines():
                    if first_byte_at is None and line:
                        first_byte_at = time.monotonic() - start
                    if line.startswith("event: selftest.tick"):
                        ticks.append(time.monotonic())
                checks["first_byte_seconds"] = (
                    round(first_byte_at, 3) if first_byte_at is not None else None
                )
                checks["tick_count"] = len(ticks)
                gaps = [round(ticks[i] - ticks[i - 1], 3) for i in range(1, len(ticks))]
                checks["gaps_seconds"] = gaps
                no_compression = not checks["content_encoding"]
                ct_ok = "text/event-stream" in checks["content_type"].lower()
                first_ok = first_byte_at is not None and first_byte_at <= max_first_byte_seconds
                gaps_ok = len(ticks) == SELFTEST_TICK_COUNT and all(
                    g >= min_gap_seconds for g in gaps
                )
                ok = no_compression and ct_ok and first_ok and gaps_ok
    except Exception as exc:
        ok = False
        checks["error"] = f"unreachable_from_self: {type(exc).__name__}"
        logger.warning("selftest_stream_failed", error=checks["error"])
    finally:
        if owned_client:
            await client.aclose()

    result: dict[str, Any] = {
        "ok": ok,
        "at": datetime.now(UTC).isoformat(),
        "checks": checks,
    }
    wk_stream_selftest_ok.set(1 if ok else 0)
    return result


async def record_selftest_flag(conn: AsyncConnection[Any], result: dict[str, Any]) -> None:
    """Persist ``service_flags.selftest_stream`` result."""
    await conn.execute(
        """
        INSERT INTO service_flags (key, value, updated_at)
        VALUES ('selftest_stream', %s::jsonb, now())
        ON CONFLICT (key) DO UPDATE
            SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at
        """,
        (json.dumps(result),),
    )


def run_cli_selftest(*, long: bool = False) -> None:
    """CLI entrypoint for ``wikiwoowoo selftest stream [--long]``."""
    settings = load_settings()
    if settings.secrets.selftest_key is None:
        typer.echo("Missing selftest_key secret.", err=True)
        raise typer.Exit(code=1)
    result = asyncio.run(
        run_selftest_check(
            base_url=settings.PUBLIC_BASE_URL,
            selftest_key=settings.secrets.selftest_key.get_secret_value(),
        )
    )
    if long:
        result["long_mode"] = True
    typer.echo(json.dumps(result, indent=2))
    if not result["ok"]:
        raise typer.Exit(code=1)
