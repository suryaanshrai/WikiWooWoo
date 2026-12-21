"""Integration tests for Alembic DDL, Phase 0 tables, halfvec(1536), and migrate idempotency."""

from __future__ import annotations

import psycopg
import pytest
from pgvector import HalfVector
from typer.testing import CliRunner

from wikiwoowoo.cli.main import app
from wikiwoowoo.core.ids import new_uuid7
from wikiwoowoo.db.migrate import run_migrations
from wikiwoowoo.db.pools import DatabasePools, create_app_pool, create_checkpointer_pool

HEAD_REVISION = "0002_sources_section_index"
EXPECTED_V1_TABLES: frozenset[str] = frozenset(
    {
        "users",
        "email_verifications",
        "password_resets",
        "auth_sessions",
        "personal_tokens",
        "chats",
        "runs",
        "clarifications",
        "sub_questions",
        "run_events",
        "budget_ledger",
        "llm_usage",
        "daily_spend",
        "articles",
        "article_sources",
        "sections",
        "chunks",
        "run_articles",
        "run_evidence",
        "answers",
        "answer_claims",
        "citations",
        "topics",
        "run_topics",
        "notifications",
        "outbound_emails",
        "wiki_limiter",
        "wiki_permits",
        "rate_counters",
        "service_flags",
        "invites",
        "operator_audit",
        "worker_heartbeats",
        "checkpoint_migrations",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
    }
)


@pytest.mark.integration
def test_migrate_is_idempotent_via_cli_and_python(test_db_url: str) -> None:
    first = run_migrations(test_db_url)
    second = run_migrations(test_db_url)
    assert first.alembic_head == HEAD_REVISION
    assert second.alembic_head == HEAD_REVISION
    assert first.extensions_verified == ("citext", "vector")
    assert second.extensions_verified == ("citext", "vector")
    assert set(second.checkpointer_tables) >= {
        "checkpoint_migrations",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
    }

    runner = CliRunner()
    cli_res = runner.invoke(app, ["migrate", "--db-url", test_db_url])
    assert cli_res.exit_code == 0, cli_res.output
    assert HEAD_REVISION in cli_res.output


@pytest.mark.integration
def test_ddl_schema_phase0_halfvec_and_seeds(
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    rows = db_conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
    ).fetchall()
    actual_tables = {str(r["tablename"]) for r in rows}
    missing = EXPECTED_V1_TABLES - actual_tables
    assert not missing, f"Missing expected tables: {missing}"
    # Phase 0 requirement: omit legacy research_maps in v1
    assert "research_maps" not in actual_tables

    # Verify halfvec(1536) and HNSW halfvec_cosine_ops
    col = db_conn.execute(
        """
        SELECT format_type(a.atttypid, a.atttypmod) AS col_type
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        WHERE c.relname = 'chunks' AND a.attname = 'embedding'
        """
    ).fetchone()
    assert col is not None
    assert col["col_type"] == "halfvec(1536)"

    idx = db_conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'chunks' AND indexname = 'chunks_hnsw'"
    ).fetchone()
    assert idx is not None
    assert "hnsw" in str(idx["indexdef"]).lower()
    assert "halfvec_cosine_ops" in str(idx["indexdef"]).lower()

    # Verify seeded operational rows
    limiter = db_conn.execute("SELECT * FROM wiki_limiter WHERE id = 1").fetchone()
    assert limiter is not None
    assert float(str(limiter["refill_per_sec"])) == 2.5

    permits = db_conn.execute("SELECT count(*) AS c FROM wiki_permits").fetchone()
    assert permits is not None and permits["c"] == 3

    flags = db_conn.execute("SELECT key, value FROM service_flags").fetchall()
    flag_map = {str(r["key"]): r["value"] for r in flags}
    assert flag_map["admission_paused"] is False
    assert flag_map["spend_capped"] is False
    assert flag_map["registration_mode"] == "open"
    assert flag_map["captcha_enabled"] is True


@pytest.mark.integration
def test_invariant_i2_terminal_run_absorbing_trigger(
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    user_id = new_uuid7()
    chat_id = new_uuid7()
    run_id = new_uuid7()

    with db_conn.transaction():
        db_conn.execute(
            "INSERT INTO users (id, email, password_hash, status) VALUES (%s, %s, %s, 'active')",
            (user_id, f"i2-{user_id.hex[:8]}@example.com", "argon2-placeholder"),
        )
        db_conn.execute(
            "INSERT INTO chats (id, user_id, title) VALUES (%s, %s, 'I2 test chat')",
            (chat_id, user_id),
        )
        db_conn.execute(
            """
            INSERT INTO runs (
                id, user_id, chat_id, chat_ordinal, request_id, request_fingerprint,
                submitted_via, question, mode, preset_id, models, embedding_model,
                interactive, flow_version, status, end_reason, queue_ts, cost_cap_usd
            ) VALUES (
                %s, %s, %s, 1, 'req-i2', %s,
                'session', 'What is Mercury?', 'fast', 'p1', '{}'::jsonb,
                'openai:text-embedding-3-small', true, 1, 'completed', 'answered',
                now(), 0.50
            )
            """,
            (run_id, user_id, chat_id, b"\x01" * 32),
        )

    with pytest.raises(psycopg.errors.RaiseException, match="Invariant I2"):
        with db_conn.transaction():
            db_conn.execute(
                "UPDATE runs SET status = 'running', lease_owner = 'w1', "
                "lease_expires_at = now() + interval '60 seconds' WHERE id = %s",
                (run_id,),
            )


@pytest.mark.integration
async def test_database_pools_and_halfvec_roundtrip(test_db_url: str) -> None:
    pools = DatabasePools(
        app_pool=create_app_pool(test_db_url, max_size=3, min_size=1),
        cp_pool=create_checkpointer_pool(test_db_url, max_size=3, min_size=1),
    )
    await pools.open()
    try:
        assert await pools.ping() is True
        async with pools.app_pool.connection() as conn:
            cur = await conn.execute("SELECT %s::halfvec(3) AS v", ([0.1, 0.2, 0.3],))
            row = await cur.fetchone()
            assert row is not None
            assert isinstance(row["v"], HalfVector)
            assert row["v"].to_list() == pytest.approx([0.1, 0.2, 0.3], abs=1e-3)
    finally:
        await pools.close()


@pytest.mark.integration
def test_operator_cli_c6_commands_and_audit(
    test_db_url: str,
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    runner = CliRunner()
    assert runner.invoke(app, ["db", "stats", "--db-url", test_db_url]).exit_code == 0
    assert (
        runner.invoke(
            app, ["flags", "set", "registration_mode", "invite_only", "--db-url", test_db_url]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app, ["flags", "set", "registration_mode", "open", "--db-url", test_db_url]
        ).exit_code
        == 0
    )
    inv = runner.invoke(app, ["invites", "create", "--uses", "5", "--db-url", test_db_url])
    assert inv.exit_code == 0
    assert "wki_" in inv.output
    assert (
        runner.invoke(app, ["outbox", "stats", "--db-url", test_db_url]).exit_code == 0
    )
    assert (
        runner.invoke(app, ["spend-cap", "status", "--db-url", test_db_url]).exit_code == 0
    )
    assert (
        runner.invoke(app, ["audit", "note", "M0 verification", "--db-url", test_db_url]).exit_code
        == 0
    )

    audit_row = db_conn.execute(
        "SELECT count(*) AS c FROM operator_audit WHERE command = 'audit note'"
    ).fetchone()
    assert audit_row is not None and int(str(audit_row["c"])) >= 1
