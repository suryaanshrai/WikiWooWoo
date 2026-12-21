"""Main Typer entrypoint for the ``wikiwoowoo`` CLI."""

from __future__ import annotations

import importlib
import sys
import time
from pathlib import Path
from typing import Annotated, Literal

import httpx
import typer

from wikiwoowoo.cli.admin import (
    alert_app,
    audit_app,
    flags_app,
    invites_app,
    outbox_app,
    report_app,
    spend_cap_app,
    users_app,
)
from wikiwoowoo.cli.collection import article_app, collection_app, db_app
from wikiwoowoo.cli.common import get_migrate_db_url
from wikiwoowoo.core.config import load_settings
from wikiwoowoo.core.errors import ConfigError
from wikiwoowoo.db.migrate import run_migrations
from wikiwoowoo.db.pools import configure_windows_event_loop

app = typer.Typer(
    name="wikiwoowoo",
    no_args_is_help=True,
    help="WikiWooWoo live Wikipedia research agent CLI.",
)

app.add_typer(collection_app, name="collection")
app.add_typer(article_app, name="article")
app.add_typer(db_app, name="db")
app.add_typer(users_app, name="users")
app.add_typer(spend_cap_app, name="spend-cap")
app.add_typer(report_app, name="report")
app.add_typer(flags_app, name="flags")
app.add_typer(invites_app, name="invites")
app.add_typer(outbox_app, name="outbox")
app.add_typer(alert_app, name="alert")
app.add_typer(audit_app, name="audit")

health_app = typer.Typer(help="Container health probes (no curl needed).")
config_app = typer.Typer(help="Configuration and secret validation.")
selftest_app = typer.Typer(help="Reverse-proxy SSE streaming diagnostics (D-64).")
app.add_typer(health_app, name="health")
app.add_typer(config_app, name="config")
app.add_typer(selftest_app, name="selftest")


@app.command("api")
def run_api(
    host: Annotated[str, typer.Option("--host")] = "0.0.0.0",  # noqa: S104
    port: Annotated[int, typer.Option("--port")] = 8080,
    reload: Annotated[bool, typer.Option("--reload")] = False,
) -> None:
    """Start the FastAPI + EventHub server (implemented in M1+)."""
    configure_windows_event_loop()
    settings = load_settings()
    settings.validate_for_role("api")
    try:
        importlib.import_module("wikiwoowoo.api.app")
    except ModuleNotFoundError as exc:
        typer.echo(
            "API server module (wikiwoowoo.api.app) is not implemented yet (scheduled for M1).",
            err=True,
        )
        raise typer.Exit(code=1) from exc

    import uvicorn

    uvicorn.run(
        "wikiwoowoo.api.app:create_app",
        factory=True,
        host=host,
        port=port,
        reload=reload,
        # uvicorn's "auto" loop picks ProactorEventLoop on Windows, which psycopg async rejects.
        loop="none" if sys.platform == "win32" else "auto",
        proxy_headers=True,
        forwarded_allow_ips=settings.FORWARDED_ALLOW_IPS,
        # Open event streams never end on their own, so uvicorn would wait until it is killed.
        timeout_graceful_shutdown=20,
    )


@app.command("worker")
def run_worker() -> None:
    """Start the background worker + maintenance leader (implemented in M4+)."""
    configure_windows_event_loop()
    settings = load_settings()
    settings.validate_for_role("worker")
    try:
        worker_mod = importlib.import_module("wikiwoowoo.worker.main")
    except ModuleNotFoundError as exc:
        typer.echo(
            "Worker module (wikiwoowoo.worker.main) is not implemented yet (scheduled for M4).",
            err=True,
        )
        raise typer.Exit(code=1) from exc
    worker_mod.main()


@app.command("migrate")
def migrate_cmd(
    db_url: Annotated[
        str | None, typer.Option("--db-url", help="Override db_migrate_url.")
    ] = None,
) -> None:
    """Apply Alembic DDL head, verify extensions, and run PostgresSaver.setup()."""
    url = get_migrate_db_url(db_url)
    result = run_migrations(url)
    typer.echo(
        f"Migrations complete: alembic_head={result.alembic_head}, "
        f"extensions={list(result.extensions_verified)}, "
        f"checkpoint_tables={list(result.checkpointer_tables)}"
    )


@health_app.command("api")
def health_api(
    url: Annotated[str, typer.Option("--url")] = "http://127.0.0.1:8080/readyz",
) -> None:
    """Probe the local API /readyz endpoint (exit 0 on 200, 1 otherwise)."""
    try:
        resp = httpx.get(url, timeout=5.0)
        if resp.status_code == 200:
            typer.echo("ok")
            return
        typer.echo(f"unhealthy: HTTP {resp.status_code}", err=True)
    except Exception as exc:
        typer.echo(f"unhealthy: {exc}", err=True)
    raise typer.Exit(code=1)


@health_app.command("worker")
def health_worker(
    heartbeat_path: Annotated[Path, typer.Option("--heartbeat-path")] = Path(
        "/tmp/heartbeat"  # noqa: S108
    ),
    max_age_seconds: Annotated[int, typer.Option("--max-age")] = 45,
) -> None:
    """Verify worker heartbeat file mtime is fresher than 45 seconds."""
    if not heartbeat_path.exists():
        typer.echo(f"unhealthy: missing heartbeat file {heartbeat_path}", err=True)
        raise typer.Exit(code=1)
    age = time.time() - heartbeat_path.stat().st_mtime
    if age > max_age_seconds:
        typer.echo(f"unhealthy: heartbeat stale ({age:.1f}s > {max_age_seconds}s)", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"ok ({age:.1f}s)")


@config_app.command("check")
def config_check(
    role: Annotated[
        Literal["api", "worker", "migrate", "cli"], typer.Option("--role")
    ] = "api",
    env_file: Annotated[Path | None, typer.Option("--env-file")] = None,
    secrets_dir: Annotated[Path | None, typer.Option("--secrets-dir")] = None,
) -> None:
    """Validate app.env, WK_SECRETS_DIR, and config files without starting servers."""
    try:
        settings = load_settings(env_file=env_file, secrets_dir=secrets_dir)
        warnings = settings.validate_for_role(role, check_llm_yaml=True)
    except ConfigError as exc:
        typer.echo(f"Config check FAILED: {exc.message}", err=True)
        raise typer.Exit(code=1) from exc
    for warn in warnings:
        typer.echo(f"WARNING: {warn}", err=True)
    typer.echo(f"Config check OK for role={role}: {settings}")


@selftest_app.command("stream")
def selftest_stream(
    long: Annotated[bool, typer.Option("--long", help="Run extended keepalive check.")] = False,
) -> None:
    """Run the proxy streaming self-test on demand (implemented in M4)."""
    try:
        selftest_mod = importlib.import_module("wikiwoowoo.api.selftest")
    except ModuleNotFoundError as exc:
        typer.echo(
            "Streaming self-test (wikiwoowoo.api.selftest) is not implemented yet "
            "(scheduled for M4).",
            err=True,
        )
        raise typer.Exit(code=1) from exc
    selftest_mod.run_cli_selftest(long=long)
