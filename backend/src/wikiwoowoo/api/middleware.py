"""Security headers/CSP middleware and HTTP request observability (OBS-1, OBS-2, D-78)."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

import structlog
from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from wikiwoowoo.core.metrics import wk_http_request_duration_seconds, wk_http_requests_total

logger = structlog.get_logger(__name__)

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' https://challenges.cloudflare.com; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self' https://challenges.cloudflare.com; "
    "frame-src https://challenges.cloudflare.com; "
    "worker-src 'self'; "
    "manifest-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'; "
    "upgrade-insecure-requests"
)


class SecurityAndObservabilityMiddleware(BaseHTTPMiddleware):
    """Apply app-managed security headers/CSP and emit OBS-1 logs + OBS-2 metrics."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        start = time.monotonic()
        path = request.url.path
        method = request.method

        response = await call_next(request)

        # Security headers (07-deployment/reverse-proxy.md §7, D-78)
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

        duration = time.monotonic() - start
        route_obj = request.scope.get("route")
        route_label = getattr(route_obj, "path", path)
        status_class = f"{response.status_code // 100}xx"
        wk_http_requests_total.labels(
            route=route_label, method=method, status_class=status_class
        ).inc()
        wk_http_request_duration_seconds.labels(route=route_label, method=method).observe(duration)

        if path not in ("/healthz",):
            user_id = getattr(request.state, "user_id", None)
            logger.info(
                "http_request",
                method=method,
                route=route_label,
                status=response.status_code,
                latency_ms=round(duration * 1000, 2),
                user_id=str(user_id) if user_id is not None else None,
            )

        return response
