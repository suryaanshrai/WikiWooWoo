"""Initial v1 + Phase 0 schema (halfvec(1536), autovacuum, triggers, seeds).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-22 00:00:00+00:00
"""

from __future__ import annotations

from alembic import op

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Extensions
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS citext")

    # 3.1 Identity (D-54, SEC-1)
    op.execute(
        """
        CREATE TABLE users (
            id                  uuid PRIMARY KEY,
            email               citext NOT NULL UNIQUE,
            email_verified_at   timestamptz,
            password_hash       text NOT NULL,
            password_changed_at timestamptz NOT NULL DEFAULT now(),
            status              text NOT NULL DEFAULT 'unverified'
                                CHECK (status IN ('unverified', 'active', 'disabled')),
            display_name        text,
            settings            jsonb NOT NULL DEFAULT '{}',
            daily_run_quota     int,
            created_at          timestamptz NOT NULL DEFAULT now(),
            last_login_at       timestamptz
        );

        CREATE TABLE email_verifications (
            id          uuid PRIMARY KEY,
            user_id     uuid NOT NULL REFERENCES users ON DELETE CASCADE,
            email       citext NOT NULL,
            token_hash  bytea NOT NULL UNIQUE,
            created_at  timestamptz NOT NULL DEFAULT now(),
            expires_at  timestamptz NOT NULL,
            used_at     timestamptz
        );

        CREATE TABLE password_resets (
            id          uuid PRIMARY KEY,
            user_id     uuid NOT NULL REFERENCES users ON DELETE CASCADE,
            token_hash  bytea NOT NULL UNIQUE,
            created_at  timestamptz NOT NULL DEFAULT now(),
            expires_at  timestamptz NOT NULL,
            used_at     timestamptz
        );

        CREATE TABLE auth_sessions (
            id              uuid PRIMARY KEY,
            user_id         uuid NOT NULL REFERENCES users ON DELETE CASCADE,
            family_id       uuid NOT NULL,
            refresh_hash    bytea NOT NULL UNIQUE,
            created_at      timestamptz NOT NULL DEFAULT now(),
            last_used_at    timestamptz,
            idle_expires_at timestamptz NOT NULL,
            expires_at      timestamptz NOT NULL,
            rotated_at      timestamptz,
            revoked_at      timestamptz,
            revoke_reason   text,
            user_agent      text,
            ip_hash         bytea
        );
        CREATE INDEX auth_sessions_active_user_idx ON auth_sessions (user_id)
            WHERE revoked_at IS NULL;
        CREATE INDEX auth_sessions_family_idx ON auth_sessions (family_id);

        CREATE TABLE personal_tokens (
            id           uuid PRIMARY KEY,
            user_id      uuid NOT NULL REFERENCES users ON DELETE CASCADE,
            prefix       text NOT NULL UNIQUE,
            secret_hash  bytea NOT NULL,
            name         text NOT NULL,
            scopes       text[] NOT NULL,
            created_at   timestamptz NOT NULL DEFAULT now(),
            last_used_at timestamptz,
            expires_at   timestamptz,
            revoked_at   timestamptz
        );
        """
    )

    # 3.2 Conversation
    op.execute(
        """
        CREATE TABLE chats (
            id           uuid PRIMARY KEY,
            user_id      uuid NOT NULL REFERENCES users,
            title        text NOT NULL,
            status       text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
            next_ordinal int NOT NULL DEFAULT 1,
            created_at   timestamptz NOT NULL DEFAULT now(),
            updated_at   timestamptz NOT NULL DEFAULT now(),
            last_run_at  timestamptz,
            UNIQUE (id, user_id)
        );
        CREATE INDEX chats_user_list_idx ON chats (user_id, status, last_run_at DESC);

        CREATE TABLE runs (
            id                  uuid PRIMARY KEY,
            user_id             uuid NOT NULL,
            chat_id             uuid NOT NULL,
            chat_ordinal        int NOT NULL,
            request_id          text NOT NULL,
            request_fingerprint bytea NOT NULL,
            submitted_via       text NOT NULL CHECK (submitted_via IN ('session', 'personal_token')),
            question            text NOT NULL,
            mode                text NOT NULL CHECK (mode IN ('fast', 'detailed')),
            preset_id           text NOT NULL,
            models              jsonb NOT NULL,
            embedding_model     text NOT NULL,
            interactive         boolean NOT NULL,
            flow_version        int NOT NULL,
            status              text NOT NULL
                                CHECK (status IN (
                                    'queued', 'running', 'awaiting_clarification',
                                    'completed', 'completed_with_gaps', 'failed', 'cancelled'
                                )),
            phase               text,
            queued_reason       text,
            end_reason          text,
            error               jsonb,
            queue_ts            timestamptz NOT NULL,
            created_at          timestamptz NOT NULL DEFAULT now(),
            started_at          timestamptz,
            finished_at         timestamptz,
            lease_owner         text,
            lease_expires_at    timestamptz,
            segment_started_at  timestamptz,
            active_ms           bigint NOT NULL DEFAULT 0,
            attempts            int NOT NULL DEFAULT 0,
            cancel_requested_at timestamptz,
            last_event_seq      bigint NOT NULL DEFAULT 0,
            searches_used       smallint NOT NULL DEFAULT 0 CHECK (searches_used BETWEEN 0 AND 3),
            fetches_used        smallint NOT NULL DEFAULT 0 CHECK (fetches_used BETWEEN 0 AND 3),
            fetch_failures      smallint NOT NULL DEFAULT 0 CHECK (fetch_failures BETWEEN 0 AND 3),
            lookups_used        smallint NOT NULL DEFAULT 0 CHECK (lookups_used BETWEEN 0 AND 3),
            cost_usd            numeric(12,6) NOT NULL DEFAULT 0,
            cost_cap_usd        numeric(12,6) NOT NULL,
            UNIQUE (user_id, request_id),
            UNIQUE (chat_id, chat_ordinal),
            FOREIGN KEY (chat_id, user_id) REFERENCES chats (id, user_id),
            CHECK (status <> 'running' OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)),
            CHECK (status <> 'awaiting_clarification' OR lease_owner IS NULL)
        );
        CREATE INDEX runs_queue     ON runs (queue_ts, id)     WHERE status = 'queued';
        CREATE INDEX runs_running   ON runs (user_id)          WHERE status = 'running';
        CREATE INDEX runs_leases    ON runs (lease_expires_at) WHERE status = 'running';
        CREATE INDEX runs_user_hist ON runs (user_id, created_at DESC);
        CREATE INDEX runs_chat      ON runs (chat_id, chat_ordinal);
        CREATE INDEX runs_finished  ON runs (finished_at)      WHERE finished_at IS NOT NULL;

        CREATE OR REPLACE FUNCTION wk_runs_terminal_absorbing() RETURNS trigger AS $$
        BEGIN
            IF OLD.status IN ('completed', 'completed_with_gaps', 'failed', 'cancelled')
               AND NEW.status IS DISTINCT FROM OLD.status THEN
                RAISE EXCEPTION 'Invariant I2 violation: terminal status % is absorbing for run %',
                    OLD.status, OLD.id;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;

        CREATE TRIGGER trg_runs_terminal_absorbing
            BEFORE UPDATE ON runs
            FOR EACH ROW
            EXECUTE FUNCTION wk_runs_terminal_absorbing();

        CREATE TABLE clarifications (
            run_id           uuid PRIMARY KEY REFERENCES runs,
            prompt           text NOT NULL,
            options          jsonb NOT NULL,
            status           text NOT NULL CHECK (status IN ('open', 'answered', 'expired', 'cancelled')),
            requested_at     timestamptz NOT NULL,
            expires_at       timestamptz NOT NULL,
            reminder_sent_at timestamptz,
            answered_at      timestamptz,
            answer           jsonb
        );
        CREATE INDEX clarifications_open_exp_idx ON clarifications (expires_at)
            WHERE status = 'open';

        CREATE TABLE sub_questions (
            run_id   uuid NOT NULL REFERENCES runs,
            sq_id    text NOT NULL,
            text     text NOT NULL,
            coverage text CHECK (coverage IN ('covered', 'partial', 'missing')),
            PRIMARY KEY (run_id, sq_id)
        );
        """
    )

    # 3.3 Live progress
    op.execute(
        """
        CREATE TABLE run_events (
            run_id     uuid NOT NULL REFERENCES runs,
            seq        bigint NOT NULL,
            event_key  text NOT NULL,
            type       text NOT NULL,
            visibility text NOT NULL CHECK (visibility IN ('headline', 'detail')),
            phase      text,
            headline   text,
            payload    jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (run_id, seq),
            UNIQUE (run_id, event_key)
        );
        """
    )

    # 3.4 Budgets
    op.execute(
        """
        CREATE TABLE budget_ledger (
            run_id     uuid NOT NULL REFERENCES runs,
            kind       text NOT NULL CHECK (kind IN ('search', 'fetch', 'lookup')),
            unit_key   text NOT NULL,
            state      text NOT NULL CHECK (state IN ('reserved', 'succeeded', 'failed')),
            reason     text,
            result     jsonb,
            attempts   int NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now(),
            settled_at timestamptz,
            PRIMARY KEY (run_id, kind, unit_key)
        );

        CREATE TABLE llm_usage (
            run_id             uuid NOT NULL REFERENCES runs,
            call_key           text NOT NULL,
            stage              text NOT NULL,
            provider           text NOT NULL,
            model              text NOT NULL,
            fallback_from      text,
            state              text NOT NULL CHECK (state IN ('reserved', 'settled', 'abandoned')),
            reserved_usd       numeric(12,6) NOT NULL,
            cost_usd           numeric(12,6),
            input_tokens       int,
            cache_read_tokens  int,
            cache_write_tokens int,
            output_tokens      int,
            reasoning_tokens   int,
            pricing_version    text,
            latency_ms         int,
            trace_id           text,
            created_at         timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (run_id, call_key)
        );

        CREATE TABLE daily_spend (
            day          date PRIMARY KEY,
            spent_usd    numeric(12,6) NOT NULL DEFAULT 0,
            reserved_usd numeric(12,6) NOT NULL DEFAULT 0,
            capped_at    timestamptz
        );
        """
    )

    # 3.5 Shared collection (halfvec(1536), D-78)
    op.execute(
        """
        CREATE TABLE articles (
            page_id                 bigint PRIMARY KEY,
            title                   text NOT NULL,
            canonical_url           text NOT NULL,
            rev_id                  bigint,
            rev_timestamp           timestamptz,
            description             text,
            hatnotes                jsonb,
            extraction_source       text,
            extractor_version       text,
            content_sha256          bytea,
            truncated               boolean NOT NULL DEFAULT false,
            embedding_model         text,
            chunk_count             int,
            status                  text NOT NULL
                                    CHECK (status IN ('ingesting', 'ready', 'failed', 'purged')),
            ingest_owner_run        uuid,
            ingest_lease_expires_at timestamptz,
            last_error              text,
            ingested_at             timestamptz,
            expires_at              timestamptz,
            purged_at               timestamptz
        );
        CREATE INDEX articles_expiring ON articles (expires_at) WHERE status = 'ready';

        CREATE TABLE article_sources (
            page_id     bigint PRIMARY KEY REFERENCES articles ON DELETE CASCADE,
            rev_id      bigint NOT NULL,
            raw_html_gz bytea NOT NULL,
            raw_bytes   int NOT NULL,
            fetched_at  timestamptz NOT NULL
        );

        CREATE TABLE sections (
            id              bigserial PRIMARY KEY,
            page_id         bigint NOT NULL REFERENCES articles ON DELETE CASCADE,
            rev_id          bigint NOT NULL,
            ordinal         int NOT NULL,
            path            text[] NOT NULL,
            anchor          text,
            anchor_verified boolean NOT NULL,
            level           smallint NOT NULL,
            has_table       boolean NOT NULL DEFAULT false,
            UNIQUE (page_id, rev_id, ordinal)
        );

        CREATE TABLE chunks (
            id             bigserial PRIMARY KEY,
            page_id        bigint NOT NULL REFERENCES articles ON DELETE CASCADE,
            rev_id         bigint NOT NULL,
            section_id     bigint NOT NULL REFERENCES sections ON DELETE CASCADE,
            ordinal        int NOT NULL,
            context_prefix text NOT NULL,
            text           text NOT NULL,
            token_count    smallint NOT NULL CHECK (token_count BETWEEN 1 AND 512),
            embedding      halfvec(1536) NOT NULL,
            tsv            tsvector GENERATED ALWAYS AS
                           (to_tsvector('english', context_prefix || ' ' || text)) STORED,
            expires_at     timestamptz NOT NULL,
            UNIQUE (page_id, rev_id, ordinal)
        );
        CREATE INDEX chunks_hnsw ON chunks USING hnsw (embedding halfvec_cosine_ops)
            WITH (m = 16, ef_construction = 64);
        CREATE INDEX chunks_fts ON chunks USING gin (tsv);
        CREATE INDEX chunks_exp ON chunks (expires_at);
        """
    )

    # 3.6 Run-to-collection links and evidence snapshots
    op.execute(
        """
        CREATE TABLE run_articles (
            run_id     uuid NOT NULL REFERENCES runs,
            page_id    bigint NOT NULL,
            relation   text NOT NULL CHECK (relation IN
                       ('added', 'reused', 'failed', 'skipped', 'retrieved', 'cited')),
            title      text NOT NULL,
            url        text NOT NULL,
            rev_id     bigint,
            reason     text,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (run_id, page_id, relation)
        );
        CREATE INDEX run_articles_page_idx ON run_articles (page_id);

        CREATE TABLE run_evidence (
            run_id       uuid NOT NULL REFERENCES runs,
            label        text NOT NULL,
            chunk_id     bigint NOT NULL,
            page_id      bigint NOT NULL,
            rev_id       bigint NOT NULL,
            title        text NOT NULL,
            url          text NOT NULL,
            section_path text[] NOT NULL,
            text         text NOT NULL,
            first_query  text,
            score        real,
            created_at   timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (run_id, label),
            UNIQUE (run_id, chunk_id)
        );
        """
    )

    # 3.7 Results and Research Map Phase 0 capture (omit legacy research_maps in v1)
    op.execute(
        """
        CREATE TABLE answers (
            run_id                uuid PRIMARY KEY REFERENCES runs,
            interpretation        text,
            assumptions           jsonb NOT NULL DEFAULT '[]',
            other_interpretations jsonb NOT NULL DEFAULT '[]',
            body                  jsonb NOT NULL,
            gaps                  jsonb NOT NULL,
            summary               text NOT NULL,
            validation_report     jsonb NOT NULL,
            judge_verdict         jsonb,
            created_at            timestamptz NOT NULL DEFAULT now()
        );

        CREATE TABLE answer_claims (
            run_id          uuid NOT NULL REFERENCES runs,
            claim_no        int NOT NULL,
            sub_question_id text,
            text            text NOT NULL,
            is_key          boolean NOT NULL,
            support         text,
            citation_nos    int[] NOT NULL,
            PRIMARY KEY (run_id, claim_no)
        );

        CREATE TABLE citations (
            run_id         uuid NOT NULL REFERENCES runs,
            citation_no    int NOT NULL,
            page_id        bigint NOT NULL,
            rev_id         bigint NOT NULL,
            title          text NOT NULL,
            url            text NOT NULL,
            permalink      text NOT NULL,
            section_path   text[] NOT NULL,
            passage_text   text NOT NULL,
            evidence_label text NOT NULL,
            PRIMARY KEY (run_id, citation_no)
        );
        CREATE INDEX citations_page_idx ON citations (page_id);

        CREATE TABLE topics (
            id         uuid PRIMARY KEY,
            user_id    uuid NOT NULL REFERENCES users,
            label      text NOT NULL,
            norm_label text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (user_id, norm_label)
        );

        CREATE TABLE run_topics (
            run_id   uuid NOT NULL REFERENCES runs,
            topic_id uuid NOT NULL REFERENCES topics,
            weight   real NOT NULL DEFAULT 1,
            PRIMARY KEY (run_id, topic_id)
        );
        """
    )

    # 3.8 Delivery
    op.execute(
        """
        CREATE TABLE notifications (
            id                  uuid PRIMARY KEY,
            run_id              uuid NOT NULL UNIQUE REFERENCES runs,
            user_id             uuid NOT NULL,
            status              text NOT NULL CHECK (status IN (
                                'pending_browser', 'delivered_browser', 'pending_email',
                                'sending', 'pending_retry', 'delivered_email', 'failed', 'skipped'
                                )),
            browser_deadline_at timestamptz,
            acked_at            timestamptz,
            email_id            uuid,
            attempts            int NOT NULL DEFAULT 0,
            last_error          text,
            created_at          timestamptz NOT NULL DEFAULT now(),
            delivered_at        timestamptz
        );
        CREATE INDEX notifications_pending_browser_idx ON notifications (browser_deadline_at)
            WHERE status = 'pending_browser';

        CREATE TABLE outbound_emails (
            id               uuid PRIMARY KEY,
            user_id          uuid REFERENCES users,
            kind             text NOT NULL CHECK (kind IN (
                             'verify_email', 'password_reset', 'run_finished', 'operator_alert'
                             )),
            to_address       citext NOT NULL,
            subject          text NOT NULL,
            body_text        text NOT NULL,
            body_html        text,
            status           text NOT NULL CHECK (status IN (
                             'queued', 'sending', 'sent', 'retry_wait', 'failed'
                             )),
            attempts         int NOT NULL DEFAULT 0,
            next_attempt_at  timestamptz NOT NULL DEFAULT now(),
            lease_owner      text,
            lease_expires_at timestamptz,
            last_error       text,
            created_at       timestamptz NOT NULL DEFAULT now(),
            sent_at          timestamptz
        );
        CREATE INDEX outbound_emails_due_idx ON outbound_emails (next_attempt_at)
            WHERE status IN ('queued', 'retry_wait');
        """
    )

    # 3.9 Limits and operations
    op.execute(
        """
        CREATE TABLE wiki_limiter (
            id             smallint PRIMARY KEY CHECK (id = 1),
            tokens         numeric NOT NULL,
            capacity       numeric NOT NULL,
            refill_per_sec numeric NOT NULL,
            updated_at     timestamptz NOT NULL,
            blocked_until  timestamptz
        );

        CREATE TABLE wiki_permits (
            slot             smallint PRIMARY KEY,
            holder           text,
            run_id           uuid,
            acquired_at      timestamptz,
            lease_expires_at timestamptz
        );

        CREATE TABLE rate_counters (
            subject      text NOT NULL,
            bucket       text NOT NULL,
            window_start timestamptz NOT NULL,
            count        int NOT NULL,
            PRIMARY KEY (subject, bucket, window_start)
        );

        CREATE TABLE service_flags (
            key        text PRIMARY KEY,
            value      jsonb NOT NULL,
            updated_at timestamptz NOT NULL
        );

        CREATE TABLE invites (
            code       text PRIMARY KEY,
            max_uses   int NOT NULL DEFAULT 1 CHECK (max_uses >= 1),
            uses       int NOT NULL DEFAULT 0 CHECK (uses >= 0),
            created_by text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz
        );

        CREATE TABLE operator_audit (
            id      bigserial PRIMARY KEY,
            at      timestamptz NOT NULL DEFAULT now(),
            actor   text NOT NULL,
            command text NOT NULL,
            args    jsonb,
            result  jsonb
        );

        CREATE TABLE worker_heartbeats (
            worker_id    text PRIMARY KEY,
            host         text,
            version      text,
            started_at   timestamptz,
            last_seen_at timestamptz,
            active_runs  int
        );
        """
    )

    # Per-table autovacuum and fillfactor overrides (07-deployment/database-ops.md 3.4)
    op.execute(
        """
        ALTER TABLE chunks SET (
            autovacuum_vacuum_scale_factor = 0.05,
            autovacuum_analyze_scale_factor = 0.02
        );
        ALTER TABLE sections SET (
            autovacuum_vacuum_scale_factor = 0.05,
            autovacuum_analyze_scale_factor = 0.02
        );
        ALTER TABLE article_sources SET (
            autovacuum_vacuum_scale_factor = 0.05,
            autovacuum_analyze_scale_factor = 0.02
        );
        ALTER TABLE runs SET (
            autovacuum_vacuum_scale_factor = 0.05,
            autovacuum_vacuum_threshold = 50
        );
        ALTER TABLE wiki_limiter SET (
            autovacuum_vacuum_scale_factor = 0.0,
            autovacuum_vacuum_threshold = 200,
            fillfactor = 70
        );
        ALTER TABLE wiki_permits SET (
            autovacuum_vacuum_scale_factor = 0.0,
            autovacuum_vacuum_threshold = 200,
            fillfactor = 70
        );
        ALTER TABLE worker_heartbeats SET (
            autovacuum_vacuum_scale_factor = 0.0,
            autovacuum_vacuum_threshold = 200,
            fillfactor = 70
        );
        ALTER TABLE rate_counters SET (
            autovacuum_vacuum_scale_factor = 0.05
        );
        ALTER TABLE outbound_emails SET (
            autovacuum_vacuum_scale_factor = 0.05
        );
        """
    )

    # Seed static operational rows idempotently
    op.execute(
        """
        INSERT INTO wiki_limiter (id, tokens, capacity, refill_per_sec, updated_at, blocked_until)
        VALUES (1, 10, 10, 2.5, now(), NULL)
        ON CONFLICT (id) DO NOTHING;

        INSERT INTO wiki_permits (slot, holder, run_id, acquired_at, lease_expires_at)
        VALUES (1, NULL, NULL, NULL, NULL),
               (2, NULL, NULL, NULL, NULL),
               (3, NULL, NULL, NULL, NULL)
        ON CONFLICT (slot) DO NOTHING;

        INSERT INTO service_flags (key, value, updated_at)
        VALUES
            ('admission_paused', 'false'::jsonb, now()),
            ('spend_capped', 'false'::jsonb, now()),
            ('registration_mode', '"open"'::jsonb, now()),
            ('captcha_enabled', 'true'::jsonb, now())
        ON CONFLICT (key) DO NOTHING;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS worker_heartbeats CASCADE;
        DROP TABLE IF EXISTS operator_audit CASCADE;
        DROP TABLE IF EXISTS invites CASCADE;
        DROP TABLE IF EXISTS service_flags CASCADE;
        DROP TABLE IF EXISTS rate_counters CASCADE;
        DROP TABLE IF EXISTS wiki_permits CASCADE;
        DROP TABLE IF EXISTS wiki_limiter CASCADE;
        DROP TABLE IF EXISTS outbound_emails CASCADE;
        DROP TABLE IF EXISTS notifications CASCADE;
        DROP TABLE IF EXISTS run_topics CASCADE;
        DROP TABLE IF EXISTS topics CASCADE;
        DROP TABLE IF EXISTS citations CASCADE;
        DROP TABLE IF EXISTS answer_claims CASCADE;
        DROP TABLE IF EXISTS answers CASCADE;
        DROP TABLE IF EXISTS run_evidence CASCADE;
        DROP TABLE IF EXISTS run_articles CASCADE;
        DROP TABLE IF EXISTS chunks CASCADE;
        DROP TABLE IF EXISTS sections CASCADE;
        DROP TABLE IF EXISTS article_sources CASCADE;
        DROP TABLE IF EXISTS articles CASCADE;
        DROP TABLE IF EXISTS daily_spend CASCADE;
        DROP TABLE IF EXISTS llm_usage CASCADE;
        DROP TABLE IF EXISTS budget_ledger CASCADE;
        DROP TABLE IF EXISTS run_events CASCADE;
        DROP TABLE IF EXISTS sub_questions CASCADE;
        DROP TABLE IF EXISTS clarifications CASCADE;
        DROP TRIGGER IF EXISTS trg_runs_terminal_absorbing ON runs;
        DROP FUNCTION IF EXISTS wk_runs_terminal_absorbing();
        DROP TABLE IF EXISTS runs CASCADE;
        DROP TABLE IF EXISTS chats CASCADE;
        DROP TABLE IF EXISTS personal_tokens CASCADE;
        DROP TABLE IF EXISTS auth_sessions CASCADE;
        DROP TABLE IF EXISTS password_resets CASCADE;
        DROP TABLE IF EXISTS email_verifications CASCADE;
        DROP TABLE IF EXISTS users CASCADE;
        """
    )
