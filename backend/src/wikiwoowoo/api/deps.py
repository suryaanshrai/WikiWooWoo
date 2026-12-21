"""FastAPI dependencies for auth, CSRF, rate limits, and shared app state."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import urlparse

from fastapi import Depends, Request
from psycopg import AsyncConnection

from wikiwoowoo.auth.ip import extract_client_ip
from wikiwoowoo.auth.tokens import (
    JWTManager,
    RevocationCache,
    parse_personal_token,
    verify_personal_secret,
)
from wikiwoowoo.auth.turnstile import TurnstileVerifier
from wikiwoowoo.core.config import Settings
from wikiwoowoo.core.errors import ForbiddenError, UnauthorizedError
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.pools import DatabasePools
from wikiwoowoo.db.repos import users as users_repo
from wikiwoowoo.db.repos.limits import TokenBucketLimiter


@dataclass(slots=True)
class AppState:
    settings: Settings
    pools: DatabasePools
    jwt_manager: JWTManager
    revocation_cache: RevocationCache
    turnstile: TurnstileVerifier
    read_limiter: TokenBucketLimiter
    expected_alembic_head: str | None = None
    listen_health_check: Any = None
    event_hub: Any = None


def get_app_state(request: Request) -> AppState:
    state: AppState = request.app.state.wk
    return state


def get_settings(state: Annotated[AppState, Depends(get_app_state)]) -> Settings:
    return state.settings


def get_pools(state: Annotated[AppState, Depends(get_app_state)]) -> DatabasePools:
    return state.pools


def get_client_ip(request: Request, state: Annotated[AppState, Depends(get_app_state)]) -> str:
    return extract_client_ip(request, state.settings.FORWARDED_ALLOW_IPS)


def _origin_from_url(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def require_csrf(request: Request, state: Annotated[AppState, Depends(get_app_state)]) -> None:
    """Enforce ``X-WK-CSRF: 1`` and same-origin ``Origin`` on cookie-auth routes (SEC-1 §3.3)."""
    csrf_header = request.headers.get("x-wk-csrf")
    if csrf_header != "1":
        raise ForbiddenError("Missing or invalid CSRF header.", code="csrf_check_failed")

    origin = request.headers.get("origin")
    expected_origin = _origin_from_url(state.settings.PUBLIC_BASE_URL)
    if not origin or _origin_from_url(origin) != expected_origin:
        raise ForbiddenError("Cross-origin request rejected.", code="csrf_check_failed")


async def _refresh_revocation_cache_if_stale(
    conn: AsyncConnection[Any],
    cache: RevocationCache,
) -> None:
    if not cache.is_stale():
        return
    families, disabled, prefixes = await users_repo.load_revocation_state(conn)
    cache.replace(
        revoked_families=families,
        disabled_users=disabled,
        revoked_token_prefixes=prefixes,
    )


def _extract_bearer_token(request: Request) -> str:
    auth_header = request.headers.get("authorization", "")
    parts = auth_header.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise UnauthorizedError("Authentication required.", code="unauthenticated")
    return parts[1].strip()


async def get_bearer_context(
    request: Request,
    state: Annotated[AppState, Depends(get_app_state)],
) -> UserContext:
    """Authenticate a session JWT or personal API token and return ``UserContext``."""
    raw_token = _extract_bearer_token(request)

    if raw_token.startswith("wwt_"):
        parsed = parse_personal_token(raw_token)
        if parsed is None:
            raise UnauthorizedError("Invalid personal API token.", code="unauthenticated")
        prefix, secret = parsed
        if state.revocation_cache.is_token_prefix_revoked(prefix):
            raise UnauthorizedError("Personal API token has been revoked.", code="token_revoked")

        pepper = (
            state.settings.secrets.token_pepper.get_secret_value()
            if state.settings.secrets.token_pepper is not None
            else ""
        )
        async with state.pools.app_pool.connection() as conn:
            await _refresh_revocation_cache_if_stale(conn, state.revocation_cache)
            if state.revocation_cache.is_token_prefix_revoked(prefix):
                raise UnauthorizedError(
                    "Personal API token has been revoked.", code="token_revoked"
                )
            row = await users_repo.get_personal_token_by_prefix(conn, prefix)
            if row is None or not verify_personal_secret(pepper, secret, row["secret_hash"]):
                raise UnauthorizedError("Invalid personal API token.", code="unauthenticated")
            if row["revoked_at"] is not None:
                state.revocation_cache.mark_token_prefix_revoked(prefix)
                raise UnauthorizedError(
                    "Personal API token has been revoked.", code="token_revoked"
                )
            if row["expires_at"] is not None and row["expires_at"] <= datetime.now(UTC):
                raise UnauthorizedError("Personal API token has expired.", code="token_expired")
            if row["user_status"] == "disabled":
                state.revocation_cache.mark_user_disabled(row["user_id"])
                raise ForbiddenError("This account has been disabled.", code="account_disabled")

            await users_repo.touch_personal_token_last_used(conn, row["id"])
            await conn.commit()

            ctx = UserContext(
                user_id=row["user_id"],
                auth_via="personal_token",
                scopes=frozenset(str(s) for s in row["scopes"]),
                token_id=row["id"],
            )
            request.state.user_id = ctx.user_id
            return ctx

    # Otherwise validate as session access JWT
    claims = state.jwt_manager.decode(raw_token)
    if state.revocation_cache.is_family_revoked(claims.session_family_id):
        raise UnauthorizedError("Session has been revoked.", code="token_revoked")
    if state.revocation_cache.is_user_disabled(claims.user_id):
        raise ForbiddenError("This account has been disabled.", code="account_disabled")

    if state.revocation_cache.is_stale():
        async with state.pools.app_pool.connection() as conn:
            await _refresh_revocation_cache_if_stale(conn, state.revocation_cache)
            await conn.commit()
        if state.revocation_cache.is_family_revoked(claims.session_family_id):
            raise UnauthorizedError("Session has been revoked.", code="token_revoked")
        if state.revocation_cache.is_user_disabled(claims.user_id):
            raise ForbiddenError("This account has been disabled.", code="account_disabled")

    ctx = UserContext(
        user_id=claims.user_id,
        auth_via="session",
        scopes=claims.scopes,
        session_id=claims.session_family_id,
    )
    request.state.user_id = ctx.user_id
    return ctx


async def get_session_context(
    ctx: Annotated[UserContext, Depends(get_bearer_context)],
) -> UserContext:
    """Require a browser session JWT (reject personal API tokens with 403)."""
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
    """Require that the authenticated user has verified their email address."""
    async with state.pools.app_pool.connection() as conn:
        user = await users_repo.get_user_by_id(conn, ctx.user_id)
        await conn.commit()
    if user is None:
        raise UnauthorizedError("Account not found.", code="unauthenticated")
    if user["status"] == "disabled":
        state.revocation_cache.mark_user_disabled(ctx.user_id)
        raise ForbiddenError("This account has been disabled.", code="account_disabled")
    if state.settings.EMAIL_VERIFICATION_ENABLED and user.get("email_verified_at") is None:
        raise ForbiddenError(
            "Please verify your email address before performing this action.",
            code="email_unverified",
        )
    return ctx


async def require_verified_session(
    ctx: Annotated[UserContext, Depends(get_session_context)],
    state: Annotated[AppState, Depends(get_app_state)],
) -> UserContext:
    """Require both a browser session JWT and a verified email."""
    return await require_verified_user(ctx=ctx, state=state)


def enforce_read_limit(
    request: Request,
    ctx: Annotated[UserContext, Depends(get_bearer_context)],
    state: Annotated[AppState, Depends(get_app_state)],
) -> UserContext:
    """Apply the per-replica 120/min in-process read token bucket."""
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
