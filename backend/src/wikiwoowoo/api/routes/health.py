"""Health and readiness probe routes (OPS-3)."""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from wikiwoowoo.api.deps import StateDep
from wikiwoowoo.api.schemas import HealthResponse, ReadyResponse
from wikiwoowoo.db.repos import users as users_repo

router = APIRouter(tags=["health"])


@router.get("/healthz", response_model=HealthResponse)
async def healthz() -> HealthResponse:
    """Fast event-loop liveness probe (<10 ms); no DB or external calls."""
    return HealthResponse(status="ok")


@router.get("/readyz", response_model=ReadyResponse)
async def readyz(state: StateDep) -> JSONResponse:
    """Check Postgres connectivity, Alembic head, EventHub LISTEN, and spend_capped."""
    db_status: Literal["ok", "error"] = "error"
    schema_status: Literal["ok", "error"] = "error"
    listen_status: Literal["ok", "error"] = "ok"
    spend_capped = False

    try:
        async with asyncio.timeout(1.0):
            async with state.pools.app_pool.connection() as conn:
                cur = await conn.execute("SELECT 1 AS ok")
                row = await cur.fetchone()
                if row and row.get("ok") == 1:
                    db_status = "ok"

                if db_status == "ok":
                    ver_cur = await conn.execute("SELECT version_num FROM alembic_version LIMIT 1")
                    ver_row = await ver_cur.fetchone()
                    current_rev = str(ver_row["version_num"]) if ver_row else None
                    if current_rev and (
                        state.expected_alembic_head is None
                        or current_rev == state.expected_alembic_head
                    ):
                        schema_status = "ok"

                    flags = await users_repo.get_service_flags(conn)
                    spend_capped = flags.spend_capped
                await conn.commit()
    except Exception:
        db_status = "error"
        schema_status = "error"

    if state.listen_health_check is not None:
        try:
            listen_status = "ok" if state.listen_health_check() else "error"
        except Exception:
            listen_status = "error"
    elif db_status != "ok":
        listen_status = "error"

    ready = db_status == "ok" and schema_status == "ok" and listen_status == "ok"
    payload = ReadyResponse(
        status="ready" if ready else "not_ready",
        db=db_status,
        schema_status=schema_status,
        listen=listen_status,
        spend_capped=spend_capped,
    )
    return JSONResponse(
        status_code=200 if ready else 503,
        content=payload.model_dump(by_alias=True),
    )
