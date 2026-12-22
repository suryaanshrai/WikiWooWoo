"""Live streams: the events of one run, and the signals for one user."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from wikiwoowoo.api.deps import (
    AppState,
    BearerCtxDep,
    StateDep,
    extract_bearer_token,
    refresh_revocation_cache_if_stale,
)
from wikiwoowoo.api.sse import SSE_HEADERS, format_sse_frame
from wikiwoowoo.core.clock import next_midnight_utc
from wikiwoowoo.core.errors import BadRequestError, UnauthorizedError
from wikiwoowoo.core.metrics import wk_sse_event_lag_seconds
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import notifications as notif_repo
from wikiwoowoo.db.repos import personal_tokens as tokens_repo
from wikiwoowoo.db.repos import run_endings
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.db.repos.service_flags import get_service_flags

router = APIRouter(prefix="/v1", tags=["streaming"])

KEEPALIVE_INTERVAL_SECONDS = 15.0
RUN_POLL_FALLBACK_SECONDS = 5.0
REVOCATION_RECHECK_SECONDS = 60.0
TOKEN_EXPIRY_GRACE_SECONDS = 15.0
PERSONAL_TOKEN_STREAM_MAX_SECONDS = 3600.0
EVENTS_PER_READ = 500
RETRY_FRAME = "retry: 3000\n\n"
KEEPALIVE_FRAME = ": keepalive\n\n"


def _parse_last_event_id(request: Request) -> int:
    raw = request.headers.get("last-event-id", "").strip()
    if not raw:
        return 0
    try:
        seq = int(raw)
    except ValueError:
        seq = -1
    if seq < 0:
        raise BadRequestError(
            "Last-Event-ID header must be a non-negative integer.",
            code="invalid_last_event_id",
        )
    return seq


class _StreamGuard:
    """Tells an open stream when it must close and when it needs a keepalive."""

    def __init__(self, request: Request, ctx: UserContext, state: AppState) -> None:
        self._ctx = ctx
        self._state = state
        now = time.monotonic()
        self._closes_at = now + self._allowed_seconds(request)
        self._last_sent = now
        self._last_revocation_check = now

    def _allowed_seconds(self, request: Request) -> float:
        if self._ctx.auth_via == "personal_token":
            return PERSONAL_TOKEN_STREAM_MAX_SECONDS
        try:
            claims = self._state.jwt_manager.decode(extract_bearer_token(request))
        except UnauthorizedError:
            return 0.0
        return max(0.0, claims.exp - time.time() - TOKEN_EXPIRY_GRACE_SECONDS)

    def mark_sent(self) -> None:
        self._last_sent = time.monotonic()

    def keepalive_due(self) -> bool:
        return time.monotonic() - self._last_sent >= KEEPALIVE_INTERVAL_SECONDS

    def wait_seconds(self, longest: float) -> float:
        return min(longest, max(0.1, self._closes_at - time.monotonic()))

    async def reauth_frame(self) -> str | None:
        """Return the last frame to send once the client has to authenticate again."""
        now = time.monotonic()
        if now >= self._closes_at:
            personal = self._ctx.auth_via == "personal_token"
            reason = "stream_recycle" if personal else "token_expiring"
            return format_sse_frame(event="reauth", data={"reason": reason})
        if now - self._last_revocation_check >= REVOCATION_RECHECK_SECONDS:
            self._last_revocation_check = now
            if await self._access_revoked():
                return format_sse_frame(event="reauth", data={"reason": "session_revoked"})
        return None

    async def _access_revoked(self) -> bool:
        """Whether the session, personal token or account behind this stream has ended since."""
        ctx = self._ctx
        cache = self._state.revocation_cache
        if ctx.token_id is not None or cache.is_stale():
            async with self._state.pools.app_pool.connection() as conn:
                token_ok = ctx.token_id is None or await tokens_repo.is_personal_token_active(
                    conn, ctx.token_id
                )
                await refresh_revocation_cache_if_stale(conn, cache)
            if not token_ok:
                return True
        if cache.is_user_disabled(ctx.user_id):
            return True
        return ctx.session_id is not None and cache.is_family_revoked(ctx.session_id)


def _sse_response(frames: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(frames, media_type="text/event-stream", headers=dict(SSE_HEADERS))


@router.get("/runs/{run_id}/events")
async def stream_run_events(
    run_id: uuid.UUID,
    request: Request,
    ctx: BearerCtxDep,
    state: StateDep,
) -> StreamingResponse:
    """Send the events after ``Last-Event-ID``, then new ones until the run ends."""
    ctx.require_scope("stream")
    ctx.require_scope("runs:read")
    last_seq = _parse_last_event_id(request)
    async with state.pools.app_pool.connection() as conn:
        await runs_repo.ensure_run_owned(conn, ctx, run_id)

    hub = state.event_hub
    hub.acquire_stream(ctx.user_id, stream_type="run")
    guard = _StreamGuard(request, ctx, state)
    wakeups = hub.subscribe_run(run_id)

    async def frames() -> AsyncIterator[str]:
        seq = last_seq
        try:
            yield RETRY_FRAME
            while True:
                async with state.pools.app_pool.connection() as conn:
                    # Status first: a run finishing between the reads then gets one more pass.
                    cur = await conn.execute("SELECT status FROM runs WHERE id = %s", (run_id,))
                    run = await cur.fetchone()
                    events = await events_repo.list_events_for_run(
                        conn, run_id, after_seq=seq, limit=EVENTS_PER_READ
                    )

                for event in events:
                    seq = event["seq"]
                    lag = datetime.now(UTC) - datetime.fromisoformat(event["created_at"])
                    wk_sse_event_lag_seconds.labels(stream_type="run").observe(
                        max(0.0, lag.total_seconds())
                    )
                    yield format_sse_frame(event=event["type"], event_id=seq, data=event)
                    guard.mark_sent()

                run_ended = run is None or run["status"] in run_endings.TERMINAL_STATUSES
                if run_ended and len(events) < EVENTS_PER_READ:
                    return
                if last_frame := await guard.reauth_frame():
                    yield last_frame
                    return
                if await request.is_disconnected():
                    return

                try:
                    # The timeout is a fallback: a lost wake-up only delays an event.
                    await asyncio.wait_for(
                        wakeups.get(), timeout=guard.wait_seconds(RUN_POLL_FALLBACK_SECONDS)
                    )
                    while not wakeups.empty():
                        wakeups.get_nowait()
                except TimeoutError:
                    if guard.keepalive_due():
                        yield KEEPALIVE_FRAME
                        guard.mark_sent()
        finally:
            hub.unsubscribe_run(run_id, wakeups)
            hub.release_stream(ctx.user_id, stream_type="run")

    return _sse_response(frames())


@router.get("/stream")
async def stream_user_signals(
    request: Request,
    ctx: BearerCtxDep,
    state: StateDep,
) -> StreamingResponse:
    """Send a ``hello`` with the current state, then signals; missed signals are not repeated."""
    ctx.require_scope("stream")
    hub = state.event_hub
    hub.acquire_stream(ctx.user_id, stream_type="user")
    guard = _StreamGuard(request, ctx, state)
    signals = hub.subscribe_user(ctx.user_id)

    async def frames() -> AsyncIterator[str]:
        try:
            yield RETRY_FRAME
            yield await _hello_frame(ctx, state)
            guard.mark_sent()

            while True:
                if last_frame := await guard.reauth_frame():
                    yield last_frame
                    return
                if await request.is_disconnected():
                    return
                try:
                    name, payload = await asyncio.wait_for(
                        signals.get(), timeout=guard.wait_seconds(KEEPALIVE_INTERVAL_SECONDS)
                    )
                    yield format_sse_frame(event=name, data=payload)
                    guard.mark_sent()
                except TimeoutError:
                    if guard.keepalive_due():
                        yield KEEPALIVE_FRAME
                        guard.mark_sent()
        finally:
            hub.unsubscribe_user(ctx.user_id, signals)
            hub.release_stream(ctx.user_id, stream_type="user")

    return _sse_response(frames())


async def _hello_frame(ctx: UserContext, state: AppState) -> str:
    async with state.pools.app_pool.connection() as conn:
        flags = await get_service_flags(conn)
        active_runs = await runs_repo.list_active_runs_for_user(
            conn,
            ctx.user_id,
            per_user_max_active_runs=state.settings.PER_USER_MAX_ACTIVE_RUNS,
            spend_capped=flags.spend_capped,
        )
        pending_notifications = await notif_repo.list_pending_notifications(conn, ctx.user_id)
    return format_sse_frame(
        event="hello",
        data={
            "server_time": datetime.now(UTC).isoformat(),
            "active_runs": active_runs,
            "pending_notifications": pending_notifications,
            "service": {
                "spend_capped": flags.spend_capped,
                "resumes_at": next_midnight_utc().isoformat() if flags.spend_capped else None,
            },
        },
    )
