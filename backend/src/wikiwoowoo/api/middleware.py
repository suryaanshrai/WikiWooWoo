"""Security headers, request logs and request metrics for every response."""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Awaitable, Callable

import structlog
from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from wikiwoowoo.core.metrics import wk_http_request_duration_seconds, wk_http_requests_total

logger = structlog.get_logger(__name__)

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data: https://upload.wikimedia.org; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "worker-src 'self'; "
    "manifest-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'; "
    "upgrade-insecure-requests"
)

REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")


class SecurityAndObservabilityMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        start = time.monotonic()
        path = request.url.path

        given_id = request.headers.get("X-Request-ID", "")
        request_id = given_id if REQUEST_ID_RE.fullmatch(given_id) else uuid.uuid4().hex
        request.state.request_id = request_id
        # Never unbound: the server handles each request in a task of its own.
        structlog.contextvars.bind_contextvars(request_id=request_id)

        try:
            response = await call_next(request)
        except Exception:
            # The handler for unexpected errors runs after this and answers with 500.
            _record(request, 500, start)
            raise
        response.headers["X-Request-ID"] = request_id

        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        response.headers.setdefault("Content-Security-Policy", CSP_POLICY)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        if path.startswith(("/verify", "/reset")):
            response.headers["Referrer-Policy"] = "no-referrer"
        else:
            response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
        )
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        if path.startswith("/v1/"):
            response.headers.setdefault("Cache-Control", "no-store")

        if hasattr(request.state, "rate_limit_headers"):
            rl_headers: dict[str, str] = request.state.rate_limit_headers
            for key, val in rl_headers.items():
                response.headers.setdefault(key, val)

        _record(request, response.status_code, start)
        return response


def _record(request: Request, status: int, start: float) -> None:
    """Count the request and write its log line."""
    duration = time.monotonic() - start
    method = request.method
    route = getattr(request.scope.get("route"), "path", request.url.path)
    wk_http_requests_total.labels(
        route=route, method=method, status_class=f"{status // 100}xx"
    ).inc()
    wk_http_request_duration_seconds.labels(route=route, method=method).observe(duration)

    if request.url.path != "/healthz":
        user_id = getattr(request.state, "user_id", None)
        logger.info(
            "http_request",
            method=method,
            route=route,
            status=status,
            latency_ms=round(duration * 1000, 2),
            user_id=str(user_id) if user_id is not None else None,
            error_id=getattr(request.state, "error_id", None),
        )
