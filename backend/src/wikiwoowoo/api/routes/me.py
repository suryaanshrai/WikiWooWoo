"""Account profile, password change, and personal API token routes (D-54, SEC-1)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request, Response, status

from wikiwoowoo.api.deps import AppState, SessionCtxDep, StateDep, VerifiedSessionDep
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
from wikiwoowoo.core.errors import UnauthorizedError
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import users as users_repo

router = APIRouter(prefix="/v1", tags=["account"])


def _apply_read_limit(request: Request, ctx: UserContext, state: AppState) -> None:
    res = state.read_limiter.check(str(ctx.user_id))
    request.state.rate_limit_headers = res.headers()
    res.raise_if_limited()


@router.get("/me", response_model=MeResponse)
async def get_me(
    request: Request,
    ctx: SessionCtxDep,
    state: StateDep,
) -> MeResponse:
    _apply_read_limit(request, ctx, state)
    now = datetime.now(UTC)
    next_midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)

    async with state.pools.app_pool.connection() as conn:
        user = await users_repo.get_me(conn, ctx)
        used = await users_repo.count_daily_runs_used(conn, ctx, now=now)
        flags = await users_repo.get_service_flags(conn)
        await conn.commit()

    base = serialize_user(user)
    daily_limit = (
        int(user["daily_run_quota"])
        if user.get("daily_run_quota") is not None
        else state.settings.USER_DAILY_RUN_QUOTA
    )
    return MeResponse(
        **base.model_dump(),
        quota=QuotaInfo(
            daily_runs_used=used,
            daily_runs_limit=daily_limit,
            resets_at=next_midnight,
        ),
        service=ServiceInfo(
            spend_capped=flags.spend_capped,
            resumes_at=next_midnight if flags.spend_capped else None,
        ),
    )


@router.patch("/me", response_model=MeResponse)
async def patch_me(
    body: MePatchRequest,
    request: Request,
    ctx: SessionCtxDep,
    state: StateDep,
) -> MeResponse:
    display_provided = "display_name" in body.model_fields_set
    cleaned_display: str | None = None
    if display_provided and body.display_name is not None:
        cleaned_display = validate_clean_name(
            body.display_name, field_name="display_name", max_len=60
        )

    settings_patch = (
        body.settings.model_dump(exclude_none=True) if body.settings is not None else None
    )

    now = datetime.now(UTC)
    next_midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)

    async with state.pools.app_pool.connection() as conn:
        user = await users_repo.update_me(
            conn,
            ctx,
            display_name_provided=display_provided,
            display_name=cleaned_display,
            settings_patch=settings_patch,
        )
        used = await users_repo.count_daily_runs_used(conn, ctx, now=now)
        flags = await users_repo.get_service_flags(conn)
        await conn.commit()

    base = serialize_user(user)
    daily_limit = (
        int(user["daily_run_quota"])
        if user.get("daily_run_quota") is not None
        else state.settings.USER_DAILY_RUN_QUOTA
    )
    return MeResponse(
        **base.model_dump(),
        quota=QuotaInfo(
            daily_runs_used=used,
            daily_runs_limit=daily_limit,
            resets_at=next_midnight,
        ),
        service=ServiceInfo(
            spend_capped=flags.spend_capped,
            resumes_at=next_midnight if flags.spend_capped else None,
        ),
    )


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
            await conn.commit()
            raise UnauthorizedError("Current password is incorrect.", code="invalid_credentials")
        new_hash = await asyncio.to_thread(hash_password, body.new_password)
        await users_repo.update_password(conn, ctx.user_id, new_hash)
        revoked = await users_repo.revoke_all_user_sessions(
            conn,
            ctx.user_id,
            exclude_family_id=ctx.session_id,
            reason="password_change",
        )
        await conn.commit()

    for fam in revoked:
        state.revocation_cache.mark_family_revoked(fam)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/tokens", response_model=PersonalTokenListResponse)
async def list_tokens(
    request: Request,
    ctx: VerifiedSessionDep,
    state: StateDep,
) -> PersonalTokenListResponse:
    _apply_read_limit(request, ctx, state)
    async with state.pools.app_pool.connection() as conn:
        rows = await users_repo.list_personal_tokens(conn, ctx)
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
    pepper = (
        state.settings.secrets.token_pepper.get_secret_value()
        if state.settings.secrets.token_pepper is not None
        else ""
    )
    full_token, prefix, secret_hash = generate_personal_token(pepper)

    async with state.pools.app_pool.connection() as conn:
        row = await users_repo.create_personal_token(
            conn,
            ctx,
            name=clean_name,
            prefix=prefix,
            secret_hash=secret_hash,
            scopes=unique_scopes,
            expires_in_days=body.expires_in_days,
        )
        await conn.commit()

    return PersonalTokenCreated(
        id=row["id"],
        name=row["name"],
        prefix=row["prefix"],
        scopes=list(row["scopes"]),
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        token=full_token,
    )


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_token(
    token_id: uuid.UUID,
    ctx: VerifiedSessionDep,
    state: StateDep,
) -> Response:
    async with state.pools.app_pool.connection() as conn:
        prefix = await users_repo.revoke_personal_token(conn, ctx, token_id)
        await conn.commit()
    state.revocation_cache.mark_token_prefix_revoked(prefix)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
