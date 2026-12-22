"""Health and readiness probes."""

from __future__ import annotations

import asyncio

import structlog
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from wikiwoowoo.api.deps import StateDep
from wikiwoowoo.api.schemas import HealthResponse, ReadyResponse
from wikiwoowoo.db.repos.service_flags import get_service_flags

logger = structlog.get_logger(__name__)
router = APIRouter(tags=["health"])


@router.get("/healthz", response_model=HealthResponse)
async def healthz() -> HealthResponse:
    """Alive when it answers; asks no other service."""
    return HealthResponse(status="ok")


@router.get("/readyz", response_model=ReadyResponse)
async def readyz(state: StateDep) -> JSONResponse:
    """Ready when the database answers, its schema is current and live events are connected."""
    db_ok = schema_ok = spend_capped = False
    try:
        async with asyncio.timeout(1.0), state.pools.app_pool.connection() as conn:
            cur = await conn.execute("SELECT version_num FROM alembic_version LIMIT 1")
            version = await cur.fetchone()
            flags = await get_service_flags(conn)
            expected = state.expected_alembic_head
            schema_ok = version is not None and expected in (None, version["version_num"])
            spend_capped = flags.spend_capped
            db_ok = True
    except Exception as exc:
        logger.warning("readiness_check_failed", error=type(exc).__name__)
        schema_ok = False
    listen_ok = state.event_hub.is_listen_connected()

    ready = db_ok and schema_ok and listen_ok
    payload = ReadyResponse(
        status="ready" if ready else "not_ready",
        db="ok" if db_ok else "error",
        schema_status="ok" if schema_ok else "error",
        listen="ok" if listen_ok else "error",
        spend_capped=spend_capped,
    )
    return JSONResponse(
        status_code=200 if ready else 503,
        content=payload.model_dump(by_alias=True),
    )
