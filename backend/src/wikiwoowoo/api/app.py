"""FastAPI application factory with lifespan-owned Postgres pools (M1)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from wikiwoowoo.api import selftest
from wikiwoowoo.api.deps import AppState
from wikiwoowoo.api.errors import register_exception_handlers
from wikiwoowoo.api.middleware import SecurityAndObservabilityMiddleware
from wikiwoowoo.api.routes import (
    auth,
    chats,
    health,
    me,
    notifications,
    runs,
    streams,
)
from wikiwoowoo.api.routes import config as config_routes
from wikiwoowoo.api.sse import EventHub
from wikiwoowoo.auth.tokens import JWTManager, RevocationCache
from wikiwoowoo.auth.turnstile import TurnstileVerifier
from wikiwoowoo.core.config import Settings, load_settings
from wikiwoowoo.core.logging import configure_logging
from wikiwoowoo.db.pools import DatabasePools, create_app_pool
from wikiwoowoo.db.repos.limits import TokenBucketLimiter


def _resolve_alembic_head() -> str | None:
    """Read the expected Alembic head revision from backend/migrations."""
    backend_dir = Path(__file__).resolve().parents[3]
    ini_path = backend_dir / "alembic.ini"
    if not ini_path.exists():
        return None
    cfg = AlembicConfig(str(ini_path))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    script = ScriptDirectory.from_config(cfg)
    return script.get_current_head()


def _mount_spa(app: FastAPI) -> None:
    """Serve the built SPA from STATIC_DIR (default /app/static) with index.html fallback."""
    static = Path(os.environ.get("WK_STATIC_DIR", "/app/static"))
    index = static / "index.html"
    if not index.is_file():
        return
    root = static.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> FileResponse:
        if path.startswith(("v1/", "metrics")) or path in ("v1", "openapi.json"):
            raise HTTPException(status_code=404)
        candidate = (root / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(root):
            return FileResponse(candidate)
        return FileResponse(index)


def create_app(
    settings: Settings | None = None,
    *,
    turnstile_client: httpx.AsyncClient | None = None,
    listen_health_check: Callable[[], bool] | None = None,
) -> FastAPI:
    """Build and configure the FastAPI application."""
    cfg = settings if settings is not None else load_settings()
    configure_logging()

    jwt_key = (
        cfg.secrets.jwt_signing_key.get_secret_value()
        if cfg.secrets.jwt_signing_key is not None
        else "dev-insecure-placeholder-key-override-in-prod"
    )
    turnstile_secret = (
        cfg.secrets.turnstile_secret_key.get_secret_value()
        if cfg.secrets.turnstile_secret_key is not None
        else None
    )
    db_url = cfg.secrets.db_app_url.get_secret_value() if cfg.secrets.db_app_url is not None else ""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app_pool = create_app_pool(db_url, max_size=cfg.DB_API_POOL_MAX, name="wk-api-app")
        pools = DatabasePools(app_pool=app_pool)
        await pools.open()

        event_hub = EventHub(db_url, process_label="api")
        event_hub.start()
        if listen_health_check is None:
            await event_hub.wait_ready(wait_seconds=2.0)

        owned_client = turnstile_client is None
        http_client = turnstile_client or httpx.AsyncClient(timeout=5.0)
        app.state.wk = AppState(
            settings=cfg,
            pools=pools,
            jwt_manager=JWTManager(jwt_key),
            revocation_cache=RevocationCache(),
            turnstile=TurnstileVerifier(
                secret_key=turnstile_secret,
                env_enabled=cfg.CAPTCHA_ENABLED,
                http_client=http_client,
            ),
            read_limiter=TokenBucketLimiter(capacity=120, window_seconds=60),
            expected_alembic_head=_resolve_alembic_head(),
            listen_health_check=(
                listen_health_check
                if listen_health_check is not None
                else event_hub.is_listen_connected
            ),
            event_hub=event_hub,
        )
        try:
            yield
        finally:
            await event_hub.stop()
            if owned_client:
                await http_client.aclose()
            await pools.close()

    app = FastAPI(
        title="WikiWooWoo API",
        version="0.1.0",
        docs_url="/v1/docs",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.add_middleware(SecurityAndObservabilityMiddleware)
    register_exception_handlers(app)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(me.router)
    app.include_router(chats.router)
    app.include_router(runs.router)
    app.include_router(notifications.router)
    app.include_router(streams.router)
    app.include_router(selftest.router)
    app.include_router(config_routes.router)
    _mount_spa(app)
    return app
