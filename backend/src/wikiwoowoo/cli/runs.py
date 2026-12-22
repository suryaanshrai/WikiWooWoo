"""Shows the operator what happened in a run, from what the database keeps about it."""

from __future__ import annotations

import json
import re
import sys
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from typing import Annotated, Any

import psycopg
import typer

from wikiwoowoo.cli.common import connect_sync, get_migrate_db_url
from wikiwoowoo.core.config import load_settings
from wikiwoowoo.llm import tracing

runs_app = typer.Typer(help="See what happened in research runs.")

Conn = psycopg.Connection[dict[str, Any]]

# The lines for searches and spending are made from the ledger and the model calls.
HIDDEN_EVENTS = frozenset({"budget.updated", "search.completed", "search.failed"})
# After these events a run waits: for a slot, or for its user.
WAITS = {
    "run.queued": "queue",
    "run.interrupted": "queue",
    "clarification.answered": "queue",
    "clarification.requested": "user",
}


@runs_app.command("list")
def runs_list(
    status: Annotated[str | None, typer.Option("--status", help="Only this status.")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1)] = 20,
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """List the newest runs."""
    with connect_sync(get_migrate_db_url(db_url)) as conn:
        rows = conn.execute(
            """
            SELECT id, created_at, mode, status, end_reason, cost_usd, question,
                   extract(epoch FROM coalesce(finished_at, now()) - created_at) AS seconds
            FROM runs
            WHERE %(status)s::text IS NULL OR status = %(status)s
            ORDER BY created_at DESC
            LIMIT %(limit)s
            """,
            {"status": status, "limit": limit},
        ).fetchall()
    for r in rows:
        result = f"{r['status']} ({r['end_reason']})" if r["end_reason"] else r["status"]
        _print(
            f"{_utc(r['created_at'])}  {r['id']}  {r['mode']:<8}  {result:<38}"
            f"  {r['seconds']:>6.0f}s  ${r['cost_usd']:.4f}  {_short(r['question'], 60)}"
        )
    if not rows:
        _print("No runs found.")


@runs_app.command("show")
def runs_show(
    run_id: Annotated[str, typer.Argument(help="Run id, or a unique beginning of it.")],
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON for other tools.")] = False,
    db_url: Annotated[str | None, typer.Option("--db-url")] = None,
) -> None:
    """Show one run step by step, and where its time and money went."""
    with connect_sync(get_migrate_db_url(db_url)) as conn:
        trace = _load_trace(conn, _find_run(conn, run_id))
    if as_json:
        typer.echo(json.dumps(trace, default=str, indent=2))
        return
    for line in [
        *_header(trace),
        *_langfuse_link(trace["run"]["id"]),
        "",
        *_timeline(trace),
        "",
        *_insights(trace),
    ]:
        _print(line)


def _find_run(conn: Conn, prefix: str) -> dict[str, Any]:
    prefix = prefix.strip().lower()
    rows = []
    if re.fullmatch(r"[0-9a-f-]+", prefix):
        rows = conn.execute(
            """
            SELECT id, question, mode, status, end_reason, error, attempts, created_at,
                   finished_at, active_ms, cost_usd, searches_used, fetches_used, fetch_failures
            FROM runs WHERE id::text LIKE %s ORDER BY id LIMIT 6
            """,
            (f"{prefix}%",),
        ).fetchall()
    if len(rows) == 1:
        return rows[0]
    if rows:
        typer.echo("Several runs start with this id, type more of it:", err=True)
        for row in rows:
            typer.echo(f"  {row['id']}", err=True)
    else:
        typer.echo("Run not found.", err=True)
    raise typer.Exit(code=1)


def _load_trace(conn: Conn, run: dict[str, Any]) -> dict[str, Any]:
    def rows(sql: str) -> list[dict[str, Any]]:
        return conn.execute(sql, (run["id"],)).fetchall()

    trace: dict[str, Any] = {
        "run": run,
        "events": rows(
            "SELECT created_at, seq, type, event_key, phase, headline, payload"
            " FROM run_events WHERE run_id = %s ORDER BY seq"
        ),
        "model_calls": rows(
            """
            SELECT created_at, stage, provider, model, fallback_from, state, cost_usd, latency_ms,
                   input_tokens + cache_read_tokens + cache_write_tokens AS tokens_in,
                   output_tokens + reasoning_tokens AS tokens_out
            FROM llm_usage WHERE run_id = %s ORDER BY created_at
            """
        ),
        "wikipedia": rows(
            """
            SELECT created_at, kind, unit_key, state, reason, result,
                   extract(epoch FROM settled_at - created_at)::float AS seconds
            FROM budget_ledger WHERE run_id = %s ORDER BY created_at
            """
        ),
        "notifications": rows(
            """
            SELECT n.created_at, n.status, n.last_error, n.delivered_at,
                   e.status AS email_status, e.attempts AS email_attempts
            FROM notifications n LEFT JOIN outbound_emails e ON e.id = n.email_id
            WHERE n.run_id = %s ORDER BY n.created_at
            """
        ),
    }
    end = run["finished_at"] or datetime.now(UTC)
    trace["seconds"] = (end - run["created_at"]).total_seconds()
    trace["waited_seconds"] = _waits(trace["events"], end)
    trace["stages"] = _stages(trace)
    return trace


def _waits(events: list[dict[str, Any]], end: datetime) -> dict[str, float]:
    waits = {"queue": 0.0, "user": 0.0}
    next_times = [event["created_at"] for event in events[1:]] + [end]
    for event, until in zip(events, next_times, strict=True):
        if event["type"] in WAITS:
            waits[WAITS[event["type"]]] += (until - event["created_at"]).total_seconds()
    return waits


def _stages(trace: dict[str, Any]) -> dict[str, dict[str, float]]:
    stages: dict[str, dict[str, float]] = defaultdict(
        lambda: {"calls": 0, "seconds": 0.0, "cost_usd": 0.0}
    )
    for call in trace["model_calls"]:
        stage = stages[call["stage"]]
        stage["calls"] += 1
        stage["seconds"] += (call["latency_ms"] or 0) / 1000
        stage["cost_usd"] += float(call["cost_usd"] or 0)
    for unit in trace["wikipedia"]:
        stage = stages[f"wikipedia {unit['kind']}"]
        stage["calls"] += 1
        stage["seconds"] += unit["seconds"] or 0
    return dict(stages)


def _header(trace: dict[str, Any]) -> list[str]:
    run, waited = trace["run"], trace["waited_seconds"]
    lines = [
        f"Run       {run['id']}",
        f"Question  {_short(run['question'], 300)}",
        f"Status    {run['status']}" + (f" ({run['end_reason']})" if run["end_reason"] else ""),
        f"Mode      {run['mode']}, attempts: {run['attempts']}",
        f"Started   {_utc(run['created_at'])} UTC",
        f"Duration  {trace['seconds']:.1f}s, waited {waited['queue']:.1f}s in the queue"
        f" and {waited['user']:.1f}s for the user",
        f"Used      ${run['cost_usd']:.4f}, {run['searches_used']} searches,"
        f" {run['fetches_used']} articles, {run['fetch_failures']} failed articles",
    ]
    if run["error"]:
        lines.append(f"Error     {run['error'].get('code')}: {run['error'].get('message')}")
    return lines


def _langfuse_link(run_id: uuid.UUID) -> list[str]:
    """Nothing without the keys, or when Langfuse does not answer: the rest is still useful."""
    try:
        tracing.start(load_settings())
        url = tracing.trace_url(run_id)
    except Exception:
        return []
    return [f"Langfuse  {url}"] if url else []


def _timeline(trace: dict[str, Any]) -> list[str]:
    steps = [
        *(
            (e["created_at"], _event_text(e))
            for e in trace["events"]
            if e["type"] not in HIDDEN_EVENTS
        ),
        *((c["created_at"], _call_text(c)) for c in trace["model_calls"]),
        *((u["created_at"], _unit_text(u)) for u in trace["wikipedia"]),
        *((n["created_at"], _notification_text(n)) for n in trace["notifications"]),
    ]
    start = trace["run"]["created_at"]
    return [
        f"{(at - start).total_seconds():>+8.1f}s  {text}"
        for at, text in sorted(steps, key=lambda step: step[0])
    ]


def _event_text(event: dict[str, Any]) -> str:
    details = [
        f"{name}={_short(str(value), 80)}"
        for name, value in event["payload"].items()
        if isinstance(value, str | int | float) and name != "notification_id"
    ]
    headline = [event["headline"]] if event["headline"] else []
    return "  ".join([f"{event['type']:<24}", *headline, *details])


def _call_text(call: dict[str, Any]) -> str:
    text = f"model {call['stage']:<18}  {call['provider']}:{call['model']}"
    if call["fallback_from"]:
        text += f" (instead of {call['fallback_from']})"
    if call["state"] != "settled":
        return f"{text}  {call['state']}, no answer"
    return (
        f"{text}  {(call['latency_ms'] or 0) / 1000:.1f}s  {call['tokens_in']} tokens in,"
        f" {call['tokens_out']} out  ${call['cost_usd']:.4f}"
    )


def _unit_text(unit: dict[str, Any]) -> str:
    result = unit["result"] or {}
    text = f"wikipedia {unit['kind']:<14}  {result.get('query') or result.get('title') or ''}"
    if "candidates" in result:
        text += f"  {len(result['candidates'])} found"
    text += f"  {unit['state']}" + (f" ({unit['reason']})" if unit["reason"] else "")
    return text + (f"  {unit['seconds']:.1f}s" if unit["seconds"] is not None else "")


def _notification_text(notification: dict[str, Any]) -> str:
    text = f"{'notification':<24}  {notification['status']}"
    if notification["email_status"]:
        tries = notification["email_attempts"]
        text += f"  email {notification['email_status']} after {tries} attempts"
    if notification["delivered_at"]:
        text += f"  delivered {_utc(notification['delivered_at'])}"
    if notification["last_error"]:
        text += f"  last error: {notification['last_error']}"
    return text


def _insights(trace: dict[str, Any]) -> list[str]:
    lines = []
    working = trace["seconds"] - sum(trace["waited_seconds"].values())
    for title, key, form in (
        (
            f"Time per stage, of {working:.1f}s at work (parallel calls all count)",
            "seconds",
            "{:.1f}s",
        ),
        ("Money per stage", "cost_usd", "${:.4f}"),
    ):
        total = sum(stage[key] for stage in trace["stages"].values())
        lines.append(f"{title}: {form.format(total)}")
        ranked = sorted(trace["stages"].items(), key=lambda item: -item[1][key])
        lines += [
            f"  {name:<18}  {form.format(stage[key]):>8}  {stage[key] / total:>4.0%}"
            f"  {stage['calls']} calls"
            for name, stage in ranked
            if stage[key] > 0
        ]
    return lines


def _utc(at: datetime) -> str:
    return f"{at.astimezone(UTC):%Y-%m-%d %H:%M:%S}"


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _print(line: str) -> None:
    """Print a line; text of users and web pages must not send codes to the terminal."""
    line = "".join(ch if ch.isprintable() else " " for ch in line)
    encoding = sys.stdout.encoding or "utf-8"
    typer.echo(line.encode(encoding, "replace").decode(encoding))
