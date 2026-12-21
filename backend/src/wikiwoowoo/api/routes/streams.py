"""SSE streaming routes: GET /v1/runs/{run_id}/events and GET /v1/stream (M4)."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import suppress
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from wikiwoowoo.api.deps import AppState, BearerCtxDep, StateDep
from wikiwoowoo.api.sse import SSE_HEADERS, EventHub, format_sse_frame
from wikiwoowoo.core.errors import BadRequestError, ServiceCapacityError
from wikiwoowoo.core.metrics import wk_sse_event_lag_seconds
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import events as events_repo
from wikiwoowoo.db.repos import notifications as notif_repo
from wikiwoowoo.db.repos import run_endings
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.db.repos import users as users_repo

router = APIRouter(prefix="/v1", tags=["streaming"])

KEEPALIVE_INTERVAL_SECONDS = 15.0
RUN_POLL_FALLBACK_SECONDS = 5.0
REVOCATION_RECHECK_SECONDS = 60.0
TOKEN_EXPIRY_GRACE_SECONDS = 15.0
PERSONAL_TOKEN_STREAM_MAX_SECONDS = 3600.0


def _require_hub(state: AppState) -> EventHub:
    hub: EventHub | None = state.event_hub
    if hub is None:
        raise ServiceCapacityError("Event stream hub unavailable.", code="service_unavailable")
    return hub


def _parse_last_event_id(request: Request) -> int:
    raw = request.headers.get("last-event-id")
    if raw is None or raw.strip() == "":
        return 0
    try:
        seq = int(raw.strip())
    except ValueError as exc:
        raise BadRequestError(
            "Last-Event-ID header must be a non-negative integer.",
            code="invalid_last_event_id",
        ) from exc
    if seq < 0:
        raise BadRequestError(
            "Last-Event-ID header must be a non-negative integer.",
            code="invalid_last_event_id",
        )
    return seq


def _stream_deadline_monotonic(request: Request, ctx: UserContext, state: AppState) -> float:
    """Compute monotonic timestamp at which to send ``event: reauth`` and close."""
    now_mono = time.monotonic()
    if ctx.auth_via == "personal_token":
        return now_mono + PERSONAL_TOKEN_STREAM_MAX_SECONDS

    auth_header = request.headers.get("authorization", "")
    parts = auth_header.split(" ", 1)
    if len(parts) == 2:
        try:
            claims = state.jwt_manager.decode(parts[1].strip())
            remaining = float(claims.exp) - time.time() - TOKEN_EXPIRY_GRACE_SECONDS
            return now_mono + max(0.0, remaining)
        except Exception:
            return now_mono
    return now_mono + 585.0


async def _is_context_revoked(ctx: UserContext, state: AppState) -> bool:
    """Whether the session, personal token or account behind this stream has ended since."""
    if ctx.token_id is not None or state.revocation_cache.is_stale():
        async with state.pools.app_pool.connection() as conn:
            token_ok = ctx.token_id is None or await users_repo.is_personal_token_active(
                conn, ctx.token_id
            )
            if state.revocation_cache.is_stale():
                families, disabled, prefixes = await users_repo.load_revocation_state(conn)
                state.revocation_cache.replace(
                    revoked_families=families,
                    disabled_users=disabled,
                    revoked_token_prefixes=prefixes,
                )
            await conn.commit()
        if not token_ok:
            return True
    if state.revocation_cache.is_user_disabled(ctx.user_id):
        return True
    return ctx.session_id is not None and state.revocation_cache.is_family_revoked(ctx.session_id)


@router.get("/runs/{run_id}/events")
async def stream_run_events(
    run_id: uuid.UUID,
    request: Request,
    ctx: BearerCtxDep,
    state: StateDep,
) -> StreamingResponse:
    """SSE replay + live stream for one run (Last-Event-ID, EventHub, 5s poll fallback)."""
    ctx.require_scope("stream")
    ctx.require_scope("runs:read")
    last_seq = _parse_last_event_id(request)
    hub = _require_hub(state)

    async with state.pools.app_pool.connection() as conn:
        await runs_repo.ensure_run_owned(conn, ctx, run_id)
        await conn.commit()

    hub.acquire_stream(ctx.user_id, stream_type="run")
    deadline_mono = _stream_deadline_monotonic(request, ctx, state)
    sub_queue = hub.subscribe_run(run_id)

    async def event_gen() -> AsyncIterator[str]:
        current_seq = last_seq
        last_keepalive = time.monotonic()
        last_revoc_check = time.monotonic()
        try:
            yield "retry: 3000\n\n"

            while True:
                # 1. Drain any persisted events after current_seq.
                async with state.pools.app_pool.connection() as conn:
                    # Status first: a run finishing between the reads then gets one more pass.
                    st_cur = await conn.execute(
                        "SELECT status FROM runs WHERE id = %s",
                        (run_id,),
                    )
                    st_row = await st_cur.fetchone()
                    rows = await events_repo.list_events_for_run(
                        conn, run_id, after_seq=current_seq, limit=500
                    )
                    await conn.commit()

                run_status = str(st_row["status"]) if st_row is not None else "cancelled"

                for ev in rows:
                    current_seq = max(current_seq, int(ev["seq"]))
                    with suppress(Exception):
                        created = datetime.fromisoformat(str(ev["created_at"]))
                        lag = max(0.0, (datetime.now(UTC) - created).total_seconds())
                        wk_sse_event_lag_seconds.labels(stream_type="run").observe(lag)
                    yield format_sse_frame(
                        event=str(ev["type"]),
                        event_id=ev["seq"],
                        data=ev,
                    )
                    last_keepalive = time.monotonic()

                # Close cleanly once terminal event has been emitted.
                if run_status in run_endings.TERMINAL_STATUSES and len(rows) < 500:
                    return

                # 2. Check reauth / revocation.
                now_mono = time.monotonic()
                if now_mono >= deadline_mono:
                    reason = (
                        "stream_recycle"
                        if ctx.auth_via == "personal_token"
                        else "token_expiring"
                    )
                    yield format_sse_frame(event="reauth", data={"reason": reason})
                    return

                if now_mono - last_revoc_check >= REVOCATION_RECHECK_SECONDS:
                    last_revoc_check = now_mono
                    if await _is_context_revoked(ctx, state):
                        yield format_sse_frame(
                            event="reauth",
                            data={"reason": "session_revoked"},
                        )
                        return

                if await request.is_disconnected():
                    return

                # 3. Wait for EventHub notification or 5s poll fallback / keepalive.
                wait_timeout = min(
                    RUN_POLL_FALLBACK_SECONDS,
                    max(0.1, deadline_mono - now_mono),
                )
                try:
                    await asyncio.wait_for(sub_queue.get(), timeout=wait_timeout)
                    # Drain any burst of wakeups for the same run.
                    while not sub_queue.empty():
                        with suppress(asyncio.QueueEmpty):
                            sub_queue.get_nowait()
                except TimeoutError:
                    now_after = time.monotonic()
                    if now_after - last_keepalive >= KEEPALIVE_INTERVAL_SECONDS:
                        yield ": keepalive\n\n"
                        last_keepalive = now_after
        finally:
            hub.unsubscribe_run(run_id, sub_queue)
            hub.release_stream(ctx.user_id, stream_type="run")

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers=dict(SSE_HEADERS),
    )


@router.get("/stream")
async def stream_user_signals(
    request: Request,
    ctx: BearerCtxDep,
    state: StateDep,
) -> StreamingResponse:
    """Non-replayed user signal stream starting with a ``hello`` reconciliation frame."""
    ctx.require_scope("stream")
    hub = _require_hub(state)
    hub.acquire_stream(ctx.user_id, stream_type="user")
    deadline_mono = _stream_deadline_monotonic(request, ctx, state)
    sub_queue = hub.subscribe_user(ctx.user_id)

    async def event_gen() -> AsyncIterator[str]:
        last_keepalive = time.monotonic()
        last_revoc_check = time.monotonic()
        try:
            yield "retry: 3000\n\n"

            now_utc = datetime.now(UTC)
            next_midnight = (now_utc + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            async with state.pools.app_pool.connection() as conn:
                flags = await users_repo.get_service_flags(conn)
                active_runs = await runs_repo.list_active_runs_for_user(
                    conn,
                    ctx.user_id,
                    per_user_max_active_runs=state.settings.PER_USER_MAX_ACTIVE_RUNS,
                    spend_capped=flags.spend_capped,
                )
                pending_notifs = await notif_repo.list_pending_notifications(conn, ctx.user_id)
                await conn.commit()

            yield format_sse_frame(
                event="hello",
                data={
                    "server_time": now_utc.isoformat(),
                    "active_runs": active_runs,
                    "pending_notifications": pending_notifs,
                    "service": {
                        "spend_capped": flags.spend_capped,
                        "resumes_at": next_midnight.isoformat() if flags.spend_capped else None,
                    },
                },
            )
            last_keepalive = time.monotonic()

            while True:
                now_mono = time.monotonic()
                if now_mono >= deadline_mono:
                    reason = (
                        "stream_recycle"
                        if ctx.auth_via == "personal_token"
                        else "token_expiring"
                    )
                    yield format_sse_frame(event="reauth", data={"reason": reason})
                    return

                if now_mono - last_revoc_check >= REVOCATION_RECHECK_SECONDS:
                    last_revoc_check = now_mono
                    if await _is_context_revoked(ctx, state):
                        yield format_sse_frame(
                            event="reauth",
                            data={"reason": "session_revoked"},
                        )
                        return

                if await request.is_disconnected():
                    return

                wait_timeout = min(
                    KEEPALIVE_INTERVAL_SECONDS,
                    max(0.1, deadline_mono - now_mono),
                )
                try:
                    event_name, payload = await asyncio.wait_for(
                        sub_queue.get(), timeout=wait_timeout
                    )
                    yield format_sse_frame(event=event_name, data=payload)
                    last_keepalive = time.monotonic()
                except TimeoutError:
                    now_after = time.monotonic()
                    if now_after - last_keepalive >= KEEPALIVE_INTERVAL_SECONDS:
                        yield ": keepalive\n\n"
                        last_keepalive = now_after
        finally:
            hub.unsubscribe_user(ctx.user_id, sub_queue)
            hub.release_stream(ctx.user_id, stream_type="user")

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers=dict(SSE_HEADERS),
    )
