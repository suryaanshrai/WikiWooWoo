"""Routes for the caller's own account: profile, password and personal API tokens."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from fastapi import APIRouter, Request, Response, status
from psycopg import AsyncConnection

from wikiwoowoo.api.deps import (
    AppState,
    SessionCtxDep,
    StateDep,
    VerifiedSessionDep,
    enforce_read_limit,
)
from wikiwoowoo.api.schemas import (
    ChangePasswordRequest,
    CreatePersonalTokenRequest,
    MePatchRequest,
    MeResponse,
    PersonalTokenCreated,
    PersonalTokenItem,
    PersonalTokenListResponse,
    QuotaInfo,
    ServiceInfo,
    serialize_user,
)
from wikiwoowoo.auth.passwords import (
    hash_password,
    validate_clean_name,
    validate_password_policy,
    verify_password,
)
from wikiwoowoo.auth.tokens import generate_personal_token
from wikiwoowoo.core.clock import next_midnight_utc
from wikiwoowoo.core.config import reveal
from wikiwoowoo.core.errors import UnauthorizedError
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import personal_tokens as tokens_repo
from wikiwoowoo.db.repos import sessions as sessions_repo
from wikiwoowoo.db.repos import users as users_repo
from wikiwoowoo.db.repos.service_flags import get_service_flags

router = APIRouter(prefix="/v1", tags=["account"])


async def _me_response(
    conn: AsyncConnection[Any], ctx: UserContext, state: AppState, user: dict[str, Any]
) -> MeResponse:
    flags = await get_service_flags(conn)
    midnight = next_midnight_utc()
    return MeResponse(
        **serialize_user(user).model_dump(),
        quota=QuotaInfo(
            daily_runs_used=await users_repo.count_daily_runs_used(conn, ctx),
            daily_runs_limit=users_repo.daily_run_limit(
                user, state.settings.USER_DAILY_RUN_QUOTA
            ),
            resets_at=midnight,
        ),
        service=ServiceInfo(
            spend_capped=flags.spend_capped,
            resumes_at=midnight if flags.spend_capped else None,
        ),
    )


@router.get("/me", response_model=MeResponse)
async def get_me(
    request: Request,
    ctx: SessionCtxDep,
    state: StateDep,
) -> MeResponse:
    enforce_read_limit(request, ctx, state)
    async with state.pools.app_pool.connection() as conn:
        user = await users_repo.get_me(conn, ctx)
        return await _me_response(conn, ctx, state, user)


@router.patch("/me", response_model=MeResponse)
async def patch_me(
    body: MePatchRequest,
    ctx: SessionCtxDep,
    state: StateDep,
) -> MeResponse:
    display_name = body.display_name
    if display_name is not None:
        display_name = validate_clean_name(display_name, field_name="display_name", max_len=60)

    async with state.pools.app_pool.connection() as conn:
        user = await users_repo.update_me(
            conn,
            ctx,
            display_name_provided="display_name" in body.model_fields_set,
            display_name=display_name,
            settings_patch=body.settings.model_dump(exclude_none=True) if body.settings else {},
        )
        response = await _me_response(conn, ctx, state, user)
        await conn.commit()
    return response


@router.post("/me/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    body: ChangePasswordRequest,
    ctx: SessionCtxDep,
    state: StateDep,
) -> Response:
    validate_password_policy(body.new_password, field_name="new_password")
    async with state.pools.app_pool.connection() as conn:
        user = await users_repo.get_me(conn, ctx)
        if not await asyncio.to_thread(
            verify_password, body.current_password, user["password_hash"]
        ):
            raise UnauthorizedError("Current password is incorrect.", code="invalid_credentials")
        new_hash = await asyncio.to_thread(hash_password, body.new_password)
        await users_repo.update_password(conn, ctx.user_id, new_hash)
        revoked = await sessions_repo.revoke_all_user_sessions(
            conn,
            ctx.user_id,
            exclude_family_id=ctx.session_id,
            reason="password_change",
        )
        await conn.commit()

    for family_id in revoked:
        state.revocation_cache.mark_family_revoked(family_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/tokens", response_model=PersonalTokenListResponse)
async def list_tokens(
    request: Request,
    ctx: VerifiedSessionDep,
    state: StateDep,
) -> PersonalTokenListResponse:
    enforce_read_limit(request, ctx, state)
    async with state.pools.app_pool.connection() as conn:
        rows = await tokens_repo.list_personal_tokens(conn, ctx)
        await conn.commit()
    return PersonalTokenListResponse(items=[PersonalTokenItem(**r) for r in rows])


@router.post(
    "/tokens",
    status_code=status.HTTP_201_CREATED,
    response_model=PersonalTokenCreated,
)
async def create_token(
    body: CreatePersonalTokenRequest,
    ctx: VerifiedSessionDep,
    state: StateDep,
) -> PersonalTokenCreated:
    clean_name = validate_clean_name(body.name, field_name="name", max_len=60)
    unique_scopes = list(dict.fromkeys(body.scopes))
    pepper = reveal(state.settings.secrets.token_pepper)
    full_token, prefix, secret_hash = generate_personal_token(pepper)

    async with state.pools.app_pool.connection() as conn:
        row = await tokens_repo.create_personal_token(
            conn,
            ctx,
            name=clean_name,
            prefix=prefix,
            secret_hash=secret_hash,
            scopes=unique_scopes,
            expires_in_days=body.expires_in_days,
        )
        await conn.commit()

    return PersonalTokenCreated(**row, token=full_token)


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_token(
    token_id: uuid.UUID,
    ctx: VerifiedSessionDep,
    state: StateDep,
) -> Response:
    async with state.pools.app_pool.connection() as conn:
        prefix = await tokens_repo.revoke_personal_token(conn, ctx, token_id)
        await conn.commit()
    state.revocation_cache.mark_token_prefix_revoked(prefix)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
