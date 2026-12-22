"""Dependencies of the routes: shared state, authentication, CSRF and the read limit."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import urlparse

from fastapi import Depends, Request
from psycopg import AsyncConnection

from wikiwoowoo.api.sse import EventHub
from wikiwoowoo.auth.ip import extract_client_ip
from wikiwoowoo.auth.tokens import (
    AccessTokenClaims,
    JWTManager,
    RevocationCache,
    parse_personal_token,
    verify_personal_secret,
)
from wikiwoowoo.core.config import Settings, reveal
from wikiwoowoo.core.errors import ForbiddenError, UnauthorizedError
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.pools import DatabasePools
from wikiwoowoo.db.repos import personal_tokens as tokens_repo
from wikiwoowoo.db.repos import sessions as sessions_repo
from wikiwoowoo.db.repos import users as users_repo
from wikiwoowoo.db.repos.limits import TokenBucketLimiter


@dataclass(slots=True)
class AppState:
    settings: Settings
    pools: DatabasePools
    jwt_manager: JWTManager
    revocation_cache: RevocationCache
    read_limiter: TokenBucketLimiter
    event_hub: EventHub
    expected_alembic_head: str | None


def get_app_state(request: Request) -> AppState:
    state: AppState = request.app.state.wk
    return state


def get_client_ip(request: Request, state: Annotated[AppState, Depends(get_app_state)]) -> str:
    return extract_client_ip(request, state.settings.FORWARDED_ALLOW_IPS)


def _origin_from_url(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def require_csrf(request: Request, state: Annotated[AppState, Depends(get_app_state)]) -> None:
    """Guard the routes that trust the cookie: other sites cannot send this header and origin."""
    if request.headers.get("x-wk-csrf") != "1":
        raise ForbiddenError("Missing or invalid CSRF header.", code="csrf_check_failed")

    origin = request.headers.get("origin", "")
    # A page may be open under another name of this server, such as localhost for 127.0.0.1.
    same_host = urlparse(origin).netloc.lower() == request.headers.get("host", "").lower()
    expected_origin = _origin_from_url(state.settings.PUBLIC_BASE_URL)
    if not origin or not (same_host or _origin_from_url(origin) == expected_origin):
        raise ForbiddenError("Cross-origin request rejected.", code="csrf_check_failed")


async def refresh_revocation_cache_if_stale(
    conn: AsyncConnection[Any],
    cache: RevocationCache,
) -> None:
    if not cache.is_stale():
        return
    families, disabled, prefixes = await sessions_repo.load_revocation_state(conn)
    cache.replace(
        revoked_families=families,
        disabled_users=disabled,
        revoked_token_prefixes=prefixes,
    )


def extract_bearer_token(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise UnauthorizedError("Authentication required.", code="unauthenticated")
    return token.strip()


async def get_bearer_context(
    request: Request,
    state: Annotated[AppState, Depends(get_app_state)],
) -> UserContext:
    """Authenticate a session JWT or a personal API token."""
    token = extract_bearer_token(request)
    if token.startswith("wwt_"):
        ctx = await _personal_token_context(token, state)
    else:
        ctx = await _access_token_context(token, state)
    request.state.user_id = ctx.user_id
    return ctx


async def _personal_token_context(token: str, state: AppState) -> UserContext:
    parsed = parse_personal_token(token)
    if parsed is None:
        raise UnauthorizedError("Invalid personal API token.", code="unauthenticated")
    prefix, secret = parsed
    cache = state.revocation_cache
    revoked = UnauthorizedError("Personal API token has been revoked.", code="token_revoked")
    if cache.is_token_prefix_revoked(prefix):
        raise revoked

    async with state.pools.app_pool.connection() as conn:
        await refresh_revocation_cache_if_stale(conn, cache)
        row = await tokens_repo.get_personal_token_by_prefix(conn, prefix)
        pepper = reveal(state.settings.secrets.token_pepper)
        if cache.is_token_prefix_revoked(prefix):
            raise revoked
        if row is None or not verify_personal_secret(pepper, secret, row["secret_hash"]):
            raise UnauthorizedError("Invalid personal API token.", code="unauthenticated")
        if row["revoked_at"] is not None:
            cache.mark_token_prefix_revoked(prefix)
            raise revoked
        if row["expires_at"] is not None and row["expires_at"] <= datetime.now(UTC):
            raise UnauthorizedError("Personal API token has expired.", code="token_expired")
        if row["user_status"] == "disabled":
            cache.mark_user_disabled(row["user_id"])
            raise ForbiddenError("This account has been disabled.", code="account_disabled")
        await tokens_repo.touch_personal_token_last_used(conn, row["id"])

    return UserContext(
        user_id=row["user_id"],
        auth_via="personal_token",
        scopes=frozenset(row["scopes"]),
        token_id=row["id"],
    )


async def _access_token_context(token: str, state: AppState) -> UserContext:
    claims = state.jwt_manager.decode(token)
    cache = state.revocation_cache
    _raise_if_revoked(claims, cache)
    if cache.is_stale():
        async with state.pools.app_pool.connection() as conn:
            await refresh_revocation_cache_if_stale(conn, cache)
        _raise_if_revoked(claims, cache)
    return UserContext(
        user_id=claims.user_id,
        auth_via="session",
        scopes=claims.scopes,
        session_id=claims.session_family_id,
    )


def _raise_if_revoked(claims: AccessTokenClaims, cache: RevocationCache) -> None:
    if cache.is_family_revoked(claims.session_family_id):
        raise UnauthorizedError("Session has been revoked.", code="token_revoked")
    if cache.is_user_disabled(claims.user_id):
        raise ForbiddenError("This account has been disabled.", code="account_disabled")


async def get_session_context(
    ctx: Annotated[UserContext, Depends(get_bearer_context)],
) -> UserContext:
    """Require a browser session; personal API tokens cannot manage the account."""
    if ctx.auth_via != "session":
        raise ForbiddenError(
            "Personal API tokens cannot access account endpoints.",
            code="insufficient_scope",
        )
    return ctx


async def require_verified_user(
    ctx: Annotated[UserContext, Depends(get_bearer_context)],
    state: Annotated[AppState, Depends(get_app_state)],
) -> UserContext:
    """Require a verified email address, if this server checks addresses."""
    async with state.pools.app_pool.connection() as conn:
        user = await users_repo.get_user_by_id(conn, ctx.user_id)
    if user is None:
        raise UnauthorizedError("Account not found.", code="unauthenticated")
    if user["status"] == "disabled":
        state.revocation_cache.mark_user_disabled(ctx.user_id)
        raise ForbiddenError("This account has been disabled.", code="account_disabled")
    if state.settings.EMAIL_VERIFICATION_ENABLED and user["email_verified_at"] is None:
        raise ForbiddenError(
            "Please verify your email address before performing this action.",
            code="email_unverified",
        )
    return ctx


async def require_verified_session(
    ctx: Annotated[UserContext, Depends(get_session_context)],
    state: Annotated[AppState, Depends(get_app_state)],
) -> UserContext:
    return await require_verified_user(ctx=ctx, state=state)


def enforce_read_limit(
    request: Request,
    ctx: Annotated[UserContext, Depends(get_bearer_context)],
    state: Annotated[AppState, Depends(get_app_state)],
) -> UserContext:
    res = state.read_limiter.check(str(ctx.user_id))
    request.state.rate_limit_headers = res.headers()
    res.raise_if_limited()
    return ctx


StateDep = Annotated[AppState, Depends(get_app_state)]
ClientIpDep = Annotated[str, Depends(get_client_ip)]
BearerCtxDep = Annotated[UserContext, Depends(get_bearer_context)]
SessionCtxDep = Annotated[UserContext, Depends(get_session_context)]
VerifiedSessionDep = Annotated[UserContext, Depends(require_verified_session)]
ReadCtxDep = Annotated[UserContext, Depends(enforce_read_limit)]
VerifiedUserDep = Annotated[UserContext, Depends(require_verified_user)]
