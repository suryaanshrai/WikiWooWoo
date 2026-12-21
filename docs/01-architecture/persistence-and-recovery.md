# Persistence and recovery

Status: draft v0.1 (2026-12-21).

Requirements: FR-1, FR-2, FR-4, FR-11, FR-12, FR-13, FR-16, FR-17, FR-20, FR-21, NFR-2, NFR-3, REL-1, REL-2, REL-4, MU-1, OPS-2, SEC-1. Decisions: D-04, D-24, D-26, D-32, D-43, D-44, D-45, D-49, D-51, D-52, D-53, D-54, D-57.

Everything durable lives in one Postgres database (D-04, ADR-002). This doc gives the schema draft, how it is migrated, how every write is made idempotent, how the system recovers from crashes, what is pruned when, how the collection is reset, and what that means for backups. Final column types and names belong to `02-backend/`; this draft fixes the keys, constraints and indexes that the architecture relies on.

## 1. Schema overview

```mermaid
erDiagram
  users ||--o{ auth_sessions : has
  users ||--o{ personal_tokens : has
  users ||--o{ email_verifications : has
  users ||--o{ password_resets : has
  users ||--o{ chats : owns
  chats ||--o{ runs : contains
  users ||--o{ runs : owns
  runs ||--o{ run_events : emits
  runs ||--o{ budget_ledger : spends
  runs ||--o{ llm_usage : spends
  runs ||--o| clarifications : may_pause
  runs ||--o{ run_articles : links
  runs ||--o{ run_evidence : snapshots
  runs ||--o| answers : produces
  answers ||--o{ answer_claims : has
  runs ||--o{ citations : snapshots
  runs ||--o{ sub_questions : plans
  runs ||--o{ run_topics : tagged
  topics ||--o{ run_topics : used_by
  users ||--o{ topics : owns
  runs ||--o| notifications : notifies
  users ||--o{ outbound_emails : receives
  articles ||--o| article_sources : raw_html
  articles ||--o{ sections : has
  articles ||--o{ chunks : has
  sections ||--o{ chunks : has
```

Groups:

| Group | Tables | Private (MU-1) or shared |
|---|---|---|
| Identity (D-54) | `users`, `email_verifications`, `password_resets`, `auth_sessions`, `personal_tokens` | Private |
| Conversation | `chats`, `runs`, `clarifications`, `sub_questions` | Private |
| Live progress | `run_events` | Private |
| Budgets | `budget_ledger`, `llm_usage`, `daily_spend` | Private (per run); `daily_spend` is service-level |
| Collection (shared, D-13) | `articles`, `article_sources`, `sections`, `chunks` | Shared, no user data |
| Run-to-collection links | `run_articles`, `run_evidence` | Private, snapshots |
| Results | `answers`, `answer_claims`, `citations` | Private, snapshots (D-52) |
| Research map (D-24, D-57) | `topics`, `run_topics`, `research_maps` | Private |
| Delivery | `notifications`, `outbound_emails` | Private |
| Limits | `wiki_limiter`, `wiki_permits`, `rate_counters` | Service-level |
| Operations | `service_flags`, `operator_audit`, `worker_heartbeats` | Service-level |
| LangGraph | `checkpoint_migrations`, `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` | Private by `thread_id = run_id` |

Shared tables carry no `user_id`, `run_id` or question text (MU-1; fixes the `question-id` issue in `proposed-design.md`).

## 2. Extensions and conventions

```sql
CREATE EXTENSION IF NOT EXISTS vector;   -- pgvector (created in a migration, never by the app: pitfalls 9.2)
CREATE EXTENSION IF NOT EXISTS citext;   -- case-insensitive email
-- ids: uuid v7 generated in the app (time-ordered, index-friendly); timestamps timestamptz; money numeric(12,6) USD
```

## 3. Tables (draft DDL)

### 3.1 Identity (D-54, SEC-1)

```sql
CREATE TABLE users (
  id                 uuid PRIMARY KEY,
  email              citext NOT NULL UNIQUE,
  email_verified_at  timestamptz,
  password_hash      text NOT NULL,                 -- argon2id PHC string
  password_changed_at timestamptz NOT NULL DEFAULT now(),
  status             text NOT NULL DEFAULT 'unverified'
                     CHECK (status IN ('unverified','active','disabled')),
  display_name       text,
  settings           jsonb NOT NULL DEFAULT '{}',   -- default mode, interactive flag, OS-notification opt-in (no provider choice, D-61)
  daily_run_quota    int,                           -- NULL = USER_DAILY_RUN_QUOTA (D-55)
  created_at         timestamptz NOT NULL DEFAULT now(),
  last_login_at      timestamptz
);

CREATE TABLE email_verifications (
  id          uuid PRIMARY KEY,
  user_id     uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  email       citext NOT NULL,                      -- address being verified
  token_hash  bytea NOT NULL UNIQUE,                -- sha256 of the 32-byte random token
  created_at  timestamptz NOT NULL DEFAULT now(),
  expires_at  timestamptz NOT NULL,                 -- 24 h
  used_at     timestamptz
);

CREATE TABLE password_resets (
  id          uuid PRIMARY KEY,
  user_id     uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  token_hash  bytea NOT NULL UNIQUE,
  created_at  timestamptz NOT NULL DEFAULT now(),
  expires_at  timestamptz NOT NULL,                 -- 1 h
  used_at     timestamptz
);

CREATE TABLE auth_sessions (                        -- one row per refresh token (rotation chain = family)
  id            uuid PRIMARY KEY,
  user_id       uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  family_id     uuid NOT NULL,                      -- all rotations of one sign-in
  refresh_hash  bytea NOT NULL UNIQUE,
  created_at    timestamptz NOT NULL DEFAULT now(),
  last_used_at  timestamptz,
  idle_expires_at timestamptz NOT NULL,             -- 7 d sliding
  expires_at    timestamptz NOT NULL,               -- 30 d absolute (from family start)
  rotated_at    timestamptz,                        -- set when exchanged for a new one
  revoked_at    timestamptz,
  revoke_reason text,                               -- logout | reuse_detected | password_reset | disabled
  user_agent    text,
  ip_hash       bytea
);
CREATE INDEX ON auth_sessions (user_id) WHERE revoked_at IS NULL;
CREATE INDEX ON auth_sessions (family_id);

CREATE TABLE personal_tokens (                      -- for external senders (FR-1)
  id            uuid PRIMARY KEY,
  user_id       uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  prefix        text NOT NULL UNIQUE,               -- public lookup id, e.g. 'wwt_3f9a1c2b'
  secret_hash   bytea NOT NULL,                     -- HMAC-SHA256(pepper, secret)
  name          text NOT NULL,
  scopes        text[] NOT NULL,                    -- runs:write, runs:read, stream
  created_at    timestamptz NOT NULL DEFAULT now(),
  last_used_at  timestamptz,
  expires_at    timestamptz,                        -- default 90 d, NULL only if user chooses "no expiry"
  revoked_at    timestamptz
);
```

### 3.2 Conversation

```sql
CREATE TABLE chats (
  id          uuid PRIMARY KEY,
  user_id     uuid NOT NULL REFERENCES users,
  title       text NOT NULL,
  status      text NOT NULL DEFAULT 'active' CHECK (status IN ('active','archived')),
  next_ordinal int NOT NULL DEFAULT 1,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  last_run_at timestamptz,
  UNIQUE (id, user_id)                              -- target of composite FK from runs (invariant I9)
);
CREATE INDEX ON chats (user_id, status, last_run_at DESC);

CREATE TABLE runs (
  id                  uuid PRIMARY KEY,
  user_id             uuid NOT NULL,
  chat_id             uuid NOT NULL,
  chat_ordinal        int  NOT NULL,
  request_id          text NOT NULL,              -- client-supplied, 1..128 chars [A-Za-z0-9._:-]
  request_fingerprint bytea NOT NULL,             -- sha256(normalized question, mode, interactive, chat_id)
  submitted_via       text NOT NULL CHECK (submitted_via IN ('session','personal_token')),
  question            text NOT NULL,              -- 3..2000 chars (SEC-2)
  mode                text NOT NULL CHECK (mode IN ('fast','detailed')),        -- FR-18
  preset_id           text NOT NULL,              -- operator preset for the mode at submit (D-61)
  models              jsonb NOT NULL,             -- stage -> {primary, fallback chain}, frozen at submit (FR-15, D-68)
  embedding_model     text NOT NULL,              -- collection embedding model at submit
  interactive         boolean NOT NULL,           -- FR-7 vs FR-8
  flow_version        int NOT NULL,               -- graph version that started the run
  status              text NOT NULL,              -- state-machine.md 2
  phase               text,
  queued_reason       text,
  end_reason          text,
  error               jsonb,                      -- {code, message, stage, error_id}
  queue_ts            timestamptz NOT NULL,       -- FIFO key; kept across resumes
  created_at          timestamptz NOT NULL DEFAULT now(),
  started_at          timestamptz,
  finished_at         timestamptz,
  lease_owner         text,
  lease_expires_at    timestamptz,
  segment_started_at  timestamptz,
  active_ms           bigint NOT NULL DEFAULT 0,  -- REL-5 clock, excludes queue and pause time
  attempts            int NOT NULL DEFAULT 0,     -- admissions; crash-loop guard
  cancel_requested_at timestamptz,
  last_event_seq      bigint NOT NULL DEFAULT 0,  -- per-run event counter (ADR-006)
  searches_used       smallint NOT NULL DEFAULT 0 CHECK (searches_used  BETWEEN 0 AND 3),
  fetches_used        smallint NOT NULL DEFAULT 0 CHECK (fetches_used   BETWEEN 0 AND 3),
  fetch_failures      smallint NOT NULL DEFAULT 0 CHECK (fetch_failures BETWEEN 0 AND 3),
  lookups_used        smallint NOT NULL DEFAULT 0 CHECK (lookups_used   BETWEEN 0 AND 3),
  cost_usd            numeric(12,6) NOT NULL DEFAULT 0,
  cost_cap_usd        numeric(12,6) NOT NULL,     -- 0.50 at submit (D-41)
  UNIQUE (user_id, request_id),                   -- FR-1, NFR-2 idempotency
  UNIQUE (chat_id, chat_ordinal),
  FOREIGN KEY (chat_id, user_id) REFERENCES chats (id, user_id),
  CHECK (status <> 'running' OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)),
  CHECK (status <> 'awaiting_clarification' OR lease_owner IS NULL)
);
CREATE INDEX runs_queue      ON runs (queue_ts, id)        WHERE status = 'queued';
CREATE INDEX runs_running    ON runs (user_id)             WHERE status = 'running';
CREATE INDEX runs_leases     ON runs (lease_expires_at)    WHERE status = 'running';
CREATE INDEX runs_user_hist  ON runs (user_id, created_at DESC);
CREATE INDEX runs_chat       ON runs (chat_id, chat_ordinal);
CREATE INDEX runs_finished   ON runs (finished_at)         WHERE finished_at IS NOT NULL;  -- retention jobs

CREATE TABLE clarifications (
  run_id       uuid PRIMARY KEY REFERENCES runs,
  prompt       text NOT NULL,
  options      jsonb NOT NULL,          -- [{option_id, label, description, page_id?}], plus free-text option
  status       text NOT NULL CHECK (status IN ('open','answered','expired','cancelled')),
  requested_at timestamptz NOT NULL,
  expires_at   timestamptz NOT NULL,    -- requested_at + CLARIFICATION_TTL (D-53)
  answered_at  timestamptz,
  answer       jsonb                    -- {option_id} or {free_text}
);
CREATE INDEX ON clarifications (expires_at) WHERE status = 'open';

CREATE TABLE sub_questions (            -- detailed mode decomposition (D-48), research map (D-57)
  run_id    uuid NOT NULL REFERENCES runs,
  sq_id     text NOT NULL,              -- sq1..sq3
  text      text NOT NULL,
  coverage  text CHECK (coverage IN ('covered','partial','missing')),
  PRIMARY KEY (run_id, sq_id)
);
```

### 3.3 Live progress

```sql
CREATE TABLE run_events (
  run_id      uuid NOT NULL REFERENCES runs,
  seq         bigint NOT NULL,                 -- 1, 2, 3... per run, gap-free (SSE id)
  event_key   text NOT NULL,                   -- deterministic, e.g. 'search:u3:done' (REL-2 dedupe)
  type        text NOT NULL,                   -- stage.started, search.completed, article.added, answer.ready ...
  visibility  text NOT NULL CHECK (visibility IN ('headline','detail')),   -- FR-19, D-39
  phase       text,
  headline    text,                            -- code template output (state-machine.md 3)
  payload     jsonb NOT NULL,                  -- max 16 KB; passages as short snippets + ids, never full articles
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, seq),
  UNIQUE (run_id, event_key)
);
```

Insert pattern (one statement, safe to repeat after a crash):

```sql
WITH s AS (
  UPDATE runs SET last_event_seq = last_event_seq + 1
  WHERE id = $run_id
    AND NOT EXISTS (SELECT 1 FROM run_events WHERE run_id = $run_id AND event_key = $key)
  RETURNING last_event_seq
)
INSERT INTO run_events (run_id, seq, event_key, type, visibility, phase, headline, payload)
SELECT $run_id, s.last_event_seq, $key, $type, $vis, $phase, $headline, $payload FROM s;
SELECT pg_notify('wk_events', $run_id || ':' || $user_id);
```

The `UPDATE` takes the run row lock, so concurrent writers for the same run (parallel fetch branches) serialize and `seq` stays gap-free and commit-ordered (ADR-006).

### 3.4 Budgets (ADR-005)

```sql
CREATE TABLE budget_ledger (
  run_id      uuid NOT NULL REFERENCES runs,
  kind        text NOT NULL CHECK (kind IN ('search','fetch','lookup')),
  unit_key    text NOT NULL,       -- search: decision-minted id; fetch: page_id; lookup: hash of titles
  state       text NOT NULL CHECK (state IN ('reserved','succeeded','failed')),
  reason      text,                -- failure code (09-sources section 8)
  result      jsonb,               -- cached outcome returned on re-run (candidates, article outcome)
  attempts    int NOT NULL DEFAULT 0,
  created_at  timestamptz NOT NULL DEFAULT now(),
  settled_at  timestamptz,
  PRIMARY KEY (run_id, kind, unit_key)
);

CREATE TABLE llm_usage (
  run_id        uuid NOT NULL REFERENCES runs,
  call_key      text NOT NULL,     -- node:checkpoint_id:attempt
  stage         text NOT NULL,     -- analyze, decide, write, judge, embed_query, embed_chunks ...
  provider      text NOT NULL,
  model         text NOT NULL,     -- model that actually answered, after any fallback (FR-15, D-68)
  fallback_from text,              -- primary model it replaced, if a fallback answered
  state         text NOT NULL CHECK (state IN ('reserved','settled','abandoned')),
  reserved_usd  numeric(12,6) NOT NULL,
  cost_usd      numeric(12,6),
  input_tokens       int,
  cache_read_tokens  int,
  cache_write_tokens int,
  output_tokens      int,
  reasoning_tokens   int,
  pricing_version    text,         -- pricing snapshot id (D-78 / 05-performance/cost-guardrails.md)
  latency_ms         int,
  trace_id           text,         -- Langfuse Cloud observation id (OBS-3, D-72)
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, call_key)
);

CREATE TABLE daily_spend (           -- global daily cap (D-55)
  day        date PRIMARY KEY,       -- UTC
  spent_usd  numeric(12,6) NOT NULL DEFAULT 0,
  reserved_usd numeric(12,6) NOT NULL DEFAULT 0,
  capped_at  timestamptz             -- when the cap tripped (alert sent)
);
```

### 3.5 Shared collection (FR-2, FR-12, FR-20, D-32, D-43, D-51)

```sql
CREATE TABLE articles (
  page_id             bigint PRIMARY KEY,         -- stable Wikipedia page id
  title               text NOT NULL,
  canonical_url       text NOT NULL,
  rev_id              bigint,                     -- revision currently stored
  rev_timestamp       timestamptz,
  description         text,
  hatnotes            jsonb,
  extraction_source   text,                       -- parsoid | textextracts
  extractor_version   text,
  content_sha256      bytea,
  truncated           boolean NOT NULL DEFAULT false,
  embedding_model     text,
  chunk_count         int,
  status              text NOT NULL CHECK (status IN ('ingesting','ready','failed','purged')),
  ingest_owner_run    uuid,                       -- claim holder (no FK: shared table)
  ingest_lease_expires_at timestamptz,
  last_error          text,
  ingested_at         timestamptz,
  expires_at          timestamptz,                -- ingested_at + INDEX_TTL (D-51)
  purged_at           timestamptz
);
CREATE INDEX articles_expiring ON articles (expires_at) WHERE status = 'ready';

CREATE TABLE article_sources (                    -- D-43, kept only until expiry (D-51)
  page_id      bigint PRIMARY KEY REFERENCES articles ON DELETE CASCADE,
  rev_id       bigint NOT NULL,
  raw_html_gz  bytea NOT NULL,
  raw_bytes    int NOT NULL,
  fetched_at   timestamptz NOT NULL
);

CREATE TABLE sections (
  id              bigserial PRIMARY KEY,
  page_id         bigint NOT NULL REFERENCES articles ON DELETE CASCADE,
  rev_id          bigint NOT NULL,
  ordinal         int NOT NULL,
  path            text[] NOT NULL,                -- ['United States','History','Indigenous peoples']
  anchor          text,
  anchor_verified boolean NOT NULL,
  level           smallint NOT NULL,
  has_table       boolean NOT NULL DEFAULT false,
  UNIQUE (page_id, rev_id, ordinal)
);

CREATE TABLE chunks (
  id            bigserial PRIMARY KEY,
  page_id       bigint NOT NULL REFERENCES articles ON DELETE CASCADE,
  rev_id        bigint NOT NULL,
  section_id    bigint NOT NULL REFERENCES sections ON DELETE CASCADE,
  ordinal       int NOT NULL,                     -- order within the article (neighbour expansion)
  context_prefix text NOT NULL,                   -- 'Title > Section > Subsection'
  text          text NOT NULL,                    -- 300-450 tokens, max 512 (D-32)
  token_count   smallint NOT NULL,
  embedding     halfvec(1536) NOT NULL,           -- one operator-chosen model and dimension (D-62); halfvec halves HNSW RAM (D-78)
  tsv           tsvector GENERATED ALWAYS AS
                (to_tsvector('english', context_prefix || ' ' || text)) STORED,
  expires_at    timestamptz NOT NULL,             -- copy of articles.expires_at for filtering in one table
  UNIQUE (page_id, rev_id, ordinal)
);
CREATE INDEX chunks_hnsw ON chunks USING hnsw (embedding halfvec_cosine_ops);
CREATE INDEX chunks_fts  ON chunks USING gin (tsv);
CREATE INDEX chunks_exp  ON chunks (expires_at);
```

Retrieval (D-33, D-38, FR-20) filters expired chunks in the same table, so stale content is never used even before the purge runs:

```sql
WITH v AS (
  SELECT id, row_number() OVER (ORDER BY d) AS r FROM (
    SELECT id, embedding <=> $qvec AS d FROM chunks
    WHERE expires_at > now() ORDER BY d LIMIT 40) a),
f AS (
  SELECT id, row_number() OVER (ORDER BY s DESC) AS r FROM (
    SELECT id, ts_rank_cd(tsv, q) AS s FROM chunks, websearch_to_tsquery('english', $qtext) q
    WHERE tsv @@ q AND expires_at > now() ORDER BY s DESC LIMIT 40) b)
SELECT id, sum(1.0 / (60 + r)) AS rrf
FROM (SELECT * FROM v UNION ALL SELECT * FROM f) u
GROUP BY id ORDER BY rrf DESC LIMIT $k;
```

With a filter on an HNSW scan, fewer than `LIMIT` rows can come back; pgvector's iterative index scans address this and are on by default from pgvector 1.0 ([pgvector README](https://github.com/pgvector/pgvector)). Expired rows are at most about one day's worth (purge runs nightly), so the filter is cheap.

### 3.6 Run-to-collection links and evidence snapshots (D-38, D-52, ADR-011)

```sql
CREATE TABLE run_articles (               -- no FK to articles: survives purge and reset
  run_id     uuid NOT NULL REFERENCES runs,
  page_id    bigint NOT NULL,
  relation   text NOT NULL CHECK (relation IN
             ('added','reused','failed','skipped','retrieved','cited')),
  title      text NOT NULL,
  url        text NOT NULL,
  rev_id     bigint,
  reason     text,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, page_id, relation)
);
CREATE INDEX ON run_articles (page_id);   -- purge guard lookup

CREATE TABLE run_evidence (               -- every passage shown to an LLM in this run
  run_id       uuid NOT NULL REFERENCES runs,
  label        text NOT NULL,             -- 'E1'..'E40': what the writer cites
  chunk_id     bigint NOT NULL,           -- no FK (chunk may be purged later)
  page_id      bigint NOT NULL,
  rev_id       bigint NOT NULL,
  title        text NOT NULL,
  url          text NOT NULL,             -- canonical_url#anchor
  section_path text[] NOT NULL,
  text         text NOT NULL,
  first_query  text,
  score        real,
  created_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, label),
  UNIQUE (run_id, chunk_id)
);
```

The writer cites short labels (`E7`), not database ids. Labels are minted by code per run, which removes guessable ids from prompts and makes fabricated citations trivially detectable (the validator only accepts labels present in `run_evidence`).

### 3.7 Results and research map (FR-4, FR-11, FR-16, D-52, D-57)

```sql
CREATE TABLE answers (
  run_id              uuid PRIMARY KEY REFERENCES runs,
  interpretation      text,
  assumptions         jsonb NOT NULL DEFAULT '[]',
  other_interpretations jsonb NOT NULL DEFAULT '[]',   -- D-46
  body                jsonb NOT NULL,     -- validated claim-level document (sections -> claims -> citation numbers)
  gaps                jsonb NOT NULL,     -- [{sub_question_id, kind, detail}]
  summary             text NOT NULL,      -- 2 sentences, from the writer (research map, D-24)
  validation_report   jsonb NOT NULL,
  judge_verdict       jsonb,              -- detailed mode
  created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE answer_claims (              -- research map "key answer claims" (D-57)
  run_id          uuid NOT NULL REFERENCES runs,
  claim_no        int NOT NULL,
  sub_question_id text,
  text            text NOT NULL,
  is_key          boolean NOT NULL,       -- writer-flagged, max 5 per answer
  support         text,                   -- judge: supported | partial | unsupported
  citation_nos    int[] NOT NULL,
  PRIMARY KEY (run_id, claim_no)
);

CREATE TABLE citations (                  -- snapshot at answer time (D-52)
  run_id        uuid NOT NULL REFERENCES runs,
  citation_no   int NOT NULL,
  page_id       bigint NOT NULL,
  rev_id        bigint NOT NULL,
  title         text NOT NULL,
  url           text NOT NULL,            -- canonical_url#anchor
  permalink     text NOT NULL,            -- index.php?oldid=rev_id
  section_path  text[] NOT NULL,
  passage_text  text NOT NULL,            -- full cited chunk text
  evidence_label text NOT NULL,
  PRIMARY KEY (run_id, citation_no)
);
CREATE INDEX ON citations (page_id);

CREATE TABLE topics (                     -- per user, never shared (MU-1)
  id          uuid PRIMARY KEY,
  user_id     uuid NOT NULL REFERENCES users,
  label       text NOT NULL,
  norm_label  text NOT NULL,              -- lowercased, trimmed, singularized
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (user_id, norm_label)
);
CREATE TABLE run_topics (
  run_id   uuid NOT NULL REFERENCES runs,
  topic_id uuid NOT NULL REFERENCES topics,
  weight   real NOT NULL DEFAULT 1,
  PRIMARY KEY (run_id, topic_id)
);
CREATE TABLE research_maps (              -- cached generated maps (FR-16, on request)
  id           uuid PRIMARY KEY,
  user_id      uuid NOT NULL REFERENCES users,
  scope        text NOT NULL CHECK (scope IN ('chat','all')),
  chat_id      uuid,
  graph        jsonb NOT NULL,            -- nodes: chats, questions, articles, topics, claims (D-57)
  summary      text NOT NULL,
  source_max_run_created_at timestamptz NOT NULL,   -- staleness check
  model        text NOT NULL,
  generated_at timestamptz NOT NULL DEFAULT now()
);
```

Map node sources (D-57): chats from `chats`; questions from `runs` (+ `sub_questions`); cited articles from `citations` (title, URL); topics from `run_topics`/`topics`; key claims from `answer_claims WHERE is_key`. Topics, summary and key flags come from the writer's structured output, so no extra LLM call per run (proposal; `11-research-map/` owns the final design).

### 3.8 Delivery (FR-6, FR-9, FR-10, REL-4, D-54)

```sql
CREATE TABLE notifications (
  id                  uuid PRIMARY KEY,           -- client dedupe key (REL-4)
  run_id              uuid NOT NULL UNIQUE REFERENCES runs,
  user_id             uuid NOT NULL,
  status              text NOT NULL CHECK (status IN ('pending_browser','delivered_browser','pending_email',
                      'sending','pending_retry','delivered_email','failed','skipped')),
  browser_deadline_at timestamptz,
  acked_at            timestamptz,
  email_id            uuid,                       -- outbound_emails row once created
  attempts            int NOT NULL DEFAULT 0,
  last_error          text,
  created_at          timestamptz NOT NULL DEFAULT now(),
  delivered_at        timestamptz
);
CREATE INDEX ON notifications (browser_deadline_at) WHERE status = 'pending_browser';

CREATE TABLE outbound_emails (                    -- one SMTP outbox for all mail
  id              uuid PRIMARY KEY,
  user_id         uuid REFERENCES users,
  kind            text NOT NULL CHECK (kind IN ('verify_email','password_reset','run_finished','operator_alert')),
  to_address      citext NOT NULL,                -- verified address at creation time
  subject         text NOT NULL,
  body_text       text NOT NULL,
  body_html       text,
  status          text NOT NULL CHECK (status IN ('queued','sending','sent','retry_wait','failed')),
  attempts        int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  lease_owner     text,
  lease_expires_at timestamptz,
  last_error      text,
  created_at      timestamptz NOT NULL DEFAULT now(),
  sent_at         timestamptz
);
CREATE INDEX ON outbound_emails (next_attempt_at) WHERE status IN ('queued','retry_wait');
```

Verification and reset emails contain links with tokens; their `body_text` is deleted (set to a placeholder) once `sent`, so the outbox does not hold live tokens longer than needed.

### 3.9 Limits and operations

```sql
CREATE TABLE wiki_limiter (            -- token bucket, single row (concurrency-and-budgets.md 7)
  id smallint PRIMARY KEY CHECK (id = 1),
  tokens numeric NOT NULL, capacity numeric NOT NULL, refill_per_sec numeric NOT NULL,
  updated_at timestamptz NOT NULL, blocked_until timestamptz
);
CREATE TABLE wiki_permits (            -- 3 rows = 3 concurrent requests
  slot smallint PRIMARY KEY, holder text, run_id uuid, acquired_at timestamptz, lease_expires_at timestamptz
);
CREATE TABLE rate_counters (           -- fixed-window counters (SEC-5)
  subject text NOT NULL,               -- 'user:<id>', 'ip:<hash>', 'email:<hash>'
  bucket  text NOT NULL,               -- 'submit_min', 'login_15m', 'register_h' ...
  window_start timestamptz NOT NULL,
  count   int NOT NULL,
  PRIMARY KEY (subject, bucket, window_start)
);
CREATE TABLE service_flags (key text PRIMARY KEY, value jsonb NOT NULL, updated_at timestamptz NOT NULL);
  -- admission_paused (maintenance), spend_capped (D-55)
CREATE TABLE operator_audit (id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(),
  actor text NOT NULL, command text NOT NULL, args jsonb, result jsonb);
CREATE TABLE worker_heartbeats (worker_id text PRIMARY KEY, host text, version text,
  started_at timestamptz, last_seen_at timestamptz, active_runs int);
```

### 3.10 LangGraph checkpoint tables

Created by `PostgresSaver.setup()` (tables `checkpoint_migrations`, `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, indexes created `CONCURRENTLY`, `features.md` 1.1). We do not alter them. `thread_id = run_id::text`. State holds ids and short strings only (D-45, strict msgpack), never article or passage text (`pitfalls.md` 4.1, 3.8).

## 4. Migrations (Alembic)

| Rule | Detail |
|---|---|
| Tool | Alembic with hand-written SQL operations (`op.execute`), not autogenerate from ORM models. |
| When | One-shot `migrate` container in the deploy, before new api/worker containers start (OPS-1, D-56). Apps refuse to start if `alembic_version` is behind the code's expected head. |
| Extensions | `CREATE EXTENSION` in the first migration (needs a role with the right privilege, `07-deployment/`). |
| Checkpointer | A dedicated migration step calls sync `PostgresSaver.from_conn_string(url).setup()` on an autocommit connection (its `CREATE INDEX CONCURRENTLY` cannot run in a transaction). Re-run on every LangGraph checkpointer upgrade; never on app start (`pitfalls.md` 3.3). |
| Zero downtime | Expand-then-contract: add nullable columns and new tables first, deploy code that writes both, backfill, then drop old columns in a later release. |
| Large indexes | `CREATE INDEX CONCURRENTLY` in separate non-transactional revisions (Alembic `autocommit_block`). |
| Graph changes | New state fields `NotRequired`; bump `flow_version` on behaviour changes; before removing a node, check no paused run is at it (`pitfalls.md` 6.1). With the 3 h clarification TTL (D-53) and pre-search clarification, the window is short. |
| Embedding change | Changing embedding model or dimension is a new column + background re-embed, or a collection reset (FR-13). With the 7-day TTL (D-51), simply switching and letting old content expire is also acceptable. |

## 5. Idempotency and recovery

### 5.1 Idempotency map

| Operation | Key | Mechanism | On repeat |
|---|---|---|---|
| Submit run (FR-1) | `(user_id, request_id)` | Unique index, `INSERT ... ON CONFLICT DO NOTHING` | Same fingerprint: `200` existing run; different: `409` |
| Chat auto-create with first run | Run's `(user_id, request_id)` | Chat insert in the same transaction; rolled back on conflict | No orphan chats |
| Event write (FR-5) | `(run_id, event_key)` | Conditional `seq` allocation (3.3) | No duplicate, no gap |
| Search / lookup spend (NFR-3) | `(run_id, kind, unit_key)` | Ledger row committed before the HTTP call | Cached `result` returned, or same unit re-attempted, never a new unit |
| Fetch spend | `(run_id, 'fetch', page_id)` | Same | Same |
| Ingestion (NFR-2) | `articles.page_id` | Claim row with lease | Second claimant waits and reuses |
| LLM spend | `(run_id, call_key)` | `llm_usage` reservation | A re-run node makes a new call (real cost, counted honestly) |
| Answer, claims, citations | `run_id` / `(run_id, n)` | Primary keys; `finalize` is one transaction guarded by `status = 'running'` | Second finalize is a no-op |
| Clarification reply | `run_id` + open status | Conditional update | Same answer `200`; different `409` |
| Notification | `run_id` unique; client dedupes by `notifications.id` | Outbox | At-least-once (REL-4) |
| Email | `outbound_emails.id` as `Message-ID` | Lease + status | Possible duplicate email after a crash between SMTP accept and commit (accepted) |
| Verification / reset link | token hash, `used_at` | Single use | Second click: "already verified" / "link used" |

### 5.2 Crash recovery procedure (REL-2)

Runs automatically; no operator action needed.

1. **Worker dies.** Its runs keep `status = 'running'` with a lease that stops being renewed.
2. **Detection.** The maintenance leader checks every 10 s for `status = 'running' AND lease_expires_at < now()` (`runs_leases` index). Leases are 60 s, renewed every 15 s, so detection takes 60 to 70 s.
3. **Re-queue.** One transaction per run: add the elapsed segment to `active_ms`, clear the lease, set `status = 'queued'`, `queued_reason = 'resume_crash'`, keep `queue_ts`, write event `run.interrupted`. If `attempts >= 3`, mark `failed` with `crash_loop` instead (a poison run must not crash workers forever).
4. **Re-admit.** The admission loop picks it first (oldest `queue_ts`) when caps allow.
5. **Resume.** The runner calls `graph.astream(None, config)` (or `Command(resume=...)` if the run was resuming a clarification). If `aget_tuple` returns nothing (crash before the first checkpoint, `pitfalls.md` 6.9), it starts from the stored input.
6. **Re-run of the interrupted node.** Completed super-steps are not repeated. The node that was running re-runs from its start (`features.md` 1.3):
   - search/lookup/fetch: ledger returns the existing unit; if `state = 'reserved'` with no result, the outcome is unknown and the same unit is attempted again (no new budget);
   - ingestion claim: the expired claim is re-taken;
   - events: same `event_key`, no duplicates;
   - LLM call: re-issued (extra cost recorded in `llm_usage`, counted against the cost cap).
7. **Orphaned resources.** Expired `wiki_permits` and `outbound_emails` leases are reclaimed by their own lease checks.
8. **API process dies.** Nothing to recover: SSE clients reconnect to another replica (or the restarted one) with `Last-Event-ID`.
9. **Postgres restarts.** All processes reconnect with backoff; in-flight transactions roll back; the runner's next checkpoint write fails and the node raises, the run's lease is not renewed and the leader re-queues it after restart. `LISTEN` connections re-subscribe and every SSE subscriber re-reads.

### 5.3 Paused runs after a deploy

A run in `awaiting_clarification` holds only a checkpoint (D-53). If the new graph cannot load it (`flow_version` unsupported or a deserialization error), the runner deletes the thread and restarts the run from `runs.question` with the stored clarification answer injected into the initial state. In detailed mode clarification happens before any search or fetch (D-35), so the ledger holds at most free lookups and nothing billable is lost. Fast-mode clarification position is eval-decided (D-65); if it comes after the first search, the restarted run keeps that search counted in the ledger (unit keys are deterministic, so it is not charged twice) and reuses any articles already ingested. The event `run.resumed` notes "restarted after an update".

## 6. Retention and background jobs

All jobs run on the maintenance leader (single writer), in small batches with `FOR UPDATE SKIP LOCKED` so they never block runs.

| Job | Schedule | What | Decision |
|---|---|---|---|
| Lease sweeper | every 10 s | Re-queue expired running runs (5.2) | REL-2 |
| REL-5 timeout | every 10 s | `failed / timeout` for runs over the active-time limit; signal owner to cancel | REL-5 |
| Clarification expiry | every 60 s | `cancelled / inactivity_timeout`, delete checkpoint thread, notification row | D-53, FR-21 |
| Browser ACK deadline | every 5 s | `pending_browser -> pending_email` + email row | FR-10 |
| Email dispatcher | every 5 s (all workers, `SKIP LOCKED`) | Send due `outbound_emails` | REL-4, D-54 |
| Index purge | nightly 03:00 UTC + once at leader start | Purge expired articles (6.1) | D-51, FR-20 |
| Checkpoint prune | nightly | `adelete_thread` for runs with `finished_at < now() - 30 days`, batches of 100 | D-49 |
| Ledger result prune | nightly, with checkpoint prune | Set `budget_ledger.result = NULL` for the same runs (only needed for resume) | D-49 |
| Auth cleanup | hourly | Delete expired, used verification and reset tokens older than 7 days; delete auth sessions expired over 30 days ago | D-54 |
| Rate counter cleanup | hourly | Delete windows older than 2 days | SEC-5 |
| Daily spend roll-over | 00:00 UTC | New `daily_spend` row, clear `spend_capped`, wake admission | D-55 |
| Invariant check | every 5 min | `state-machine.md` 2.4; alert on violation | OPS-3 |

Kept indefinitely (history and research map, D-24, D-49): `runs`, `run_events`, `answers`, `answer_claims`, `citations`, `run_articles`, `run_evidence`, `sub_questions`, `topics`, `run_topics`, `notifications`, sent `outbound_emails` metadata, `llm_usage`. Account deletion and personal-data retention are not designed in v1 (Open questions 1).

### 6.1 Index purge procedure (D-51, FR-20)

```sql
-- in a loop, until no rows:
BEGIN;
SELECT page_id FROM articles a
WHERE a.status = 'ready' AND a.expires_at < now()
  AND NOT EXISTS (
    SELECT 1 FROM run_articles ra JOIN runs r ON r.id = ra.run_id
    WHERE ra.page_id = a.page_id
      AND r.status IN ('queued','running','awaiting_clarification'))
ORDER BY a.expires_at
LIMIT 100
FOR UPDATE OF a SKIP LOCKED;
DELETE FROM chunks          WHERE page_id = ANY($ids);
DELETE FROM sections        WHERE page_id = ANY($ids);
DELETE FROM article_sources WHERE page_id = ANY($ids);
UPDATE articles SET status = 'purged', purged_at = now(), chunk_count = 0
WHERE page_id = ANY($ids);
COMMIT;
```

- Slim record kept: `page_id`, `title`, `canonical_url`, `rev_id`, `ingested_at`, `purged_at` (D-51).
- Linked to a non-terminal run: skipped this night, picked up after the run ends.
- Races with reuse, retrieval and re-ingestion are covered in `concurrency-and-budgets.md` 4.4. Even if a race slipped through, in-flight runs only ever use `run_evidence` snapshots for writing and validation, and answers use `citations` snapshots (D-52).
- After large purges, autovacuum handles bloat; a weekly `REINDEX INDEX CONCURRENTLY chunks_hnsw` is optional if recall drifts (measure first).

## 7. Collection reset (FR-13, D-26)

Operator CLI only. No HTTP endpoint.

```text
wikiwoowoo collection reset [--force] [--wait SECONDS] [--yes]
```

1. Write `operator_audit` row (actor = OS user from SSH, args).
2. Set `service_flags.admission_paused = {reason: "collection_reset"}`. New runs still queue; none are admitted.
3. Count `running` runs. If zero, continue. Otherwise:
   - without `--force`: wait up to `--wait` (default 0) for them to finish; if any remain, clear the flag and exit non-zero with the list (D-26: refuse while runs are active);
   - with `--force`: mark them `failed / collection_reset` (with notification rows) and signal owners to cancel.
4. One transaction: `TRUNCATE chunks, sections, article_sources, articles;` (no other table has an FK to these, by design, so `TRUNCATE` does not cascade into history).
5. Clear `admission_paused`; `pg_notify('wk_queue')`.
6. Print counts before and after.

History survives because `run_articles`, `run_evidence`, `citations` and `answer_claims` are snapshots without FKs to the collection (FR-13 "without touching run history"). Paused runs are unaffected (they have spent no fetch and hold no evidence yet).

An `article purge <page_id>` CLI that deletes a single article (for example a vandalized revision found in the collection) uses the same steps on one row (D-70).

## 8. Backup implications (OPS-2)

Owned by `07-deployment/`; architecture facts that shape it:

| Fact | Consequence |
|---|---|
| Everything durable is in one Postgres database (tracing is external on Langfuse Cloud, D-72) | One backup covers the entire app; no local ClickHouse, MinIO, or Langfuse DB to back up |
| The collection is bounded by the 7-day TTL (D-51) | Collection size stays roughly "one week of distinct articles"; it is also re-creatable from Wikipedia, so it could be excluded from backups (`pg_dump --exclude-table-data`) to shrink them |
| Checkpoints are bulky and short-lived (30 days) | Excluding them from logical backups is acceptable; a restored run without a checkpoint restarts from input (5.2 step 5) |
| History, identity and results are the irreplaceable data | Must be in every backup |
| Restore to an earlier point | Runs `running` at backup time have stale leases and are re-queued automatically; some notifications may be re-sent (at-least-once); Wikipedia work after the restore point is simply redone |
| Tokens in the backup | Only hashes (refresh, personal, verification, reset); `password_hash` is argon2id. Backups still contain email addresses and questions (personal data): encrypt at rest |

Rough sizes (estimates): with `halfvec(1536)` (D-78), a chunk is about 1.6 KB text + 3.1 KB embedding (`2 x 1536 + 8` bytes, [pgvector](https://github.com/pgvector/pgvector)) + roughly 1.15 GB HNSW index at 150k chunks (halved vs `vector(1536)`); an article of 30 chunks is about 0.3 MB with indexes, plus 0.1 to 0.4 MB gzipped raw HTML. 5,000 live articles (one busy week) is about 2 to 2.5 GB. Run history is small by comparison (tens of KB per run, mostly `run_events` and `run_evidence`).

## Open questions

1. Account deletion and data export (GDPR-style requests) are not designed. Is the service expected to serve users in jurisdictions that require them at launch?
2. Should `run_evidence.text` (full passages for every retrieved chunk, not only cited ones) be kept forever, or pruned to cited passages after 30 days like checkpoints? Keeping it makes the "internal thoughts" drop-downs replayable forever.
3. Will the existing Postgres on the VPS allow `CREATE EXTENSION vector` (version 0.8+ or 1.0) and enough `max_connections`? Needs confirming before `07-deployment/`.
4. Should topics be normalized across users for operator analytics? This design keeps them per user only (MU-1).

## Decisions needed

No open decisions in this doc.

### Resolved at checkpoint 2

| # | Question | Resolution |
|---|---|---|
| 1 | Where do evidence and citation snapshots come from? | At retrieval into `run_evidence`, and copied into `citations` at answer time (D-70, D-52) |
| 2 | Embedding model for the shared collection | One operator-chosen model (Gemini or OpenAI, picked by `05-performance/`), D-62; recorded on each run |
| 3 | Single-article purge CLI | Yes (D-70) |
| 4 | Exclude collection and checkpoints from logical backups | Yes (D-70) |
