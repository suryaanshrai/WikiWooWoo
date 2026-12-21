"""Chat routes with MU-1 isolation and cursor pagination (FR-17, D-70)."""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Query, Request, status

from wikiwoowoo.api.deps import BearerCtxDep, ReadCtxDep, StateDep
from wikiwoowoo.api.schemas import (
    ChatDetail,
    ChatRunSummary,
    ChatSummary,
    CreateChatRequest,
    PaginatedChatsResponse,
    UpdateChatRequest,
)
from wikiwoowoo.auth.passwords import validate_clean_name
from wikiwoowoo.db.repos import chats as chats_repo

router = APIRouter(prefix="/v1/chats", tags=["chats"])


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ChatSummary)
async def create_chat(
    body: CreateChatRequest,
    ctx: BearerCtxDep,
    state: StateDep,
) -> ChatSummary:
    ctx.require_scope("runs:write")
    title = (
        validate_clean_name(body.title, field_name="title", max_len=120)
        if body.title is not None
        else "New research"
    )
    async with state.pools.app_pool.connection() as conn:
        row = await chats_repo.create_chat(conn, ctx, title=title)
        await conn.commit()
    return ChatSummary(**row)


@router.get("", response_model=PaginatedChatsResponse)
async def list_chats(
    request: Request,
    ctx: ReadCtxDep,
    state: StateDep,
    status_filter: Literal["active", "archived", "all"] = Query("active", alias="status"),
    limit: int = Query(20, ge=1, le=100),
    cursor: str | None = Query(None),
) -> PaginatedChatsResponse:
    ctx.require_scope("runs:read")
    async with state.pools.app_pool.connection() as conn:
        items, next_cursor, has_more = await chats_repo.list_chats(
            conn,
            ctx,
            status=status_filter,
            limit=limit,
            cursor=cursor,
        )
        await conn.commit()
    return PaginatedChatsResponse(
        items=[ChatSummary(**r) for r in items],
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.get("/{chat_id}", response_model=ChatDetail)
async def get_chat(
    chat_id: uuid.UUID,
    request: Request,
    ctx: ReadCtxDep,
    state: StateDep,
) -> ChatDetail:
    ctx.require_scope("runs:read")
    async with state.pools.app_pool.connection() as conn:
        detail = await chats_repo.get_chat_detail(conn, ctx, chat_id)
        await conn.commit()
    runs = [ChatRunSummary(**r) for r in detail.pop("runs", [])]
    return ChatDetail(**detail, runs=runs)


@router.patch("/{chat_id}", response_model=ChatSummary)
async def patch_chat(
    chat_id: uuid.UUID,
    body: UpdateChatRequest,
    ctx: BearerCtxDep,
    state: StateDep,
) -> ChatSummary:
    ctx.require_scope("runs:write")
    title = (
        validate_clean_name(body.title, field_name="title", max_len=120)
        if body.title is not None
        else None
    )
    async with state.pools.app_pool.connection() as conn:
        row = await chats_repo.update_chat(conn, ctx, chat_id, title=title, status=body.status)
        await conn.commit()
    return ChatSummary(**row)
