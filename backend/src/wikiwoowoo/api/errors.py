"""Exception handlers: every error leaves the API in the same JSON shape."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from wikiwoowoo.core.errors import AppError, ValidationAppError
from wikiwoowoo.core.ids import new_error_id

logger = structlog.get_logger(__name__)


def invalid_fields_error(errors: Sequence[Any]) -> ValidationAppError:
    """Turn pydantic's error list into the API error; the submitted values stay out of it."""
    fields = [
        {"loc": [str(part) for part in err["loc"]], "msg": err["msg"], "type": err["type"]}
        for err in errors
    ]
    return ValidationAppError("Request validation failed.", details={"fields": fields})


def _respond(
    request: Request, err: AppError, headers: dict[str, str] | None = None
) -> JSONResponse:
    # Read by the request log, so that an error_id from a user leads to the request.
    request.state.error_id = err.error_id
    return JSONResponse(status_code=err.http_status, content=err.to_envelope(), headers=headers)


def register_exception_handlers(app: FastAPI) -> None:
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
        headers: dict[str, str] = dict(getattr(request.state, "rate_limit_headers", {}))
        if exc.retry_after_seconds is not None and exc.http_status in (429, 503):
            headers["Retry-After"] = str(max(1, exc.retry_after_seconds))
        return _respond(request, exc, headers)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return _respond(request, invalid_fields_error(exc.errors()))

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "http_error"
        err = AppError(
            str(exc.detail) if exc.detail else "Request failed.",
            code=code,
            http_status=exc.status_code,
        )
        return _respond(request, err)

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
        # This answer does not pass the middleware that sets the header on all others.
        return _respond(request, err, {"X-Request-ID": request.state.request_id})
