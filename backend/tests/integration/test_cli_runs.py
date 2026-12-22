"""``runs list`` and ``runs show``: what an operator reads about research runs."""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from tests.integration.helpers import Env
from wikiwoowoo.cli.main import app as cli_app
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.repos import llm_costs, run_endings, tool_budget
from wikiwoowoo.llm import tracing
from wikiwoowoo.llm.usage import TokenUsage

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def no_langfuse_keys(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    # Otherwise the command reads the real setup of this machine and may call Langfuse.
    monkeypatch.setattr("wikiwoowoo.cli.runs.load_settings", lambda: env.settings)


async def _cli(env: Env, *args: str) -> Result:
    return await asyncio.to_thread(
        CliRunner().invoke, cli_app, ["runs", *args, "--db-url", env.db_url]
    )


async def _lines(env: Env, *args: str) -> list[str]:
    """The output line by line, without the spaces that only align the columns."""
    result = await _cli(env, *args)
    assert result.exit_code == 0, result.output
    return [" ".join(line.split()) for line in result.output.splitlines()]


async def _model_call(
    env: Env, run: uuid.UUID, stage: str, usd: str | None, *, model: str, instead_of: str = ""
) -> None:
    """One model call; without a price it got no answer."""
    async with env.pool.connection() as conn:
        await llm_costs.reserve_llm_cost(
            conn,
            run_id=run,
            call_key=f"{stage}:{model}",
            stage=stage,
            provider="openai",
            model=model,
            reserved_usd=Decimal("0.05"),
            fallback_from=instead_of or None,
        )
        if usd is None:
            await llm_costs.abandon_llm_cost(conn, run_id=run, call_key=f"{stage}:{model}")
            return
        await llm_costs.settle_llm_cost(
            conn,
            run_id=run,
            call_key=f"{stage}:{model}",
            actual_usd=Decimal(usd),
            tokens=TokenUsage(input_tokens=900, cache_read_tokens=100, output_tokens=50),
            pricing_version="v1",
            latency_ms=2000,
        )


async def _answered_run(env: Env) -> uuid.UUID:
    """A run of one minute: 5 s in the queue, one search, two articles, a model that failed."""
    ctx, _ = await env.user("answered")
    run = await env.run(ctx)
    async with env.pool.connection() as conn:
        await tool_budget.reserve_search(conn, run_id=run, unit_key="s1")
        await tool_budget.settle_unit(
            conn,
            run_id=run,
            kind="search",
            unit_key="s1",
            succeeded=True,
            result={"query": "mars planet", "candidates": [{}, {}]},
        )
        for page_id, title, reason in ((1, "Mars", None), (2, "Phobos", "http_error")):
            await tool_budget.reserve_fetch(conn, run_id=run, page_id=page_id)
            await tool_budget.settle_fetch(
                conn,
                run_id=run,
                page_id=page_id,
                succeeded=reason is None,
                result={"title": title},
                reason=reason,
            )
    await _model_call(env, run, "analyze", "0.01", model="small")
    await _model_call(env, run, "write", None, model="big")
    await _model_call(env, run, "write", "0.03", model="medium", instead_of="openai:big")
    assert await env.complete(run)

    email = new_uuid7()
    await env.execute(
        """
        INSERT INTO outbound_emails (id, user_id, kind, to_address, subject, body_text,
                                     status, attempts)
        VALUES (%s, %s, 'run_finished', 'answered@example.com', 's', 'b', 'sent', 2)
        """,
        email,
        ctx.user_id,
    )
    # Fixed times, because the report is about when things happened and how long they took.
    begin = datetime(2026, 3, 1, 12, tzinfo=UTC)
    await env.execute(
        "UPDATE runs SET created_at = %s, finished_at = %s WHERE id = %s",
        begin,
        begin + timedelta(seconds=60),
        run,
    )
    await env.execute(
        """
        UPDATE run_events SET created_at = %s + CASE type
            WHEN 'run.queued' THEN interval '0' WHEN 'run.started' THEN interval '5 s'
            ELSE interval '60 s' END
        WHERE run_id = %s
        """,
        begin,
        run,
    )
    await env.execute(
        """
        UPDATE llm_usage SET created_at = %s + CASE model
            WHEN 'small' THEN interval '6 s' WHEN 'big' THEN interval '20 s'
            ELSE interval '30 s' END
        WHERE run_id = %s
        """,
        begin,
        run,
    )
    await env.execute(
        "UPDATE budget_ledger SET created_at = %s, settled_at = %s WHERE run_id = %s",
        begin + timedelta(seconds=10),
        begin + timedelta(seconds=11),
        run,
    )
    await env.execute(
        """
        UPDATE notifications SET created_at = %s, delivered_at = %s,
            status = 'delivered_email', email_id = %s
        WHERE run_id = %s
        """,
        begin + timedelta(seconds=60),
        begin + timedelta(seconds=95),
        email,
        run,
    )
    return run


async def _failed_run(env: Env) -> uuid.UUID:
    ctx, _ = await env.user("failed")
    run = await env.run(ctx)
    async with env.pool.connection() as conn:
        assert await run_endings.fail_run(
            conn,
            run_id=run,
            end_reason="provider_unavailable",
            error_payload={"code": "provider_unavailable", "message": "No model answered."},
        )
    return run


async def _waiting_run(env: Env) -> uuid.UUID:
    ctx, _ = await env.user("waiting")
    run = await env.run(ctx)
    await env.ask(run)
    return run


async def test_show_tells_what_a_run_did_and_where_time_and_money_went(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _answered_run(env)
    monkeypatch.setattr(tracing, "trace_url", lambda run_id: f"https://langfuse.test/{run_id}")
    lines = await _lines(env, "show", str(run))

    assert lines[: lines.index("")] == [
        f"Run {run}",
        "Question What is Mars?",
        "Status completed (answered)",
        "Mode fast, attempts: 1",
        "Started 2026-03-01 12:00:00 UTC",
        "Duration 60.0s, waited 5.0s in the queue and 0.0s for the user",
        "Used $0.0400, 1 searches, 1 articles, 1 failed articles",
        f"Langfuse https://langfuse.test/{run}",
    ]
    steps = lines[lines.index("") + 1 :]
    steps, insights = steps[: steps.index("")], steps[steps.index("") + 1 :]
    assert steps[0].startswith("+0.0s run.queued")
    assert steps[1].startswith("+5.0s run.started")
    assert steps[2] == "+6.0s model analyze openai:small 2.0s 1000 tokens in, 50 out $0.0100"
    assert sorted(steps[3:6]) == [
        "+10.0s wikipedia fetch Mars succeeded 1.0s",
        "+10.0s wikipedia fetch Phobos failed (http_error) 1.0s",
        "+10.0s wikipedia search mars planet 2 found succeeded 1.0s",
    ]
    assert steps[6:8] == [
        "+20.0s model write openai:big abandoned, no answer",
        "+30.0s model write openai:medium (instead of openai:big)"
        " 2.0s 1000 tokens in, 50 out $0.0300",
    ]
    assert steps[-1] == (
        "+60.0s notification delivered_email email sent after 2 attempts"
        " delivered 2026-03-01 12:01:35"
    )
    assert insights == [
        "Time per stage, of 55.0s at work (parallel calls all count): 7.0s",
        "analyze 2.0s 29% 1 calls",
        "write 2.0s 29% 2 calls",
        "wikipedia fetch 2.0s 29% 2 calls",
        "wikipedia search 1.0s 14% 1 calls",
        "Money per stage: $0.0400",
        "write $0.0300 75% 2 calls",
        "analyze $0.0100 25% 1 calls",
    ]


async def test_show_explains_a_failure_even_when_langfuse_does_not_answer(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _failed_run(env)
    await env.execute("UPDATE runs SET question = %s WHERE id = %s", "Is \x1b[31mMars red?", run)

    def unreachable(_run_id: uuid.UUID) -> str:
        raise ConnectionError("langfuse is down")

    monkeypatch.setattr(tracing, "trace_url", unreachable)
    result = await _cli(env, "show", str(run))
    assert result.exit_code == 0, result.output
    assert "failed (provider_unavailable)" in result.output
    assert "provider_unavailable: No model answered." in result.output
    assert "Langfuse" not in result.output
    assert "\x1b" not in result.output, "a question must not send codes to the terminal"


async def test_show_as_json_counts_the_time_a_run_waits_for_its_user(env: Env) -> None:
    run = await _waiting_run(env)
    await env.execute(
        "UPDATE runs SET created_at = now() - interval '10 minutes' WHERE id = %s", run
    )
    await env.execute(
        "UPDATE run_events SET created_at = now() - interval '10 minutes' WHERE run_id = %s", run
    )
    result = await _cli(env, "show", str(run), "--json")
    assert result.exit_code == 0, result.output
    trace: dict[str, Any] = json.loads(result.output)
    assert (trace["run"]["id"], trace["run"]["status"]) == (str(run), "awaiting_clarification")
    assert [event["type"] for event in trace["events"]] == [
        "run.queued",
        "run.started",
        "clarification.requested",
    ]
    assert trace["waited_seconds"] == {"queue": 0, "user": pytest.approx(600, abs=30)}


async def test_show_finds_a_run_by_the_beginning_of_its_id(env: Env) -> None:
    first, second = str(await _failed_run(env)), str(await _waiting_run(env))
    shared = os.path.commonprefix([first, second])

    lines = await _lines(env, "show", first[: len(shared) + 1].upper())
    assert lines[0] == f"Run {first}"

    ambiguous = await _cli(env, "show", shared)
    assert ambiguous.exit_code == 1
    assert "Several runs start with this id" in ambiguous.stderr
    assert first in ambiguous.stderr
    assert second in ambiguous.stderr

    for unknown in (str(uuid.uuid4()), "%"):
        missing = await _cli(env, "show", unknown)
        assert (missing.exit_code, missing.stderr) == (1, "Run not found.\n")


async def test_list_shows_the_newest_runs_and_filters_them(env: Env) -> None:
    assert await _lines(env, "list") == ["No runs found."]
    answered, failed, waiting = (
        await _answered_run(env),
        await _failed_run(env),
        await _waiting_run(env),
    )

    lines = await _lines(env, "list")
    assert [line.split()[2] for line in lines] == [str(waiting), str(failed), str(answered)]
    assert re.search(r"fast awaiting_clarification \d+s \$0\.0000 What is Mars\?$", lines[0])
    assert "failed (provider_unavailable)" in lines[1]
    assert lines[2] == (
        f"2026-03-01 12:00:00 {answered} fast completed (answered) 60s $0.0400 What is Mars?"
    )

    assert await _lines(env, "list", "--limit", "1") == [lines[0]]
    only_failed = await _lines(env, "list", "--status", "failed")
    assert [line.split()[2] for line in only_failed] == [str(failed)]
