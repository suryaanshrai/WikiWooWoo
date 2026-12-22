"""Routes to submit, list, read, answer and cancel runs."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection

from wikiwoowoo.api.deps import (
    AppState,
    BearerCtxDep,
    ReadCtxDep,
    StateDep,
    VerifiedUserDep,
)
from wikiwoowoo.api.run_schemas import (
    CancelRunResponse,
    ClarificationReplyRequest,
    ClarificationReplyResponse,
    PaginatedRunsResponse,
    RunDetailResponse,
    RunSummaryItem,
    SubmitRunRequest,
    SubmitRunResponse,
)
from wikiwoowoo.core.metrics import wk_runs_submitted_total
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import limits as limits_repo
from wikiwoowoo.db.repos import run_clarifications, run_endings, run_submission
from wikiwoowoo.db.repos import runs as runs_repo
from wikiwoowoo.db.repos import users as users_repo
from wikiwoowoo.db.repos.service_flags import get_service_flags
from wikiwoowoo.llm.presets import drop_models_without_key, load_presets_config

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/v1/runs", tags=["runs"])

RUN_CONTROL_PER_MIN = 30


async def _count_against_limit(
    conn: AsyncConnection[Any],
    request: Request,
    ctx: UserContext,
    *,
    bucket: str,
    per_minute: int,
    message: str,
) -> None:
    result = await limits_repo.check_fixed_window(
        conn,
        subject=f"user:{ctx.user_id}",
        bucket=bucket,
        limit=per_minute,
        window_seconds=60,
    )
    request.state.rate_limit_headers = result.headers()
    # Commit first: a refused request counts too.
    await conn.commit()
    result.raise_if_limited(message)


def _resolve_preset_snapshot(state: AppState, mode: str) -> tuple[str, dict[str, Any]]:
    """Return the preset and its models, saved with the run so later edits do not change it."""
    path = state.settings.MODEL_PRESETS_PATH
    if path.exists():
        cfg = drop_models_without_key(load_presets_config(path), state.settings.secrets)
        preset_id, preset = cfg.get_active_preset(mode)
        return preset_id, preset.freeze_models()
    return f"{mode}-p6-v1", {}


@router.post(
    "",
    response_model=SubmitRunResponse,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"model": SubmitRunResponse}},
)
async def submit_run(
    body: SubmitRunRequest,
    request: Request,
    response: Response,
    ctx: VerifiedUserDep,
    state: StateDep,
) -> SubmitRunResponse | JSONResponse:
    ctx.require_scope("runs:write")
    async with state.pools.app_pool.connection() as conn:
        await _count_against_limit(
            conn,
            request,
            ctx,
            bucket="run_submit_min",
            per_minute=state.settings.SUBMIT_PER_MIN,
            message="Run submission rate limit exceeded.",
        )

        user = await users_repo.get_user_by_id(conn, ctx.user_id)
        user_settings = users_repo.merge_user_settings(user["settings"] if user else None)
        mode = body.mode or user_settings["default_mode"]
        # A script with a personal token has nobody at the keyboard to ask.
        interactive = ctx.auth_via == "session" if body.interactive is None else body.interactive
        preset_id, models_snapshot = _resolve_preset_snapshot(state, mode)

        result, is_created = await run_submission.submit_run(
            conn,
            ctx,
            request_id=body.request_id,
            question=body.question,
            mode=mode,
            interactive=interactive,
            chat_id=body.chat_id,
            preset_id=preset_id,
            models=models_snapshot,
            embedding_model=state.settings.EMBEDDING_MODEL,
            cost_cap_usd=state.settings.RUN_COST_CAP_USD,
            default_daily_quota=state.settings.USER_DAILY_RUN_QUOTA,
            global_daily_cap_usd=state.settings.GLOBAL_DAILY_SPEND_CAP_USD,
            per_user_max_active_runs=state.settings.PER_USER_MAX_ACTIVE_RUNS,
        )
        await conn.commit()

    wk_runs_submitted_total.labels(
        mode=mode,
        interactive=str(interactive).lower(),
        outcome="created" if is_created else "duplicate",
    ).inc()

    logger.info("run_submitted", run_id=str(result["run_id"]), mode=mode, created=is_created)

    payload = SubmitRunResponse(**result)
    if is_created:
        response.status_code = status.HTTP_201_CREATED
        return payload
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=payload.model_dump(mode="json"),
        headers=request.state.rate_limit_headers,
    )


@router.get("", response_model=PaginatedRunsResponse)
async def list_runs(
    ctx: ReadCtxDep,
    state: StateDep,
    chat_id: Annotated[uuid.UUID | None, Query()] = None,
    run_status: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query()] = None,
) -> PaginatedRunsResponse:
    async with state.pools.app_pool.connection() as conn:
        rows, next_cursor, has_more = await runs_repo.list_runs(
            conn,
            ctx,
            chat_id=chat_id,
            status=run_status,
            limit=limit,
            cursor=cursor,
        )
        await conn.commit()
    return PaginatedRunsResponse(
        items=[RunSummaryItem(**r) for r in rows],
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.get("/{run_id}", response_model=RunDetailResponse)
async def get_run_detail(
    run_id: uuid.UUID,
    ctx: ReadCtxDep,
    state: StateDep,
    include_events: Annotated[bool, Query()] = True,
) -> RunDetailResponse:
    async with state.pools.app_pool.connection() as conn:
        flags = await get_service_flags(conn)
        detail = await runs_repo.get_run_detail(
            conn,
            ctx,
            run_id,
            include_events=include_events,
            per_user_max_active_runs=state.settings.PER_USER_MAX_ACTIVE_RUNS,
            spend_capped=flags.spend_capped,
        )
        await conn.commit()
    return RunDetailResponse(**detail)


@router.post(
    "/{run_id}/clarification",
    response_model=ClarificationReplyResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={200: {"model": ClarificationReplyResponse}},
)
async def reply_clarification(
    run_id: uuid.UUID,
    body: ClarificationReplyRequest,
    request: Request,
    response: Response,
    ctx: BearerCtxDep,
    state: StateDep,
) -> ClarificationReplyResponse | JSONResponse:
    ctx.require_scope("runs:write")
    async with state.pools.app_pool.connection() as conn:
        await _count_against_limit(
            conn,
            request,
            ctx,
            bucket="run_control_min",
            per_minute=RUN_CONTROL_PER_MIN,
            message="Too many run control requests.",
        )

        flags = await get_service_flags(conn)
        result, first_accept = await run_clarifications.reply_clarification(
            conn,
            ctx,
            run_id,
            option_id=body.option_id,
            free_text=body.free_text,
            per_user_max_active_runs=state.settings.PER_USER_MAX_ACTIVE_RUNS,
            spend_capped=flags.spend_capped,
        )
        await conn.commit()

    payload = ClarificationReplyResponse(**result)
    if first_accept:
        response.status_code = status.HTTP_202_ACCEPTED
        return payload
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=payload.model_dump(mode="json"),
        headers=request.state.rate_limit_headers,
    )


@router.post(
    "/{run_id}/cancel",
    response_model=CancelRunResponse,
    responses={202: {"model": CancelRunResponse}},
)
async def cancel_run(
    run_id: uuid.UUID,
    request: Request,
    ctx: BearerCtxDep,
    state: StateDep,
) -> JSONResponse:
    ctx.require_scope("runs:write")
    async with state.pools.app_pool.connection() as conn:
        await _count_against_limit(
            conn,
            request,
            ctx,
            bucket="run_control_min",
            per_minute=RUN_CONTROL_PER_MIN,
            message="Too many run control requests.",
        )

        result, http_status = await run_endings.cancel_run(conn, ctx, run_id)
        await conn.commit()

    payload = CancelRunResponse(**result)
    return JSONResponse(
        status_code=http_status,
        content=payload.model_dump(mode="json"),
        headers=request.state.rate_limit_headers,
    )
