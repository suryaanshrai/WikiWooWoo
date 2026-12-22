"""Account routes: register, verify, sign in, refresh, sign out and password reset."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import structlog
from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection
from pydantic import ValidationError

from wikiwoowoo.api.deps import (
    AppState,
    ClientIpDep,
    SessionCtxDep,
    StateDep,
    require_csrf,
)
from wikiwoowoo.api.errors import invalid_fields_error
from wikiwoowoo.api.schemas import (
    AuthTokenResponse,
    EmptyRequest,
    LoginRequest,
    LogoutRequest,
    MessageResponse,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    RegisterRequest,
    VerifyEmailRequest,
    serialize_user,
)
from wikiwoowoo.auth.ip import hash_identifier
from wikiwoowoo.auth.passwords import (
    hash_password,
    normalize_email,
    validate_clean_name,
    validate_password_policy,
    verify_password_constant_time,
)
from wikiwoowoo.auth.tokens import (
    ACCESS_TOKEN_TTL_SECONDS,
    REFRESH_ABSOLUTE_DAYS,
    REFRESH_COOKIE_NAME,
    REFRESH_COOKIE_PATH,
    generate_url_token,
    sha256_bytes,
)
from wikiwoowoo.core.config import reveal
from wikiwoowoo.core.errors import ForbiddenError, UnauthorizedError
from wikiwoowoo.core.metrics import wk_auth_events_total
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import limits as limits_repo
from wikiwoowoo.db.repos import outbox as outbox_repo
from wikiwoowoo.db.repos import personal_tokens as tokens_repo
from wikiwoowoo.db.repos import sessions as sessions_repo
from wikiwoowoo.db.repos import users as users_repo
from wikiwoowoo.db.repos.service_flags import get_service_flags

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/v1/auth", tags=["auth"])

# The same answer whether or not the account exists, so nobody can probe for addresses.
_REGISTER_MSG = "If this email is eligible, a verification link has been sent."
_REGISTER_NO_VERIFY_MSG = "If this email is eligible, you can now sign in."
_RESET_REQUEST_MSG = "If an account exists, a reset link has been sent."
_GLOBAL_REGISTER_ALERT_THRESHOLD = 50


def _count_event(action: str) -> None:
    wk_auth_events_total.labels(action=action).inc()


def _hash_for_limits(state: AppState, value: str) -> bytes:
    return hash_identifier(value, reveal(state.settings.secrets.token_pepper))


def _user_agent(request: Request) -> str | None:
    return request.headers.get("user-agent", "")[:512] or None


def _reject_if_limited(
    request: Request, limit: limits_repo.RateLimitResult, *, event: str, message: str
) -> None:
    if not limit.allowed:
        request.state.rate_limit_headers = limit.headers()
        _count_event(event)
        limit.raise_if_limited(message)


def _set_refresh_cookie(response: Response, raw_refresh: str) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=raw_refresh,
        max_age=REFRESH_ABSOLUTE_DAYS * 86400,
        path=REFRESH_COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )


def _session_response(
    state: AppState, *, user: dict[str, Any], family_id: uuid.UUID, refresh_token: str
) -> JSONResponse:
    payload = AuthTokenResponse(
        access_token=state.jwt_manager.issue(user_id=user["id"], session_family_id=family_id),
        expires_in=ACCESS_TOKEN_TTL_SECONDS,
        user=serialize_user(user),
    )
    response = JSONResponse(content=payload.model_dump(mode="json"))
    _set_refresh_cookie(response, refresh_token)
    return response


async def _start_session(
    conn: AsyncConnection[Any],
    request: Request,
    state: AppState,
    *,
    user: dict[str, Any],
    client_ip: str,
) -> JSONResponse:
    refresh_token = generate_url_token()
    session = await sessions_repo.create_auth_session(
        conn,
        user_id=user["id"],
        refresh_hash=sha256_bytes(refresh_token),
        user_agent=_user_agent(request),
        ip_hash=_hash_for_limits(state, client_ip),
    )
    return _session_response(
        state, user=user, family_id=session["family_id"], refresh_token=refresh_token
    )


async def _mail_verification_link(
    conn: AsyncConnection[Any],
    state: AppState,
    *,
    user_id: uuid.UUID,
    email: str,
    new_account: bool,
) -> None:
    token = generate_url_token()
    await users_repo.create_email_verification(
        conn, user_id=user_id, email=email, token_hash=sha256_bytes(token), ttl_hours=24
    )
    await outbox_repo.enqueue_email(
        conn,
        user_id=user_id,
        kind="verify_email",
        to_address=email,
        subject="Verify your WikiWooWoo email address",
        template="verify_address",
        context={
            "link": f"{state.settings.PUBLIC_BASE_URL}/verify?token={token}",
            "new_account": new_account,
        },
    )


@router.post("/register", status_code=status.HTTP_202_ACCEPTED, response_model=MessageResponse)
async def register(
    body: RegisterRequest,
    request: Request,
    state: StateDep,
    client_ip: ClientIpDep,
) -> MessageResponse:
    email = normalize_email(body.email)
    validate_password_policy(body.password)
    display_name = body.display_name
    if display_name is not None:
        display_name = validate_clean_name(display_name, field_name="display_name", max_len=60)

    captcha_enabled = await _check_registration_allowed(request, state, client_ip)
    # Slow work without a pool connection: a few slow captcha calls would block the whole API.
    await state.turnstile.verify(
        body.turnstile_token, remote_ip=client_ip, db_flag_enabled=captcha_enabled
    )
    password_hash = await asyncio.to_thread(hash_password, body.password)

    must_verify = state.settings.EMAIL_VERIFICATION_ENABLED
    async with state.pools.app_pool.connection() as conn:
        created = await users_repo.create_user_if_absent(
            conn,
            email=email,
            password_hash=password_hash,
            display_name=display_name,
            status="unverified" if must_verify else "active",
        )
        if created is None:
            existing = await users_repo.get_user_by_email(conn, email)
            await outbox_repo.enqueue_email(
                conn,
                user_id=existing["id"] if existing else None,
                kind="verify_email",
                to_address=email,
                subject="You already have a WikiWooWoo account",
                template="account_exists",
                context={
                    "link": f"{state.settings.PUBLIC_BASE_URL}/login",
                    "forgot_link": f"{state.settings.PUBLIC_BASE_URL}/forgot-password",
                },
            )
        elif must_verify:
            await _mail_verification_link(
                conn, state, user_id=created["id"], email=email, new_account=True
            )
        await conn.commit()

    _count_event("register_duplicate" if created is None else "register_created")
    return MessageResponse(message=_REGISTER_MSG if must_verify else _REGISTER_NO_VERIFY_MSG)


async def _check_registration_allowed(request: Request, state: AppState, client_ip: str) -> bool:
    """Raise if registration is closed or over a limit; returns whether a captcha is needed."""
    settings = state.settings
    async with state.pools.app_pool.connection() as conn:
        flags = await get_service_flags(conn)
        # Invites and domain lists are not enforced yet: every mode but "open" is closed.
        if flags.registration_mode != "open" or settings.REGISTRATION_MODE != "open":
            raise ForbiddenError("Registration is currently closed.", code="registration_closed")

        ip_limit = await limits_repo.check_fixed_window(
            conn,
            subject=f"ip:{_hash_for_limits(state, client_ip).hex()}",
            bucket="register_ip",
            limit=settings.REGISTER_PER_IP_HOUR,
            window_seconds=3600,
        )
        global_limit = await limits_repo.check_fixed_window(
            conn,
            subject="global",
            bucket="register_global",
            limit=settings.REGISTER_GLOBAL_HOUR,
            window_seconds=3600,
        )
        await conn.commit()

    request.state.rate_limit_headers = ip_limit.headers()
    _reject_if_limited(
        request,
        ip_limit,
        event="register_rate_limited_ip",
        message="Too many registration attempts. Please try again later.",
    )
    _reject_if_limited(
        request,
        global_limit,
        event="register_rate_limited_global",
        message="Registration capacity reached temporarily. Please try again later.",
    )
    registrations = global_limit.limit - global_limit.remaining
    if registrations == _GLOBAL_REGISTER_ALERT_THRESHOLD:
        logger.warning("register_global_threshold_reached", count=registrations)
    return flags.captcha_enabled


@router.post("/verify", response_model=AuthTokenResponse)
async def verify_email(
    body: VerifyEmailRequest,
    request: Request,
    state: StateDep,
    client_ip: ClientIpDep,
) -> JSONResponse:
    async with state.pools.app_pool.connection() as conn:
        user = await users_repo.consume_email_verification(
            conn, token_hash=sha256_bytes(body.token)
        )
        response = await _start_session(conn, request, state, user=user, client_ip=client_ip)
        await conn.commit()
    _count_event("verify_ok")
    return response


@router.post(
    "/verify/resend",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=MessageResponse,
)
async def resend_verification(
    request: Request,
    ctx: SessionCtxDep,
    state: StateDep,
    body: EmptyRequest | None = None,
) -> JSONResponse:
    async with state.pools.app_pool.connection() as conn:
        user = await users_repo.get_me(conn, ctx)
        if user["status"] == "active" and user["email_verified_at"] is not None:
            return JSONResponse(content={"message": "Email already verified."})

        limit = await limits_repo.check_fixed_window(
            conn,
            subject=f"user:{ctx.user_id}",
            bucket="verify_resend",
            limit=3,
            window_seconds=3600,
        )
        await conn.commit()
        request.state.rate_limit_headers = limit.headers()
        limit.raise_if_limited("Too many verification email requests. Please try again later.")

        await _mail_verification_link(
            conn, state, user_id=ctx.user_id, email=user["email"], new_account=False
        )
        await conn.commit()

    _count_event("verify_resend")
    return JSONResponse(
        status_code=202,
        content={"message": "Verification email sent."},
        headers=request.state.rate_limit_headers,
    )


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    body: LoginRequest,
    request: Request,
    state: StateDep,
    client_ip: ClientIpDep,
) -> JSONResponse:
    email = normalize_email(body.email)
    async with state.pools.app_pool.connection() as conn:
        email_limit = await limits_repo.check_fixed_window(
            conn,
            subject=f"email:{_hash_for_limits(state, email.lower()).hex()}",
            bucket="login_email",
            limit=10,
            window_seconds=900,
        )
        ip_limit = await limits_repo.check_fixed_window(
            conn,
            subject=f"ip:{_hash_for_limits(state, client_ip).hex()}",
            bucket="login_ip",
            limit=30,
            window_seconds=900,
        )
        user = await users_repo.get_user_by_email(conn, email)
        await conn.commit()

    request.state.rate_limit_headers = email_limit.headers()
    for limit in (email_limit, ip_limit):
        _reject_if_limited(
            request,
            limit,
            event="login_rate_limited",
            message="Too many login attempts. Please try again later.",
        )

    password_ok = await asyncio.to_thread(
        verify_password_constant_time,
        body.password,
        user["password_hash"] if user is not None else None,
    )
    if user is None or not password_ok:
        _count_event("login_failed")
        raise UnauthorizedError("Invalid email or password.", code="invalid_credentials")
    if user["status"] == "disabled":
        state.revocation_cache.mark_user_disabled(user["id"])
        _count_event("login_disabled")
        raise ForbiddenError("This account has been disabled.", code="account_disabled")

    async with state.pools.app_pool.connection() as conn:
        response = await _start_session(conn, request, state, user=user, client_ip=client_ip)
        await users_repo.touch_last_login(conn, user["id"])
        await conn.commit()
    _count_event("login_ok")
    return response


@router.post("/refresh", response_model=AuthTokenResponse, dependencies=[Depends(require_csrf)])
async def refresh(
    request: Request,
    state: StateDep,
    client_ip: ClientIpDep,
) -> JSONResponse:
    old_token = request.cookies.get(REFRESH_COOKIE_NAME)
    if not old_token:
        raise UnauthorizedError("Missing refresh cookie.", code="token_expired")

    new_token = generate_url_token()
    async with state.pools.app_pool.connection() as conn:
        result = await sessions_repo.rotate_auth_session(
            conn,
            old_refresh_hash=sha256_bytes(old_token),
            new_refresh_hash=sha256_bytes(new_token),
            user_agent=_user_agent(request),
            ip_hash=_hash_for_limits(state, client_ip),
        )
        await conn.commit()

    if result.reused_family_id is not None:
        state.revocation_cache.mark_family_revoked(result.reused_family_id)
        _count_event("refresh_reuse_detected")
    if result.error is not None:
        raise result.error
    assert result.user is not None and result.session is not None

    _count_event("refresh_ok")
    return _session_response(
        state,
        user=result.user,
        family_id=result.session["family_id"],
        refresh_token=new_token,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def logout(request: Request, state: StateDep) -> Response:
    raw_body = await request.body()
    all_sessions = False
    if raw_body.strip():
        try:
            all_sessions = LogoutRequest.model_validate_json(raw_body).all_sessions
        except ValidationError as exc:
            raise invalid_fields_error(exc.errors()) from exc

    refresh_token = request.cookies.get(REFRESH_COOKIE_NAME)
    if refresh_token:
        async with state.pools.app_pool.connection() as conn:
            revoked = await sessions_repo.revoke_session_by_refresh_hash(
                conn, refresh_hash=sha256_bytes(refresh_token), all_sessions=all_sessions
            )
            await conn.commit()
        for family_id in revoked:
            state.revocation_cache.mark_family_revoked(family_id)

    _count_event("logout")
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_refresh_cookie(response)
    return response


@router.post(
    "/password-reset/request",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=MessageResponse,
)
async def password_reset_request(
    body: PasswordResetRequest,
    state: StateDep,
    client_ip: ClientIpDep,
) -> MessageResponse:
    email = normalize_email(body.email)
    async with state.pools.app_pool.connection() as conn:
        flags = await get_service_flags(conn)
        await conn.commit()
    await state.turnstile.verify(
        body.turnstile_token,
        remote_ip=client_ip,
        db_flag_enabled=flags.captcha_enabled,
    )

    async with state.pools.app_pool.connection() as conn:
        email_limit = await limits_repo.check_fixed_window(
            conn,
            subject=f"email:{_hash_for_limits(state, email.lower()).hex()}",
            bucket="pw_reset_email",
            limit=3,
            window_seconds=3600,
        )
        ip_limit = await limits_repo.check_fixed_window(
            conn,
            subject=f"ip:{_hash_for_limits(state, client_ip).hex()}",
            bucket="pw_reset_ip",
            limit=10,
            window_seconds=3600,
        )
        await conn.commit()

        # Over the limit the answer stays the same, or it would show that the account exists.
        if not email_limit.allowed or not ip_limit.allowed:
            _count_event("pw_reset_dropped_rl")
            return MessageResponse(message=_RESET_REQUEST_MSG)

        user = await users_repo.get_user_by_email(conn, email)
        if user is not None and user["status"] != "disabled":
            token = generate_url_token()
            await users_repo.create_password_reset(
                conn, user_id=user["id"], token_hash=sha256_bytes(token), ttl_hours=1
            )
            await outbox_repo.enqueue_email(
                conn,
                user_id=user["id"],
                kind="password_reset",
                to_address=user["email"],
                subject="Reset your WikiWooWoo password",
                template="reset_password",
                context={"link": f"{state.settings.PUBLIC_BASE_URL}/reset-password?token={token}"},
            )
        await conn.commit()

    _count_event("pw_reset_requested")
    return MessageResponse(message=_RESET_REQUEST_MSG)


@router.post("/password-reset/confirm", response_model=MessageResponse)
async def password_reset_confirm(
    body: PasswordResetConfirmRequest,
    state: StateDep,
) -> MessageResponse:
    validate_password_policy(body.new_password, field_name="new_password")

    async with state.pools.app_pool.connection() as conn:
        user_id = await users_repo.consume_password_reset(conn, token_hash=sha256_bytes(body.token))
        new_hash = await asyncio.to_thread(hash_password, body.new_password)
        await users_repo.update_password(conn, user_id, new_hash)
        revoked_families = await sessions_repo.revoke_all_user_sessions(
            conn, user_id, reason="password_reset"
        )
        # Personal tokens keep working, so tell the user which ones there are.
        ctx = UserContext(user_id=user_id, auth_via="session")
        tokens = await tokens_repo.list_personal_tokens(conn, ctx)
        user = await users_repo.get_user_by_id(conn, user_id)
        if user is not None and tokens:
            await outbox_repo.enqueue_email(
                conn,
                user_id=user_id,
                kind="password_reset",
                to_address=user["email"],
                subject="Your WikiWooWoo password was changed",
                template="password_changed",
                context={
                    "tokens": tokens,
                    "link": f"{state.settings.PUBLIC_BASE_URL}/settings",
                    "forgot_link": f"{state.settings.PUBLIC_BASE_URL}/forgot-password",
                },
            )
        await conn.commit()

    for family_id in revoked_families:
        state.revocation_cache.mark_family_revoked(family_id)
    _count_event("pw_reset_confirmed")
    return MessageResponse(message="Password updated. Please sign in.")
