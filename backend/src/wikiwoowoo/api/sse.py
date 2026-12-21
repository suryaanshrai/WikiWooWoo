"""SSE EventHub (LISTEN wk_events / wk_user), wire framing, and per-user stream caps (ADR-012)."""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from collections import defaultdict
from contextlib import suppress
from typing import Any

import psycopg
import structlog

from wikiwoowoo.core.errors import RateLimitedError
from wikiwoowoo.core.metrics import wk_sse_connections_active, wk_sse_listen_connected

logger = structlog.get_logger(__name__)

MAX_CONCURRENT_STREAMS_PER_USER = 6
SSE_HEADERS: dict[str, str] = {
    "Content-Type": "text/event-stream; charset=utf-8",
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def format_sse_frame(
    *,
    event: str,
    data: dict[str, Any],
    event_id: int | str | None = None,
) -> str:
    """Serialize one SSE event frame with optional ``id:`` line."""
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    encoded = json.dumps(data, separators=(",", ":"), default=str)
    lines.append(f"data: {encoded}")
    return "\n".join(lines) + "\n\n"


class EventHub:
    """In-process fanout hub backed by one dedicated Postgres ``LISTEN`` connection.

    Also enforces the per-user concurrent SSE stream cap across both run and user streams.
    """

    def __init__(
        self,
        db_url: str,
        *,
        process_label: str = "api",
        max_streams_per_user: int = MAX_CONCURRENT_STREAMS_PER_USER,
    ) -> None:
        self._db_url = db_url
        self._process_label = process_label
        self._max_streams_per_user = max_streams_per_user

        self._run_subs: dict[uuid.UUID, set[asyncio.Queue[int]]] = defaultdict(set)
        self._user_subs: dict[uuid.UUID, set[asyncio.Queue[tuple[str, dict[str, Any]]]]] = (
            defaultdict(set)
        )
        self._stream_lock = threading.Lock()
        self._user_stream_counts: dict[uuid.UUID, int] = defaultdict(int)

        self._connected = False
        self._stop_event = asyncio.Event()
        self._ready_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def is_listen_connected(self) -> bool:
        return self._connected

    def active_stream_count(self, user_id: uuid.UUID) -> int:
        with self._stream_lock:
            return self._user_stream_counts.get(user_id, 0)

    def acquire_stream(self, user_id: uuid.UUID, *, stream_type: str) -> None:
        """Reserve one concurrent SSE slot for ``user_id`` or raise HTTP 429."""
        with self._stream_lock:
            current = self._user_stream_counts.get(user_id, 0)
            if current >= self._max_streams_per_user:
                raise RateLimitedError(
                    f"Maximum of {self._max_streams_per_user} concurrent event streams reached.",
                    code="too_many_streams",
                    retry_after_seconds=5,
                    details={"max_streams": self._max_streams_per_user},
                )
            self._user_stream_counts[user_id] = current + 1
        wk_sse_connections_active.labels(stream_type=stream_type).inc()

    def release_stream(self, user_id: uuid.UUID, *, stream_type: str) -> None:
        """Release a previously reserved SSE slot for ``user_id``."""
        with self._stream_lock:
            current = self._user_stream_counts.get(user_id, 0)
            if current <= 1:
                self._user_stream_counts.pop(user_id, None)
            else:
                self._user_stream_counts[user_id] = current - 1
        wk_sse_connections_active.labels(stream_type=stream_type).dec()

    def subscribe_run(self, run_id: uuid.UUID) -> asyncio.Queue[int]:
        q: asyncio.Queue[int] = asyncio.Queue(maxsize=64)
        self._run_subs[run_id].add(q)
        return q

    def unsubscribe_run(self, run_id: uuid.UUID, q: asyncio.Queue[int]) -> None:
        subs = self._run_subs.get(run_id)
        if subs is not None:
            subs.discard(q)
            if not subs:
                self._run_subs.pop(run_id, None)

    def subscribe_user(self, user_id: uuid.UUID) -> asyncio.Queue[tuple[str, dict[str, Any]]]:
        q: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize=128)
        self._user_subs[user_id].add(q)
        return q

    def unsubscribe_user(
        self,
        user_id: uuid.UUID,
        q: asyncio.Queue[tuple[str, dict[str, Any]]],
    ) -> None:
        subs = self._user_subs.get(user_id)
        if subs is not None:
            subs.discard(q)
            if not subs:
                self._user_subs.pop(user_id, None)

    def start(self) -> None:
        if self._task is None and self._db_url:
            self._stop_event.clear()
            self._task = asyncio.create_task(self._listen_loop(), name="wk-event-hub")

    async def wait_ready(self, wait_seconds: float = 2.0) -> bool:
        with suppress(TimeoutError):
            async with asyncio.timeout(wait_seconds):
                await self._ready_event.wait()
        return self._connected

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._connected = False
        wk_sse_listen_connected.labels(process=self._process_label).set(0)

    def _dispatch_run_notify(self, payload: str) -> None:
        try:
            parsed = json.loads(payload)
            run_id = uuid.UUID(str(parsed["run_id"]))
            seq = int(parsed.get("seq", 0))
        except Exception:
            return
        for q in list(self._run_subs.get(run_id, ())):
            try:
                q.put_nowait(seq)
            except asyncio.QueueFull:
                # Subscriber will re-read all missing rows from Postgres on next wakeup.
                pass

    def _dispatch_user_notify(self, payload: str) -> None:
        try:
            parsed = json.loads(payload)
            user_id = uuid.UUID(str(parsed["user_id"]))
            event = str(parsed["event"])
            data = parsed.get("data", {})
            if not isinstance(data, dict):
                data = {}
        except Exception:
            return
        for q in list(self._user_subs.get(user_id, ())):
            try:
                q.put_nowait((event, data))
            except asyncio.QueueFull:
                pass

    async def _listen_loop(self) -> None:
        backoff = 0.5
        while not self._stop_event.is_set():
            try:
                async with await psycopg.AsyncConnection.connect(
                    self._db_url,
                    autocommit=True,
                ) as conn:
                    await conn.execute("LISTEN wk_events")
                    await conn.execute("LISTEN wk_user")
                    self._connected = True
                    self._ready_event.set()
                    wk_sse_listen_connected.labels(process=self._process_label).set(1)
                    backoff = 0.5
                    logger.info("event_hub_listening", process=self._process_label)

                    async for notify in conn.notifies():
                        if self._stop_event.is_set():
                            break
                        if notify.channel == "wk_events":
                            self._dispatch_run_notify(notify.payload)
                        elif notify.channel == "wk_user":
                            self._dispatch_user_notify(notify.payload)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._connected = False
                wk_sse_listen_connected.labels(process=self._process_label).set(0)
                logger.warning(
                    "event_hub_disconnected",
                    process=self._process_label,
                    error=type(exc).__name__,
                    retry_in=backoff,
                )
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                backoff = min(5.0, backoff * 2)
            finally:
                self._connected = False
                wk_sse_listen_connected.labels(process=self._process_label).set(0)
