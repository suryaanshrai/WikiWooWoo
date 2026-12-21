"""FastAPI exception handlers enforcing the standard JSON error envelope (SEC-4)."""

from __future__ import annotations

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from wikiwoowoo.core.errors import AppError, ValidationAppError
from wikiwoowoo.core.ids import new_error_id

logger = structlog.get_logger(__name__)


def _rate_limit_headers(exc: AppError) -> dict[str, str]:
    headers: dict[str, str] = {}
    if exc.retry_after_seconds is not None and exc.http_status in (429, 503):
        headers["Retry-After"] = str(max(1, exc.retry_after_seconds))
    extra_headers = getattr(exc, "headers", None)
    if isinstance(extra_headers, dict):
        for k, v in extra_headers.items():
            headers[str(k)] = str(v)
    return headers


def register_exception_handlers(app: FastAPI) -> None:
    """Install canonical error-envelope handlers on ``app``."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        if exc.http_status >= 500:
            logger.error(
                "app_error",
                error_id=exc.error_id,
                code=exc.code,
                status=exc.http_status,
                path=request.url.path,
            )
        headers = _rate_limit_headers(exc)
        if hasattr(request.state, "rate_limit_headers"):
            rl_headers: dict[str, str] = request.state.rate_limit_headers
            headers = {**rl_headers, **headers}
        return JSONResponse(
            status_code=exc.http_status,
            content=exc.to_envelope(),
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        fields = [
            {
                "loc": [str(part) for part in err.get("loc", ())],
                "msg": str(err.get("msg", "invalid value")),
                "type": str(err.get("type", "validation_error")),
            }
            for err in exc.errors()
        ]
        domain_err = ValidationAppError(
            "Request validation failed.",
            details={"fields": fields},
        )
        return JSONResponse(
            status_code=domain_err.http_status,
            content=domain_err.to_envelope(),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "http_error"
        err = AppError(
            str(exc.detail) if exc.detail else "Request failed.",
            code=code,
            http_status=exc.status_code,
        )
        return JSONResponse(status_code=err.http_status, content=err.to_envelope())

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        error_id = new_error_id()
        logger.error(
            "unhandled_exception",
            error_id=error_id,
            error_type=type(exc).__name__,
            path=request.url.path,
        )
        err = AppError(
            "An internal error occurred.",
            code="internal_error",
            http_status=500,
            error_id=error_id,
        )
        return JSONResponse(status_code=500, content=err.to_envelope())
