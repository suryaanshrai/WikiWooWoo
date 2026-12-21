"""Auth routes: register, verify, resend, login, refresh, logout, password reset (D-54/76)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import structlog
from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from wikiwoowoo.api.deps import (
    AppState,
    ClientIpDep,
    SessionCtxDep,
    StateDep,
    require_csrf,
)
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
from wikiwoowoo.core.errors import (
    ForbiddenError,
    UnauthorizedError,
    ValidationAppError,
)
from wikiwoowoo.core.metrics import wk_auth_events_total
from wikiwoowoo.db.context import UserContext
from wikiwoowoo.db.repos import limits as limits_repo
from wikiwoowoo.db.repos import outbox as outbox_repo
from wikiwoowoo.db.repos import users as users_repo

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/v1/auth", tags=["auth"])

_REGISTER_MSG = "If this email is eligible, a verification link has been sent."
_REGISTER_NO_VERIFY_MSG = "If this email is eligible, you can now sign in."
_RESET_REQUEST_MSG = "If an account exists, a reset link has been sent."
_GLOBAL_REGISTER_ALERT_THRESHOLD = 50


def _secret_value(secret_str: Any) -> str:
    return secret_str.get_secret_value() if secret_str is not None else ""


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


def _issue_session_response(
    state: AppState,
    *,
    user: dict[str, Any],
    family_id: uuid.UUID,
    raw_refresh: str,
) -> JSONResponse:
    access_token = state.jwt_manager.issue(
        user_id=user["id"],
        session_family_id=family_id,
    )
    payload = AuthTokenResponse(
        access_token=access_token,
        expires_in=ACCESS_TOKEN_TTL_SECONDS,
        user=serialize_user(user),
    )
    resp = JSONResponse(status_code=200, content=payload.model_dump(mode="json"))
    _set_refresh_cookie(resp, raw_refresh)
    return resp


@router.post("/register", status_code=status.HTTP_202_ACCEPTED, response_model=MessageResponse)
async def register(
    body: RegisterRequest,
    request: Request,
    state: StateDep,
    client_ip: ClientIpDep,
) -> MessageResponse:
    email = normalize_email(body.email)
    validate_password_policy(body.password)
    display_name = (
        validate_clean_name(body.display_name, field_name="display_name", max_len=60)
        if body.display_name is not None
        else None
    )

    pepper = _secret_value(state.settings.secrets.token_pepper)
    ip_hash = hash_identifier(client_ip, pepper)
    ip_subject = f"ip:{ip_hash.hex()}"

    async with state.pools.app_pool.connection() as conn:
        flags = await users_repo.get_service_flags(conn)
        # Invites and domain lists are not enforced yet: every mode but "open" is closed.
        if flags.registration_mode != "open" or state.settings.REGISTRATION_MODE != "open":
            await conn.commit()
            raise ForbiddenError("Registration is currently closed.", code="registration_closed")

        ip_limit = await limits_repo.check_fixed_window(
            conn,
            subject=ip_subject,
            bucket="register_ip",
            limit=state.settings.REGISTER_PER_IP_HOUR,
            window_seconds=3600,
        )
        global_limit = await limits_repo.check_fixed_window(
            conn,
            subject="global",
            bucket="register_global",
            limit=state.settings.REGISTER_GLOBAL_HOUR,
            window_seconds=3600,
        )
        await conn.commit()

    request.state.rate_limit_headers = ip_limit.headers()
    if not ip_limit.allowed:
        wk_auth_events_total.labels(action="register_rate_limited_ip").inc()
        ip_limit.raise_if_limited("Too many registration attempts. Please try again later.")
    if not global_limit.allowed:
        request.state.rate_limit_headers = global_limit.headers()
        wk_auth_events_total.labels(action="register_rate_limited_global").inc()
        global_limit.raise_if_limited(
            "Registration capacity reached temporarily. Please try again later."
        )
    global_used = global_limit.limit - global_limit.remaining
    if global_used == _GLOBAL_REGISTER_ALERT_THRESHOLD:
        logger.warning("register_global_threshold_reached", count=global_used)

    # Slow work without a pool connection: a few slow captcha calls would block the whole API.
    await state.turnstile.verify(
        body.turnstile_token,
        remote_ip=client_ip,
        db_flag_enabled=flags.captcha_enabled,
    )
    verify = state.settings.EMAIL_VERIFICATION_ENABLED
    pw_hash = await asyncio.to_thread(hash_password, body.password)

    async with state.pools.app_pool.connection() as conn:
        created = await users_repo.create_user_if_absent(
            conn,
            email=email,
            password_hash=pw_hash,
            display_name=display_name,
            status="unverified" if verify else "active",
        )
        if created is not None:
            if verify:
                raw_token = generate_url_token(32)
                await users_repo.create_email_verification(
                    conn,
                    user_id=created["id"],
                    email=email,
                    token_hash=sha256_bytes(raw_token),
                    ttl_hours=24,
                )
                verify_link = f"{state.settings.PUBLIC_BASE_URL}/verify?token={raw_token}"
                await outbox_repo.enqueue_email(
                    conn,
                    user_id=created["id"],
                    kind="verify_email",
                    to_address=email,
                    subject="Verify your WikiWooWoo email address",
                    body_text=(
                        "Welcome to WikiWooWoo.\n\n"
                        "Please verify your email address by opening this link "
                        "(valid for 24 hours):\n"
                        f"{verify_link}\n\n"
                        "If you did not request this account, you can ignore this email."
                    ),
                )
            wk_auth_events_total.labels(action="register_created").inc()
        else:
            existing = await users_repo.get_user_by_email(conn, email)
            await outbox_repo.enqueue_email(
                conn,
                user_id=existing["id"] if existing else None,
                kind="verify_email",
                to_address=email,
                subject="You already have a WikiWooWoo account",
                body_text=(
                    "Someone tried to register a WikiWooWoo account with this email address, "
                    "but an account already exists.\n\n"
                    f"Sign in at: {state.settings.PUBLIC_BASE_URL}/login\n"
                    "If you forgot your password, you can request a password reset."
                ),
            )
            wk_auth_events_total.labels(action="register_duplicate").inc()

        await conn.commit()

    return MessageResponse(message=_REGISTER_MSG if verify else _REGISTER_NO_VERIFY_MSG)


@router.post("/verify", response_model=AuthTokenResponse)
async def verify_email(
    body: VerifyEmailRequest,
    request: Request,
    state: StateDep,
    client_ip: ClientIpDep,
) -> JSONResponse:
    pepper = _secret_value(state.settings.secrets.token_pepper)
    ip_hash = hash_identifier(client_ip, pepper)
    raw_refresh = generate_url_token(32)
    user_agent = request.headers.get("user-agent", "")[:512] or None

    async with state.pools.app_pool.connection() as conn:
        user = await users_repo.consume_email_verification(
            conn, token_hash=sha256_bytes(body.token)
        )
        session = await users_repo.create_auth_session(
            conn,
            user_id=user["id"],
            refresh_hash=sha256_bytes(raw_refresh),
            user_agent=user_agent,
            ip_hash=ip_hash,
        )
        await conn.commit()

    wk_auth_events_total.labels(action="verify_ok").inc()
    return _issue_session_response(
        state, user=user, family_id=session["family_id"], raw_refresh=raw_refresh
    )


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
        if user["status"] == "active" and user.get("email_verified_at") is not None:
            await conn.commit()
            return JSONResponse(status_code=200, content={"message": "Email already verified."})

        rl = await limits_repo.check_fixed_window(
            conn,
            subject=f"user:{ctx.user_id}",
            bucket="verify_resend",
            limit=3,
            window_seconds=3600,
        )
        await conn.commit()
        request.state.rate_limit_headers = rl.headers()
        rl.raise_if_limited("Too many verification email requests. Please try again later.")

        raw_token = generate_url_token(32)
        email = str(user["email"])
        await users_repo.create_email_verification(
            conn,
            user_id=ctx.user_id,
            email=email,
            token_hash=sha256_bytes(raw_token),
            ttl_hours=24,
        )
        verify_link = f"{state.settings.PUBLIC_BASE_URL}/verify?token={raw_token}"
        await outbox_repo.enqueue_email(
            conn,
            user_id=ctx.user_id,
            kind="verify_email",
            to_address=email,
            subject="Verify your WikiWooWoo email address",
            body_text=(
                "Please verify your email address by opening this link (valid for 24 hours):\n"
                f"{verify_link}\n"
            ),
        )
        await conn.commit()

    wk_auth_events_total.labels(action="verify_resend").inc()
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
    pepper = _secret_value(state.settings.secrets.token_pepper)
    ip_hash = hash_identifier(client_ip, pepper)
    email_hash = hash_identifier(email.lower(), pepper)

    async with state.pools.app_pool.connection() as conn:
        email_rl = await limits_repo.check_fixed_window(
            conn,
            subject=f"email:{email_hash.hex()}",
            bucket="login_email",
            limit=10,
            window_seconds=900,
        )
        ip_rl = await limits_repo.check_fixed_window(
            conn,
            subject=f"ip:{ip_hash.hex()}",
            bucket="login_ip",
            limit=30,
            window_seconds=900,
        )
        user = await users_repo.get_user_by_email(conn, email)
        await conn.commit()

    request.state.rate_limit_headers = email_rl.headers()
    if not email_rl.allowed:
        wk_auth_events_total.labels(action="login_rate_limited").inc()
        email_rl.raise_if_limited("Too many login attempts. Please try again later.")
    if not ip_rl.allowed:
        request.state.rate_limit_headers = ip_rl.headers()
        wk_auth_events_total.labels(action="login_rate_limited").inc()
        ip_rl.raise_if_limited("Too many login attempts. Please try again later.")

    pw_ok = await asyncio.to_thread(
        verify_password_constant_time,
        body.password,
        user["password_hash"] if user is not None else None,
    )
    if user is None or not pw_ok:
        wk_auth_events_total.labels(action="login_failed").inc()
        raise UnauthorizedError("Invalid email or password.", code="invalid_credentials")
    if user["status"] == "disabled":
        state.revocation_cache.mark_user_disabled(user["id"])
        wk_auth_events_total.labels(action="login_disabled").inc()
        raise ForbiddenError("This account has been disabled.", code="account_disabled")

    raw_refresh = generate_url_token(32)
    user_agent = request.headers.get("user-agent", "")[:512] or None
    async with state.pools.app_pool.connection() as conn:
        session = await users_repo.create_auth_session(
            conn,
            user_id=user["id"],
            refresh_hash=sha256_bytes(raw_refresh),
            user_agent=user_agent,
            ip_hash=ip_hash,
        )
        await users_repo.touch_last_login(conn, user["id"])
        await conn.commit()

    wk_auth_events_total.labels(action="login_ok").inc()
    return _issue_session_response(
        state, user=user, family_id=session["family_id"], raw_refresh=raw_refresh
    )


@router.post("/refresh", response_model=AuthTokenResponse, dependencies=[Depends(require_csrf)])
async def refresh(
    request: Request,
    state: StateDep,
    client_ip: ClientIpDep,
) -> JSONResponse:
    raw_cookie = request.cookies.get(REFRESH_COOKIE_NAME)
    if not raw_cookie:
        raise UnauthorizedError("Missing refresh cookie.", code="token_expired")

    pepper = _secret_value(state.settings.secrets.token_pepper)
    ip_hash = hash_identifier(client_ip, pepper)
    new_raw_refresh = generate_url_token(32)
    user_agent = request.headers.get("user-agent", "")[:512] or None

    async with state.pools.app_pool.connection() as conn:
        result = await users_repo.rotate_auth_session(
            conn,
            old_refresh_hash=sha256_bytes(raw_cookie),
            new_refresh_hash=sha256_bytes(new_raw_refresh),
            user_agent=user_agent,
            ip_hash=ip_hash,
        )
        await conn.commit()

    if result.reuse_detected_family_id is not None:
        state.revocation_cache.mark_family_revoked(result.reuse_detected_family_id)
        wk_auth_events_total.labels(action="refresh_reuse_detected").inc()
        raise UnauthorizedError(
            result.error_message or "Session reuse detected.",
            code="session_reuse_detected",
        )
    if result.account_disabled:
        raise ForbiddenError(
            result.error_message or "This account has been disabled.",
            code="account_disabled",
        )
    if result.user is None or result.session is None:
        raise UnauthorizedError(
            result.error_message or "Session expired.",
            code=result.error_code or "token_expired",
        )

    wk_auth_events_total.labels(action="refresh_ok").inc()
    return _issue_session_response(
        state,
        user=result.user,
        family_id=result.session["family_id"],
        raw_refresh=new_raw_refresh,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def logout(
    request: Request,
    state: StateDep,
) -> Response:
    raw_body = await request.body()
    all_sessions = False
    if raw_body.strip():
        try:
            parsed = LogoutRequest.model_validate_json(raw_body)
            all_sessions = parsed.all_sessions
        except ValidationError as exc:
            fields = [
                {
                    "loc": [str(p) for p in err.get("loc", ())],
                    "msg": str(err.get("msg", "invalid value")),
                    "type": str(err.get("type", "validation_error")),
                }
                for err in exc.errors()
            ]
            raise ValidationAppError(
                "Request validation failed.", details={"fields": fields}
            ) from exc

    raw_cookie = request.cookies.get(REFRESH_COOKIE_NAME)
    if raw_cookie:
        async with state.pools.app_pool.connection() as conn:
            revoked = await users_repo.revoke_session_by_refresh_hash(
                conn,
                refresh_hash=sha256_bytes(raw_cookie),
                all_sessions=all_sessions,
                reason="logout",
            )
            await conn.commit()
        for fam in revoked:
            state.revocation_cache.mark_family_revoked(fam)

    wk_auth_events_total.labels(action="logout").inc()
    resp = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_refresh_cookie(resp)
    return resp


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
    pepper = _secret_value(state.settings.secrets.token_pepper)
    ip_hash = hash_identifier(client_ip, pepper)
    email_hash = hash_identifier(email.lower(), pepper)

    async with state.pools.app_pool.connection() as conn:
        flags = await users_repo.get_service_flags(conn)
        await conn.commit()
    await state.turnstile.verify(
        body.turnstile_token,
        remote_ip=client_ip,
        db_flag_enabled=flags.captcha_enabled,
    )

    async with state.pools.app_pool.connection() as conn:
        email_rl = await limits_repo.check_fixed_window(
            conn,
            subject=f"email:{email_hash.hex()}",
            bucket="pw_reset_email",
            limit=3,
            window_seconds=3600,
        )
        ip_rl = await limits_repo.check_fixed_window(
            conn,
            subject=f"ip:{ip_hash.hex()}",
            bucket="pw_reset_ip",
            limit=10,
            window_seconds=3600,
        )
        await conn.commit()

        # Silently drop above rate limits (anti-enumeration).
        if not email_rl.allowed or not ip_rl.allowed:
            wk_auth_events_total.labels(action="pw_reset_dropped_rl").inc()
            return MessageResponse(message=_RESET_REQUEST_MSG)

        user = await users_repo.get_user_by_email(conn, email)
        if user is not None and user["status"] != "disabled":
            raw_token = generate_url_token(32)
            await users_repo.create_password_reset(
                conn,
                user_id=user["id"],
                token_hash=sha256_bytes(raw_token),
                ttl_hours=1,
            )
            reset_link = f"{state.settings.PUBLIC_BASE_URL}/reset-password?token={raw_token}"
            await outbox_repo.enqueue_email(
                conn,
                user_id=user["id"],
                kind="password_reset",
                to_address=str(user["email"]),
                subject="Reset your WikiWooWoo password",
                body_text=(
                    "A password reset was requested for your WikiWooWoo account.\n\n"
                    f"Open this link to choose a new password (valid for 1 hour):\n"
                    f"{reset_link}\n\n"
                    "If you did not request this, you can safely ignore this email."
                ),
            )
        await conn.commit()

    wk_auth_events_total.labels(action="pw_reset_requested").inc()
    return MessageResponse(message=_RESET_REQUEST_MSG)


@router.post("/password-reset/confirm", response_model=MessageResponse)
async def password_reset_confirm(
    body: PasswordResetConfirmRequest,
    state: StateDep,
) -> MessageResponse:
    validate_password_policy(body.new_password, field_name="new_password")

    async with state.pools.app_pool.connection() as conn:
        user_id = await users_repo.consume_password_reset(
            conn, token_hash=sha256_bytes(body.token)
        )
        new_hash = await asyncio.to_thread(hash_password, body.new_password)
        await users_repo.update_password(conn, user_id, new_hash)
        revoked_families = await users_repo.revoke_all_user_sessions(
            conn, user_id, reason="password_reset"
        )
        # Keep personal tokens active, and email user a list of them (D-70).
        ctx = UserContext(user_id=user_id, auth_via="session")
        tokens = await users_repo.list_personal_tokens(conn, ctx)
        user = await users_repo.get_user_by_id(conn, user_id)
        if user is not None and tokens:
            listing = "\n".join(f"- {t['name']} (prefix: wwt_{t['prefix']}_...)" for t in tokens)
            await outbox_repo.enqueue_email(
                conn,
                user_id=user_id,
                kind="password_reset",
                to_address=str(user["email"]),
                subject="Your WikiWooWoo password was changed",
                body_text=(
                    "Your password has been updated and all browser sessions were signed out.\n\n"
                    "The following personal API tokens remain active. Revoke any you no longer "
                    "recognize in Settings:\n"
                    f"{listing}\n"
                ),
            )
        await conn.commit()

    for fam in revoked_families:
        state.revocation_cache.mark_family_revoked(fam)
    wk_auth_events_total.labels(action="pw_reset_confirmed").inc()
    return MessageResponse(message="Password updated. Please sign in.")
