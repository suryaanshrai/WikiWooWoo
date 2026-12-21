"""Collection management and DB stats CLI commands (FR-13, D-26, D-70)."""

from __future__ import annotations

import json
import time
from typing import Annotated, Any

import typer

from wikiwoowoo.cli.common import connect_sync, get_migrate_db_url, record_audit
from wikiwoowoo.core.ids import new_uuid7

collection_app = typer.Typer(help="Shared collection operations (reset).")
article_app = typer.Typer(help="Single-article collection remedies.")
db_app = typer.Typer(help="Database statistics and diagnostics.")


@collection_app.command("reset")
def collection_reset(
    wait: Annotated[
        int, typer.Option("--wait", min=0, help="Seconds to wait for running runs to finish.")
    ] = 0,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Mark running runs failed/collection_reset instead of refusing.",
        ),
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", help="Confirm destructive truncation of collection tables.")
    ] = False,
    db_url: Annotated[
        str | None, typer.Option("--db-url", help="Override db_migrate_url.")
    ] = None,
) -> None:
    """Pause admission, truncate shared collection tables, and resume admission (FR-13, D-26)."""
    if not yes:
        typer.confirm(
            "This will truncate chunks, sections, article_sources, and articles "
            "(run history and citations remain intact). Continue?",
            abort=True,
        )

    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        # 1. Record audit intent + 2. Pause admission
        with conn.transaction():
            record_audit(
                conn,
                command="collection reset",
                args={"wait": wait, "force": force, "yes": yes},
                result={"phase": "started"},
            )
            conn.execute(
                """
                INSERT INTO service_flags (key, value, updated_at)
                VALUES ('admission_paused', %s::jsonb, now())
                ON CONFLICT (key) DO UPDATE
                    SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at
                """,
                (json.dumps({"paused": True, "reason": "collection_reset"}),),
            )

        # 3. Check running runs (with optional --wait polling)
        deadline = time.monotonic() + wait
        while True:
            with conn.transaction():
                cur = conn.execute(
                    "SELECT id, user_id, mode, started_at FROM runs "
                    "WHERE status = 'running' ORDER BY started_at"
                )
                running_rows = cur.fetchall()
            if not running_rows or force or time.monotonic() >= deadline:
                break
            time.sleep(min(1.0, max(0.1, deadline - time.monotonic())))

        if running_rows and not force:
            # Restore admission_paused and refuse
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE service_flags
                    SET value = 'false'::jsonb, updated_at = now()
                    WHERE key = 'admission_paused'
                    """
                )
                record_audit(
                    conn,
                    command="collection reset",
                    args={"wait": wait, "force": force},
                    result={
                        "status": "refused_active_runs",
                        "active_run_ids": [str(r["id"]) for r in running_rows],
                    },
                )
            run_ids = ", ".join(str(r["id"]) for r in running_rows)
            typer.echo(
                f"Refused: {len(running_rows)} active running run(s) ({run_ids}). "
                "Re-run with --wait or --force.",
                err=True,
            )
            raise typer.Exit(code=1)

        # 4 & 5. Force-fail running runs if requested, count before, truncate, resume admission
        with conn.transaction():
            forced_ids: list[str] = []
            if running_rows and force:
                for row in running_rows:
                    run_id = row["id"]
                    user_id = row["user_id"]
                    forced_ids.append(str(run_id))
                    conn.execute(
                        """
                        UPDATE runs
                        SET status = 'failed',
                            end_reason = 'collection_reset',
                            finished_at = now(),
                            lease_owner = NULL,
                            lease_expires_at = NULL,
                            last_event_seq = last_event_seq + 1
                        WHERE id = %s AND status = 'running'
                        """,
                        (run_id,),
                    )
                    conn.execute(
                        """
                        INSERT INTO run_events
                            (run_id, seq, event_key, type, visibility, phase, headline, payload)
                        SELECT id, last_event_seq, 'run:failed:collection_reset', 'run.failed',
                               'headline', 'finalizing', 'Run stopped by operator collection reset',
                               '{"end_reason": "collection_reset"}'::jsonb
                        FROM runs
                        WHERE id = %s
                        ON CONFLICT (run_id, event_key) DO NOTHING
                        """,
                        (run_id,),
                    )
                    conn.execute(
                        """
                        INSERT INTO notifications
                            (id, run_id, user_id, status, browser_deadline_at)
                        VALUES (%s, %s, %s, 'pending_browser', now() + interval '30 seconds')
                        ON CONFLICT (run_id) DO NOTHING
                        """,
                        (new_uuid7(), run_id, user_id),
                    )
                    conn.execute("SELECT pg_notify('wk_events', %s)", (f"{run_id}:{user_id}",))

            before_counts = _fetch_collection_counts(conn)
            conn.execute("TRUNCATE TABLE chunks, sections, article_sources, articles")
            after_counts = _fetch_collection_counts(conn)

            conn.execute(
                """
                UPDATE service_flags
                SET value = 'false'::jsonb, updated_at = now()
                WHERE key = 'admission_paused'
                """
            )
            conn.execute("SELECT pg_notify('wk_queue', 'collection_reset')")

            record_audit(
                conn,
                command="collection reset",
                args={"wait": wait, "force": force, "yes": yes},
                result={
                    "status": "completed",
                    "forced_run_ids": forced_ids,
                    "before": before_counts,
                    "after": after_counts,
                },
            )

    typer.echo(
        f"Collection reset complete. Before={before_counts}, After={after_counts}, "
        f"ForcedRuns={len(forced_ids)}"
    )


def _fetch_collection_counts(conn: Any) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in ("articles", "article_sources", "sections", "chunks"):
        row = conn.execute(f"SELECT count(*) AS c FROM {table}").fetchone()  # noqa: S608
        counts[table] = int(row["c"]) if row else 0
    return counts


@article_app.command("purge")
def article_purge(
    page_id: Annotated[int, typer.Argument(help="Wikipedia page_id to purge.")],
    yes: Annotated[bool, typer.Option("--yes", help="Confirm purging this article.")] = False,
    db_url: Annotated[
        str | None, typer.Option("--db-url", help="Override db_migrate_url.")
    ] = None,
) -> None:
    """Purge a single article from the shared collection while keeping a slim tombstone (D-70)."""
    if not yes:
        typer.confirm(f"Purge article page_id={page_id} from collection?", abort=True)

    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        with conn.transaction():
            active = conn.execute(
                """
                SELECT r.id
                FROM run_articles ra
                JOIN runs r ON r.id = ra.run_id
                WHERE ra.page_id = %s
                  AND r.status IN ('running', 'awaiting_clarification')
                LIMIT 1
                """,
                (page_id,),
            ).fetchone()
            if active is not None:
                record_audit(
                    conn,
                    command="article purge",
                    args={"page_id": page_id},
                    result={"status": "refused_active_run", "run_id": str(active["id"])},
                )
                typer.echo(
                    f"Refused: article {page_id} is referenced by active run {active['id']}.",
                    err=True,
                )
                raise typer.Exit(code=1)

            conn.execute("DELETE FROM chunks WHERE page_id = %s", (page_id,))
            conn.execute("DELETE FROM sections WHERE page_id = %s", (page_id,))
            conn.execute("DELETE FROM article_sources WHERE page_id = %s", (page_id,))
            updated = conn.execute(
                """
                UPDATE articles
                SET status = 'purged',
                    purged_at = now(),
                    chunk_count = 0,
                    expires_at = NULL
                WHERE page_id = %s
                RETURNING page_id
                """,
                (page_id,),
            ).fetchone()
            record_audit(
                conn,
                command="article purge",
                args={"page_id": page_id},
                result={"status": "purged" if updated else "not_found"},
            )
    if updated is None:
        typer.echo(f"Article page_id={page_id} not found.", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"Purged article page_id={page_id}.")


@db_app.command("stats")
def db_stats(
    db_url: Annotated[
        str | None, typer.Option("--db-url", help="Override db_migrate_url.")
    ] = None,
) -> None:
    """Print table sizes, live/expired chunk counts, HNSW bytes/chunk, and connections."""
    url = get_migrate_db_url(db_url)
    with connect_sync(url) as conn:
        chunk_row = conn.execute(
            """
            SELECT
                count(*) AS total_chunks,
                count(*) FILTER (WHERE expires_at > now()) AS live_chunks,
                count(*) FILTER (WHERE expires_at <= now()) AS expired_chunks,
                coalesce(pg_relation_size('chunks_hnsw'), 0) AS hnsw_bytes
            FROM chunks
            """
        ).fetchone()
        conn_row = conn.execute(
            "SELECT count(*) AS connections FROM pg_stat_activity "
            "WHERE datname = current_database()"
        ).fetchone()
        table_rows = conn.execute(
            """
            SELECT relname AS table_name,
                   pg_total_relation_size(relid) AS total_bytes
            FROM pg_catalog.pg_statio_user_tables
            ORDER BY total_bytes DESC
            LIMIT 10
            """
        ).fetchall()

    total_chunks = int(chunk_row["total_chunks"]) if chunk_row else 0
    live_chunks = int(chunk_row["live_chunks"]) if chunk_row else 0
    expired_chunks = int(chunk_row["expired_chunks"]) if chunk_row else 0
    hnsw_bytes = int(chunk_row["hnsw_bytes"]) if chunk_row else 0
    bytes_per_chunk = (hnsw_bytes / live_chunks) if live_chunks > 0 else 0.0
    conns = int(conn_row["connections"]) if conn_row else 0

    typer.echo(
        f"Chunks: total={total_chunks} live={live_chunks} expired={expired_chunks} "
        f"hnsw_bytes={hnsw_bytes} hnsw_bytes_per_live_chunk={bytes_per_chunk:.1f}"
    )
    typer.echo(f"Active database connections: {conns}")
    for row in table_rows:
        typer.echo(f"  {row['table_name']}: {row['total_bytes']} bytes")
