"""Route for the research map of one chat or of all chats."""

from __future__ import annotations

import uuid

from fastapi import APIRouter

from wikiwoowoo.api.deps import ReadCtxDep, StateDep
from wikiwoowoo.api.schemas import ResearchMapResponse
from wikiwoowoo.db.repos import research_map

router = APIRouter(prefix="/v1/map", tags=["map"])


@router.get("", response_model=ResearchMapResponse)
async def get_research_map(
    ctx: ReadCtxDep,
    state: StateDep,
    chat_id: uuid.UUID | None = None,
) -> ResearchMapResponse:
    ctx.require_scope("runs:read")
    async with state.pools.app_pool.connection() as conn:
        result = await research_map.get_research_map(conn, ctx, chat_id)
        await conn.commit()
    return ResearchMapResponse(**result)
