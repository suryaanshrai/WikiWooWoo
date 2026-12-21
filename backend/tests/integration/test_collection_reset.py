"""Integration tests for wikiwoowoo collection reset (FR-13, D-26) and history survival."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from typer.testing import CliRunner

from wikiwoowoo.cli.main import app
from wikiwoowoo.core.ids import new_uuid7


def _seed_collection_and_run_history(
    conn: psycopg.Connection[dict[str, object]],
    *,
    include_running_run: bool,
) -> dict[str, object]:
    user_id = new_uuid7()
    chat_id = new_uuid7()
    completed_run_id = new_uuid7()
    running_run_id = new_uuid7() if include_running_run else None
    topic_id = new_uuid7()
    page_id = 19987  # e.g. Mercury

    with conn.transaction():
        conn.execute(
            "INSERT INTO users (id, email, password_hash, status) VALUES (%s, %s, %s, 'active')",
            (user_id, f"reset-{user_id.hex[:8]}@example.com", "argon2-placeholder"),
        )
        conn.execute(
            "INSERT INTO chats (id, user_id, title) VALUES (%s, %s, 'Mercury research')",
            (chat_id, user_id),
        )
        conn.execute(
            """
            INSERT INTO runs (
                id, user_id, chat_id, chat_ordinal, request_id, request_fingerprint,
                submitted_via, question, mode, preset_id, models, embedding_model,
                interactive, flow_version, status, end_reason, queue_ts, finished_at, cost_cap_usd
            ) VALUES (
                %s, %s, %s, 1, 'req-done', %s,
                'session', 'Tell me about Mercury', 'fast', 'p1', '{}'::jsonb,
                'openai:text-embedding-3-small', true, 1, 'completed', 'answered',
                now(), now(), 0.50
            )
            """,
            (completed_run_id, user_id, chat_id, b"\x02" * 32),
        )
        if running_run_id is not None:
            conn.execute(
                """
                INSERT INTO runs (
                    id, user_id, chat_id, chat_ordinal, request_id, request_fingerprint,
                    submitted_via, question, mode, preset_id, models, embedding_model,
                    interactive, flow_version, status, phase, queue_ts, started_at,
                    lease_owner, lease_expires_at, cost_cap_usd
                ) VALUES (
                    %s, %s, %s, 2, 'req-active', %s,
                    'session', 'Tell me about Venus', 'fast', 'p1', '{}'::jsonb,
                    'openai:text-embedding-3-small', true, 1, 'running', 'reading',
                    now(), now(), 'worker-1', now() + interval '60 seconds', 0.50
                )
                """,
                (running_run_id, user_id, chat_id, b"\x03" * 32),
            )

        # Shared collection rows
        conn.execute(
            """
            INSERT INTO articles (
                page_id, title, canonical_url, rev_id, status, chunk_count,
                ingested_at, expires_at
            ) VALUES (
                %s, 'Mercury (planet)', 'https://en.wikipedia.org/wiki/Mercury_(planet)',
                123456, 'ready', 1, now(), now() + interval '7 days'
            )
            """,
            (page_id,),
        )
        conn.execute(
            """
            INSERT INTO article_sources (page_id, rev_id, raw_html_gz, raw_bytes, fetched_at)
            VALUES (%s, 123456, %s, 12, now())
            """,
            (page_id, b"\x1f\x8b\x08\x00"),
        )
        sec_row = conn.execute(
            """
            INSERT INTO sections (page_id, rev_id, ordinal, path, anchor, anchor_verified, level)
            VALUES (%s, 123456, 1, ARRAY['Mercury (planet)', 'Orbit'], 'Orbit', true, 2)
            RETURNING id
            """,
            (page_id,),
        ).fetchone()
        assert sec_row is not None
        section_id = sec_row["id"]

        vec_literal = "[" + ",".join(["0.01"] * 1536) + "]"
        chunk_row = conn.execute(
            f"""
            INSERT INTO chunks (
                page_id, rev_id, section_id, ordinal, context_prefix, text,
                token_count, embedding, expires_at
            ) VALUES (
                %s, 123456, %s, 1, 'Mercury (planet) > Orbit',
                'Mercury is the closest planet to the Sun.', 9,
                '{vec_literal}'::halfvec(1536), now() + interval '7 days'
            )
            RETURNING id
            """,  # noqa: S608
            (page_id, section_id),
        ).fetchone()
        assert chunk_row is not None
        chunk_id = chunk_row["id"]

        # History & Phase 0 snapshots (no FKs to collection)
        conn.execute(
            """
            INSERT INTO run_articles (run_id, page_id, relation, title, url, rev_id)
            VALUES (%s, %s, 'cited', 'Mercury (planet)',
                    'https://en.wikipedia.org/wiki/Mercury_(planet)', 123456)
            """,
            (completed_run_id, page_id),
        )
        conn.execute(
            """
            INSERT INTO run_evidence (
                run_id, label, chunk_id, page_id, rev_id, title, url, section_path, text
            ) VALUES (
                %s, 'E1', %s, %s, 123456, 'Mercury (planet)',
                'https://en.wikipedia.org/wiki/Mercury_(planet)#Orbit',
                ARRAY['Mercury (planet)', 'Orbit'],
                'Mercury is the closest planet to the Sun.'
            )
            """,
            (completed_run_id, chunk_id, page_id),
        )
        conn.execute(
            """
            INSERT INTO answers (run_id, body, gaps, summary, validation_report)
            VALUES (%s, '{"sections":[]}'::jsonb, '[]'::jsonb,
                    'Mercury is the closest planet.', '{"valid": true}'::jsonb)
            """,
            (completed_run_id,),
        )
        conn.execute(
            """
            INSERT INTO answer_claims (run_id, claim_no, text, is_key, citation_nos)
            VALUES (%s, 1, 'Mercury orbits closest to the Sun.', true, ARRAY[1])
            """,
            (completed_run_id,),
        )
        conn.execute(
            """
            INSERT INTO citations (
                run_id, citation_no, page_id, rev_id, title, url, permalink,
                section_path, passage_text, evidence_label
            ) VALUES (
                %s, 1, %s, 123456, 'Mercury (planet)',
                'https://en.wikipedia.org/wiki/Mercury_(planet)#Orbit',
                'https://en.wikipedia.org/w/index.php?oldid=123456',
                ARRAY['Mercury (planet)', 'Orbit'],
                'Mercury is the closest planet to the Sun.', 'E1'
            )
            """,
            (completed_run_id, page_id),
        )
        conn.execute(
            "INSERT INTO topics (id, user_id, label, norm_label) "
            "VALUES (%s, %s, 'Mercury', 'mercury')",
            (topic_id, user_id),
        )
        conn.execute(
            "INSERT INTO run_topics (run_id, topic_id, weight) VALUES (%s, %s, 0.9)",
            (completed_run_id, topic_id),
        )

    return {
        "completed_run_id": completed_run_id,
        "running_run_id": running_run_id,
        "page_id": page_id,
    }


@pytest.mark.integration
def test_collection_reset_refuses_active_runs_then_forces_and_preserves_history(
    test_db_url: str,
    db_conn: psycopg.Connection[dict[str, object]],
) -> None:
    db_conn.execute("TRUNCATE users, articles CASCADE")  # other tests share this database
    seeded = _seed_collection_and_run_history(db_conn, include_running_run=True)
    runner = CliRunner()

    # 1. Without --force, active running run causes refusal & restores admission_paused
    refused = runner.invoke(app, ["collection", "reset", "--yes", "--db-url", test_db_url])
    assert refused.exit_code != 0
    assert "active running run" in refused.output.lower()

    flag_row = db_conn.execute(
        "SELECT value FROM service_flags WHERE key = 'admission_paused'"
    ).fetchone()
    assert flag_row is not None and flag_row["value"] is False

    articles_count = db_conn.execute("SELECT count(*) AS c FROM articles").fetchone()
    assert articles_count is not None and articles_count["c"] == 1

    # 2. With --force --yes, active run becomes failed/collection_reset, collection is emptied,
    #    and completed run history + Phase 0 snapshots survive intact.
    forced = runner.invoke(
        app, ["collection", "reset", "--force", "--yes", "--db-url", test_db_url]
    )
    assert forced.exit_code == 0, forced.output

    for table in ("articles", "article_sources", "sections", "chunks"):
        row = db_conn.execute(f"SELECT count(*) AS c FROM {table}").fetchone()  # noqa: S608
        assert row is not None and row["c"] == 0, f"{table} was not truncated"

    # Active run forced to failed/collection_reset + notification + event
    forced_run = db_conn.execute(
        "SELECT status, end_reason, lease_owner FROM runs WHERE id = %s",
        (seeded["running_run_id"],),
    ).fetchone()
    assert forced_run is not None
    assert forced_run["status"] == "failed"
    assert forced_run["end_reason"] == "collection_reset"
    assert forced_run["lease_owner"] is None

    notif = db_conn.execute(
        "SELECT status FROM notifications WHERE run_id = %s", (seeded["running_run_id"],)
    ).fetchone()
    assert notif is not None and notif["status"] == "pending_browser"

    # History & Phase 0 snapshots intact
    completed_run_id = seeded["completed_run_id"]
    snapshot_tables = (
        "answers",
        "answer_claims",
        "citations",
        "run_articles",
        "run_evidence",
        "run_topics",
    )
    for table in snapshot_tables:
        row = db_conn.execute(
            f"SELECT count(*) AS c FROM {table} WHERE run_id = %s",  # noqa: S608
            (completed_run_id,),
        ).fetchone()
        assert row is not None and int(str(row["c"])) >= 1, f"{table} lost snapshot rows"

    # operator_audit recorded the actions
    audit = db_conn.execute(
        "SELECT count(*) AS c FROM operator_audit WHERE command = 'collection reset'"
    ).fetchone()
    assert audit is not None and int(str(audit["c"])) >= 3


def test_interrupted_reset_resumes_admission(
    test_db_url: str,
    db_conn: psycopg.Connection[dict[str, object]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ctrl-C during --wait must not leave the service paused for every user."""
    db_conn.execute("TRUNCATE users, articles CASCADE")
    _seed_collection_and_run_history(db_conn, include_running_run=True)

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("wikiwoowoo.cli.collection.time.sleep", interrupt)
    result = CliRunner().invoke(
        app, ["collection", "reset", "--wait", "60", "--yes", "--db-url", test_db_url]
    )
    assert result.exit_code != 0
    flag = db_conn.execute(
        "SELECT value FROM service_flags WHERE key = 'admission_paused'"
    ).fetchone()
    assert flag == {"value": False}


def test_article_purge_waits_for_a_run_that_is_linking_the_article(
    test_db_url: str, db_conn: psycopg.Connection[dict[str, object]]
) -> None:
    db_conn.execute("TRUNCATE users, articles CASCADE")
    db_conn.execute("DELETE FROM operator_audit")
    seeded = _seed_collection_and_run_history(db_conn, include_running_run=True)
    page_id = 19987
    db_conn.execute("DELETE FROM run_articles WHERE run_id = %s", (seeded["running_run_id"],))

    with ThreadPoolExecutor(1) as executor, psycopg.connect(test_db_url) as run_conn:
        # What a run does when it reuses an article: lock it, link it, commit.
        run_conn.execute("SELECT 1 FROM articles WHERE page_id = %s FOR SHARE", (page_id,))
        run_conn.execute(
            "INSERT INTO run_articles (run_id, page_id, relation, title, url) "
            "VALUES (%s, %s, 'reused', 'Mercury', 'u')",
            (seeded["running_run_id"], page_id),
        )
        purge = executor.submit(
            CliRunner().invoke,
            app,
            ["article", "purge", str(page_id), "--yes", "--db-url", test_db_url],
        )
        while not db_conn.execute(
            "SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
            "AND datname = current_database()"
        ).fetchone():
            assert not purge.done()
            time.sleep(0.02)
        run_conn.commit()
        result = purge.result(timeout=10)

    assert result.exit_code == 1, result.output
    assert "referenced by active run" in result.output
    left = db_conn.execute(
        "SELECT status, (SELECT count(*) FROM chunks) AS chunks FROM articles"
    ).fetchone()
    assert left == {"status": "ready", "chunks": 1}
    audit = db_conn.execute("SELECT result->>'status' AS s FROM operator_audit").fetchone()
    assert audit == {"s": "refused_active_run"}
