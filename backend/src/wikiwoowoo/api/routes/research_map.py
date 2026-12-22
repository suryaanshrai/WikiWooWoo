"""Routes for the research map of one chat or of all chats, and its written overviews."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, status

from wikiwoowoo.api.deps import ReadCtxDep, StateDep, VerifiedUserDep
from wikiwoowoo.api.schemas import (
    MapOverviewResponse,
    OverviewRequest,
    ResearchMapResponse,
)
from wikiwoowoo.db.repos import limits, llm_costs, map_overviews, research_map

router = APIRouter(prefix="/v1/map", tags=["map"])

OVERVIEWS_PER_HOUR = 10


@router.get("", response_model=ResearchMapResponse)
async def get_research_map(
    ctx: ReadCtxDep,
    state: StateDep,
    chat_id: uuid.UUID | None = None,
) -> ResearchMapResponse:
    ctx.require_scope("runs:read")
    async with state.pools.app_pool.connection() as conn:
        result = await research_map.get_research_map(conn, ctx, chat_id)
    return ResearchMapResponse(**result)


@router.get("/overviews", response_model=list[MapOverviewResponse])
async def list_overviews(ctx: ReadCtxDep, state: StateDep) -> list[MapOverviewResponse]:
    async with state.pools.app_pool.connection() as conn:
        overviews = await map_overviews.list_overviews(conn, ctx)
    return [MapOverviewResponse(**overview) for overview in overviews]


@router.post("/overviews", response_model=MapOverviewResponse, status_code=status.HTTP_202_ACCEPTED)
async def request_overview(
    body: OverviewRequest, ctx: VerifiedUserDep, state: StateDep
) -> MapOverviewResponse:
    """Ask for an overview of these questions. The worker writes it; read it with GET."""
    async with state.pools.app_pool.connection() as conn:
        overview = await map_overviews.get_overview(conn, ctx, body.run_ids, body.kind)
        if overview is None or overview["status"] not in ("queued", "writing"):
            result = await limits.check_fixed_window(
                conn,
                subject=f"user:{ctx.user_id}",
                bucket="map_overview",
                limit=OVERVIEWS_PER_HOUR,
                window_seconds=3600,
            )
            await conn.commit()  # A refused request counts too.
            result.raise_if_limited("Too many overviews in one hour.")
            await llm_costs.raise_if_daily_spend_capped(
                conn, global_daily_cap_usd=state.settings.GLOBAL_DAILY_SPEND_CAP_USD
            )
            await map_overviews.request_overview(conn, ctx, body.run_ids, body.kind)
            overview = await map_overviews.get_overview(conn, ctx, body.run_ids, body.kind)
            assert overview is not None
    return MapOverviewResponse(**overview)
