# Database operations

Status: draft v0.1 (2026-12-21). Owner: wave 3, deployment and operations.

Requirements: OPS-1, OPS-2, OPS-3, REL-1, REL-2, SEC-1, SEC-4, FR-12, FR-13, FR-20, FR-21, NFR-1, NFR-2. Decisions: D-04, D-05, D-26, D-43, D-44, D-45, D-49, D-51, D-52, D-53, D-56, D-62, D-70.

Inputs: `topology.md`, `compose-and-config.md`, `../01-architecture/persistence-and-recovery.md`, `../01-architecture/concurrency-and-budgets.md` 9, `../05-performance/embeddings-benchmark-plan.md` 4, ADR-002, ADR-009, ADR-011.

WikiWooWoo stores all durable application state—identity, chats, runs, events, ledgers, checkpoints, and the 7-day shared pgvector collection—in a dedicated database (`wikiwoowoo`) on the user's **existing PostgreSQL server** (D-04, D-44). Langfuse runs its own separate Postgres container (`topology.md` section 4) so it never competes for connections or backup space on the shared cluster.

## 1. Preparing the existing Postgres

### 1.1 Supported versions

| Component | Minimum | Recommended | Why |
|---|---|---|---|
| PostgreSQL | 15 | 16 or 17 | Matches pgvector 1.0 support (`topology.md` Sources); dev/CI uses `pgvector/pgvector:pg<same major>` (D-05) |
| `pgvector` | 0.8.0 | 1.0.x | `halfvec` (since 0.7), iterative HNSW index scans for filtered `expires_at > now()` queries (since 0.8; on by default in 1.0, `persistence-and-recovery.md` 3.5) |
| `citext` | bundled (`postgresql-contrib`) | bundled | Case-insensitive `users.email` (`persistence-and-recovery.md` 2) |

### 1.2 Installing pgvector without disturbing the existing site

Installing the `pgvector` shared library package adds files under `/usr/share/postgresql/<major>/extension/` and `/usr/lib/postgresql/<major>/lib/vector.so`. It does **not** restart PostgreSQL or touch existing databases.

| Existing Postgres host | Install step | Restart needed? |
|---|---|---|
| Debian / Ubuntu apt package (PGDG repo) | `sudo apt-get update && sudo apt-get install -y postgresql-<major>-pgvector` | No |
| Docker container (another Compose project) | Switch its image from `postgres:<major>` to `pgvector/pgvector:pg<major>` (same major, same `PGDATA`) | Brief container recreate (~5 s) |
| Managed Postgres | Enable `vector` in the provider's allowed-extensions list | Provider-dependent |

Verify availability as the cluster superuser (`postgres`):

```sql
SELECT name, default_version, installed_version
FROM pg_available_extensions
WHERE name IN ('vector', 'citext');
```

Optional but strongly recommended on the cluster: add `pg_stat_statements` to `shared_preload_libraries` during the same maintenance window used to raise `max_connections` (section 3.1) so slow-query diagnostics work without guesswork.

### 1.3 Creating the database and extensions

Run once as the cluster superuser (`postgres`) before the first deploy:

```sql
-- Dedicated database isolated from the existing site
CREATE DATABASE wikiwoowoo
  ENCODING 'UTF8'
  LC_COLLATE 'C.UTF-8'
  LC_CTYPE 'C.UTF-8'
  TEMPLATE template0;

\c wikiwoowoo

-- Lock down default public schema creation (already default on PG 15+, explicit for safety)
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- Install extensions as superuser so wk_migrate never needs SUPERUSER (compose-and-config.md 5)
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS citext;
```

## 2. Roles, privileges, and network access

Three dedicated roles separate runtime DML, deploy-time DDL, and read-only backups (SEC-4, `compose-and-config.md` 5). None of them is a `SUPERUSER`, `CREATEDB`, or `CREATEROLE`, and none has access to the existing site's databases.

| Role | Used by | Privileges on `wikiwoowoo` | Connection limit (cap 10 / cap 50) | Statement / idle-tx timeouts |
|---|---|---|---|---|
| `wk_migrate` | `migrate` one-shot, `cli` (`reset`, `purge`, `audit`) | Owns schema `public` (or `wk`) objects; DDL, `CREATE INDEX CONCURRENTLY`, `TRUNCATE` (for FR-13 reset), DML | 4 / 4 | `statement_timeout = '300s'`, `idle_in_transaction_session_timeout = '60s'` |
| `wk_app` | `api`, `worker` | `SELECT, INSERT, UPDATE, DELETE` on all tables; `USAGE, SELECT` on sequences; `LISTEN`/`NOTIFY` and advisory locks. **No DDL, no `TRUNCATE`.** | 48 / 125 | `statement_timeout = '15s'` (api overrides to `5s`, ingestion/purge to `30s`), `idle_in_transaction_session_timeout = '30s'` |
| `wk_backup` | Host cron `pg_dump`, pre-deploy dump | `SELECT` on all tables and sequences (read-only); no writes | 2 / 2 | `statement_timeout = '0'`, `idle_in_transaction_session_timeout = '60s'` |
| `wk_monitor` (optional) | `postgres_exporter` if monitoring profile enabled | `GRANT pg_monitor TO wk_monitor;` (read-only stats views, no table data) | 2 / 2 | `statement_timeout = '5s'` |

Why per-role `CONNECTION LIMIT` matters on a shared server: a bug or runaway container loop in WikiWooWoo hits `wk_app`'s ceiling first and can **never** exhaust `max_connections` for the user's existing site.

### 2.1 Bootstrap SQL (illustrative)

```sql
-- Run as postgres on database wikiwoowoo
CREATE ROLE wk_migrate LOGIN PASSWORD '<32+ char scram secret>' CONNECTION LIMIT 4;
CREATE ROLE wk_app     LOGIN PASSWORD '<32+ char scram secret>' CONNECTION LIMIT 48;
CREATE ROLE wk_backup  LOGIN PASSWORD '<32+ char scram secret>' CONNECTION LIMIT 2;

REVOKE ALL ON DATABASE wikiwoowoo FROM PUBLIC;
GRANT CONNECT ON DATABASE wikiwoowoo TO wk_migrate, wk_app, wk_backup;

GRANT USAGE, CREATE ON SCHEMA public TO wk_migrate;
GRANT USAGE         ON SCHEMA public TO wk_app, wk_backup;

-- Future tables and sequences created by Alembic / PostgresSaver.setup() inherit these grants
ALTER DEFAULT PRIVILEGES FOR ROLE wk_migrate IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO wk_app;
ALTER DEFAULT PRIVILEGES FOR ROLE wk_migrate IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO wk_app;
ALTER DEFAULT PRIVILEGES FOR ROLE wk_migrate IN SCHEMA public
  GRANT SELECT ON TABLES TO wk_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE wk_migrate IN SCHEMA public
  GRANT SELECT ON SEQUENCES TO wk_backup;

ALTER ROLE wk_app     SET statement_timeout = '15s';
ALTER ROLE wk_app     SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE wk_migrate SET statement_timeout = '300s';
ALTER ROLE wk_migrate SET idle_in_transaction_session_timeout = '60s';
ALTER ROLE wk_backup  SET statement_timeout = '0';
ALTER ROLE wk_backup  SET idle_in_transaction_session_timeout = '60s';
```

Verify `password_encryption = scram-sha-256` in `postgresql.conf` before creating roles so passwords are never stored as legacy `md5`.

### 2.2 Host access (`postgresql.conf` and `pg_hba.conf`)

When Postgres runs as a host package and app containers sit on the fixed Docker bridge subnet `172.30.0.0/24` (`topology.md` section 5):

- In `postgresql.conf`: set `listen_addresses = 'localhost, 172.30.0.1'` (or the host bridge gateway IP; **never** `'*'` unless explicitly firewalled and required by another service).
- In `pg_hba.conf`: restrict WikiWooWoo roles to the `wikiwoowoo` database and the fixed bridge subnet only:

```text
# WikiWooWoo containers on wk_app bridge (topology.md 5)
hostssl wikiwoowoo  wk_app      172.30.0.0/24  scram-sha-256
hostssl wikiwoowoo  wk_migrate  172.30.0.0/24  scram-sha-256
# Host cron backups over local Unix socket or loopback
local   wikiwoowoo  wk_backup                  scram-sha-256
hostssl wikiwoowoo  wk_backup   127.0.0.1/32   scram-sha-256
```

If host Postgres does not have `ssl = on`, either enable self-signed local TLS (recommended) or use `host` strictly on the local bridge `172.30.0.0/24` (traffic never leaves the host kernel). Changing `pg_hba.conf` needs only `SELECT pg_reload_conf();` (no restart); changing `listen_addresses` needs a Postgres restart (combine with `max_connections` below).

## 3. Connections, memory, and HNSW tuning

### 3.1 Connection budget (no PgBouncer, D-44)

From `topology.md` section 7.4 (with Langfuse on its own Postgres container):

| Consumer | Cap 10 (1 api, 1 worker) | Cap 50 (2 api, 3 workers) | Notes |
|---|---|---|---|
| `api` (`app` pool 10 + 1 `LISTEN`) | 11 | 22 | SSE streams hold 0 connections while idle (`overview.md` 7.3) |
| `worker` (`app` 15 + checkpointer 15 + 1 `LISTEN` + 1 leader lock) | 32 | 96 | Checkpointer pool uses `autocommit=True` (`pitfalls.md` 3.4) |
| `migrate`, `cli`, `wk_backup` | 6 | 6 | Short-lived one-shots |
| Headroom (`psql`, `wk_monitor`) | 10 | 10 | |
| **WikiWooWoo subtotal** | **59** | **134** | Enforced via per-role `CONNECTION LIMIT` |
| Existing site (ask user) | `E` | `E` | Must fit alongside ours |
| **Recommended `max_connections`** | **>= `max(150, 70 + E)`** | **>= `max(200, 150 + E)`** | Also keep `superuser_reserved_connections = 5` |

Changing `max_connections` requires a **PostgreSQL restart**, which briefly interrupts the user's existing site (~3–10 s). Schedule one maintenance window before launch to apply `listen_addresses`, `max_connections`, `shared_buffers`, and `shared_preload_libraries = 'pg_stat_statements'` together.

**Keep-alives for long-lived connections:** `LISTEN` and the maintenance leader's session advisory lock (`ADR-009`) stay open indefinitely. Configure client-side TCP keepalives in `DATABASE_URL` (`keepalives=1&keepalives_idle=30&keepalives_interval=10&keepalives_count=3`) so a dropped socket is detected within 60 s and triggers leader failover or `LISTEN` reconnect.

### 3.2 Cluster memory and WAL tuning

Values below represent the shared cluster's tuning assuming a 16 GB VPS at launch (cap 10, ~3–4 GB Postgres share) or 32 GB VPS at cap 50 (~6–8 GB Postgres share) (`topology.md` 7.2). Re-check against the existing site's workload before applying:

| Parameter | Cap 10 (16 GB box) | Cap 50 (32 GB box) | Why |
|---|---|---|---|
| `shared_buffers` | `1536MB` (1.5 GB) | `4GB` | Keeps hot metadata and HNSW upper layers resident without starving Langfuse/OS page cache |
| `effective_cache_size` | `3GB` | `8GB` | Planner hint for index scans (does not allocate RAM) |
| `work_mem` | `16MB` | `32MB` | Keeps hybrid RRF sorts and `ts_rank_cd` in memory; multiplied by concurrent queries |
| `maintenance_work_mem` | `512MB` | `1GB` | Keeps HNSW builds and `REINDEX CONCURRENTLY` in memory (`embeddings-benchmark-plan.md` 4) |
| `random_page_cost` | `1.1` | `1.1` | NVMe/SSD VPS; prevents planner from avoiding HNSW/GIN indexes |
| `effective_io_concurrency` | `200` | `200` | SSD parallel read-ahead |
| `checkpoint_completion_target` | `0.9` | `0.9` | Smooths write spikes during ingestion bursts and nightly purges |
| `max_wal_size` | `2GB` | `4GB` | Reduces checkpoint frequency during batch chunk inserts and purges |
| `log_min_duration_statement` | `500ms` | `500ms` | Logs slow queries (without logging parameter values on sensitive auth queries—disable `log_parameter_max_length` or log at `500ms` where auth queries take < 5 ms) |

### 3.3 pgvector HNSW tuning and maintenance

Aligned with `../05-performance/embeddings-benchmark-plan.md` section 4 (one embedding model for the whole collection, D-62):

| Setting | Value | Scope | Rationale |
|---|---|---|---|
| Column type | `halfvec(1536)` + `halfvec_cosine_ops` (recommended; fallback `vector(1536)`) | Migration DDL | Halves vector + HNSW memory: **~1.15 GB** vs ~2.3 GB at 150k chunks (cap 50, 7-day TTL) and ~3.1 GB vs ~6.1 GB at 400k chunks |
| Index build params | `WITH (m = 16, ef_construction = 64)` | `CREATE INDEX chunks_hnsw` | Good recall/RAM balance for 45k–150k live chunks; re-evaluated in benchmark Stage A |
| `hnsw.ef_search` | `64` | `SET LOCAL` inside retrieval transaction | Default `40` under-returns when filtering `expires_at > now()` with `LIMIT 40` |
| `hnsw.iterative_scan` | `relaxed_order` | `SET LOCAL` inside retrieval transaction | Continues traversing graph when expired rows are skipped; default in pgvector 1.0, set explicitly so pgvector 0.8 matches |
| `chunks_fts` | `GIN (tsv)` with `fastupdate = on` (default) | DDL | Fast inserts on ingestion; pending list flushed by autovacuum |

**Handling HNSW delete churn under the 7-day TTL (D-51):**
Nightly purges delete ~1/7 of the collection every day. In pgvector's HNSW index, deleted tuples are reclaimed by `VACUUM` (marking graph slots reusable), but sustained heavy delete/insert cycles can gradually inflate index size or soften recall over weeks.

- **Do not** run a blind nightly `REINDEX` (it doubles index RAM and disk during build).
- **Do** monitor weekly:
  1. HNSW index size vs live chunk count (`pg_relation_size('chunks_hnsw') / NULLIF(live_chunks, 0)`). Expected: ~4.7 KB/chunk for `halfvec(1536)`, ~9.5 KB/chunk for `vector(1536)`.
  2. HNSW buffer cache hit ratio (`pg_statio_user_indexes` for `chunks_hnsw`): target **> 99%**. Dropping below 95% means the index no longer fits in RAM and latency will spike.
- **Trigger for `REINDEX INDEX CONCURRENTLY chunks_hnsw`:** run manually (or via a guarded weekly maintenance check) only when index bytes per live chunk exceed **2x** the baseline or retrieval p95 regresses > 50% at constant chunk count. Ensure free disk >= 2x index size and `maintenance_work_mem >= 512MB` before running.

### 3.4 Per-table autovacuum overrides

Postgres's default `autovacuum_vacuum_scale_factor = 0.2` (20%) is too lazy for high-churn small and medium tables, causing dead-tuple bloat and slower index scans on the queue, limiter, and HNSW tables. Set per-table overrides in Alembic migrations:

| Table | Override | Why |
|---|---|---|
| `chunks`, `sections`, `article_sources` | `autovacuum_vacuum_scale_factor = 0.05`, `autovacuum_analyze_scale_factor = 0.02` | Nightly 7-day purge deletes large batches; timely vacuum reclaims HNSW slots and keeps planner stats accurate |
| `runs`, `checkpoints`, `checkpoint_writes` | `autovacuum_vacuum_scale_factor = 0.05`, `autovacuum_vacuum_threshold = 50` | Frequent lease/phase updates on `runs`; nightly 30-day checkpoint prune |
| `wiki_limiter`, `wiki_permits`, `worker_heartbeats` | `autovacuum_vacuum_scale_factor = 0.0`, `autovacuum_vacuum_threshold = 200`, `fillfactor = 70` | Tiny hot-updated tables (1–3 rows); `fillfactor = 70` enables HOT updates and prevents heap bloat |
| `rate_counters`, `outbound_emails` | `autovacuum_vacuum_scale_factor = 0.05` | Hourly cleanup and status transitions |

## 4. Retention, purge, and maintenance jobs

All scheduled database maintenance runs inside the single elected **maintenance leader** worker (`ADR-009`, `persistence-and-recovery.md` section 6) using small batches and `FOR UPDATE SKIP LOCKED` so active runs are never blocked.

| Job | Cadence | Tables touched | Rule / retention | Failure impact |
|---|---|---|---|---|
| Lease sweeper | Every 10 s | `runs`, `llm_usage`, `wiki_permits`, `outbound_emails` | Re-queues running runs with `lease_expires_at < now()` (max 3 attempts -> `crash_loop`) | Delayed crash recovery (alert `MaintenanceJobMissed` at 2 min) |
| REL-5 timeout | Every 10 s | `runs`, `notifications` | Fails runs exceeding fast 5 min / detailed 15 min active time (D-66) | Stuck runs hold slots |
| Clarification expiry | Every 60 s | `runs`, `clarifications`, checkpoints, `notifications` | Ends paused runs past `CLARIFICATION_TTL` (3 h, D-53); deletes checkpoint thread | Paused runs linger past 3 h |
| Browser ACK deadline | Every 5 s | `notifications`, `outbound_emails` | Promotes un-ACKed rows past 30 s to email outbox (FR-10) | Delayed fallback emails |
| Index TTL purge | Nightly 03:00 UTC + leader startup | `chunks`, `sections`, `article_sources`, `articles` | Deletes content where `status = 'ready' AND expires_at < now()` and no non-terminal run is linked; keeps slim `articles` row (`status = 'purged'`, D-51) | Disk grows; retrieval still filters `expires_at > now()` (FR-20) |
| Checkpoint + ledger result prune | Nightly 03:30 UTC | `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `budget_ledger` | `adelete_thread` and clears `budget_ledger.result = NULL` for runs finished > 30 days ago (D-49) | Checkpoint table bloat |
| Auth & rate cleanup | Hourly | `email_verifications`, `password_resets`, `auth_sessions`, `rate_counters` | Drops tokens > 7 d old, sessions expired > 30 d ago, rate windows > 2 d old; scrubs sent verification/reset email bodies | Minor table growth |
| Daily spend roll-over | 00:00 UTC | `daily_spend`, `service_flags` | Opens new UTC day row, clears `spend_capped`, wakes admission (D-55, D-67) | Service stays paused after midnight (critical) |
| Invariant check | Every 5 min | All core tables | Checks invariants `I1..I11` (`state-machine.md` 2.4) | Silent corruption undetected |

### 4.1 Indefinitely retained data and growth planning

Per D-24, D-49, and D-52, user history and research-map data are kept indefinitely: `users`, `chats`, `runs`, `run_events`, `answers`, `answer_claims`, `citations`, `run_articles`, `run_evidence`, `sub_questions`, `topics`, `run_topics`, `research_maps`, `notifications`, `llm_usage`, `operator_audit`.

- Estimated footprint: **~40–60 KB per run** (~15–25 KB `run_evidence` + ~10–15 KB `run_events` + ~10–15 KB `answers`/`citations`/`llm_usage`).
- At 1,000 runs/day: ~18–22 GB/year of history (compressed logical backup ~4–6 GB/year).
- Watchpoint: `run_evidence.text` is the largest permanent column (open question 2 in `persistence-and-recovery.md`: whether to prune non-cited passages after 30 days while keeping cited `citations.passage_text` forever).

### 4.2 Operator CLI database commands

All destructive or administrative collection operations run through `docker compose run --rm cli ...` (mounted with `db_migrate_url`, logged to `operator_audit`):

| Command | Purpose | Safety guard |
|---|---|---|
| `wikiwoowoo collection reset [--wait N] [--force] [--yes]` | Empties `chunks`, `sections`, `article_sources`, `articles` (FR-13, D-26) | Pauses admission; refuses if runs active unless `--force`; history & snapshots untouched |
| `wikiwoowoo article purge <page_id> [--yes]` | Removes one vandalized/bad article from the collection (D-70, T8) | Respects active-run lock; slim row marked `purged` |
| `wikiwoowoo db stats` | Prints table sizes, live/expired chunk counts, HNSW bytes/chunk, cache hit ratio, connection counts | Read-only |

Switching `EMBEDDING_MODEL` (D-62) uses `collection reset` + config change + restart in a brief maintenance window (`embeddings-benchmark-plan.md` section 6).

## 5. Backups, exclusions, and restore drills (OPS-2, D-70)

### 5.1 What is backed up vs excluded (D-70)

Logical dumps use `pg_dump --format=custom` so schema DDL for **every** table is always captured, while data for rebuildable/ephemeral tables is excluded with `--exclude-table-data` (D-70, `persistence-and-recovery.md` section 8):

| Table group | Schema in dump? | Data in dump? | Why |
|---|---|---|---|
| Identity, chats, runs, events, answers, claims, citations, `run_articles`, `run_evidence`, `sub_questions`, topics, `research_maps`, notifications, `outbound_emails`, `budget_ledger`, `llm_usage`, `daily_spend`, `service_flags`, `operator_audit`, `alembic_version`, `checkpoint_migrations` | Yes | **Yes** | Irreplaceable user history, auth, billing/audit, and citation snapshots (D-52) |
| `wiki_limiter`, `wiki_permits` | Yes | **Yes** | Tiny (1 + 3 rows) singleton/slot seed rows; including them avoids booting a restored DB without permits (app startup also upserts missing seed rows defensively) |
| Shared collection (`articles`, `article_sources`, `sections`, `chunks`) | Yes | **No (`--exclude-table-data`)** | 7-day TTL cache rebuildable from Wikipedia (D-51, D-70); no FKs point into these tables; keeps dumps small (~tens of MB instead of 3–4 GB) |
| LangGraph checkpoints (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`) | Yes | **No (`--exclude-table-data`)** | 30-day short-lived resume state (D-49, D-70); restored in-flight runs restart cleanly from stored `runs.question` |
| Ephemeral counters (`rate_counters`, `worker_heartbeats`) | Yes | **No (`--exclude-table-data`)** | Recreated automatically on traffic/startup |

### 5.2 Backup tool and schedule

| Option | Pros | Cons | Verdict |
|---|---|---|---|
| **Daily `pg_dump -Fc` (with D-70 exclusions) + `restic` to offsite S3-compatible bucket** | One tool handles client-side AES-256 encryption, deduplication, retention pruning, and `restic check` integrity verification; simple cron; works identically on a shared host Postgres without touching the existing site's WAL config | RPO up to 24 h (or 6 h if run 4x/day); no second-level PITR | **Recommended at launch** |
| `pg_dump -Fc` piped through `age` encryption + `rclone` to S3 | Minimal dependencies; transparent standalone `.dump.age` files | Must script retention pruning and integrity checks manually | Good lightweight alternative |
| `pgBackRest` / `WAL-G` continuous WAL archiving | Near-zero RPO (PITR to any second) | Cluster-wide configuration (archives the existing site's WAL too, requires `archive_mode = on` + Postgres restart + more offsite storage and ops complexity) | Consider later if RPO < 1 h is required |

Schedule and storage:

- **Timing:** Host cron at **04:00 UTC** daily (1 hour after the 03:00 UTC index purge and 03:30 UTC checkpoint prune; runs as root invoking `pg_dump` with `wk_backup` credentials from `/root/.pgpass` mode `0600`).
- **Pre-deploy dump:** `deploy.sh` runs the same dump script before any migration marked `contract` (`compose-and-config.md` 6).
- **Local staging:** `/var/backups/wikiwoowoo/` (root `0700`) keeps the last **2** local dumps for fast rollback; older local files deleted after verified upload.
- **Offsite retention (restic `forget --prune`):** 7 daily, 4 weekly, 6 monthly snapshots in an S3-compatible bucket (Backblaze B2, Cloudflare R2, or Hetzner Object Storage) with separate write-only/bucket-scoped credentials.
- **Encryption key:** `RESTIC_PASSWORD` stored in `/root/.config/wikiwoowoo-backup.env` (`0600`) **and** in the operator's password manager (never inside the offsite bucket or `/opt/wikiwoowoo/secrets/`). Backups contain personal data (emails, questions, answers) and must always be encrypted before leaving the VPS (`persistence-and-recovery.md` 8).
- **Dead man's switch:** On exit 0 (after `restic backup` + weekly `restic check --read-data-subset=5%`), cron pings `BACKUP_HEARTBEAT_URL` (`topology.md` 2, `observability-and-alerts.md` 5). Missing ping > 26 h triggers an alert.

Illustrative `pg_dump` flags (wrapped in `/usr/local/sbin/wk-backup.sh`, `set -euo pipefail`):

```bash
pg_dump --format=custom --compress=6 --no-owner --no-privileges \
  --dbname="postgresql://wk_backup@127.0.0.1:5432/wikiwoowoo" \
  --exclude-table-data='public.articles' \
  --exclude-table-data='public.article_sources' \
  --exclude-table-data='public.sections' \
  --exclude-table-data='public.chunks' \
  --exclude-table-data='public.checkpoints' \
  --exclude-table-data='public.checkpoint_blobs' \
  --exclude-table-data='public.checkpoint_writes' \
  --exclude-table-data='public.rate_counters' \
  --exclude-table-data='public.worker_heartbeats' \
  --file="/var/backups/wikiwoowoo/wk-${TS}.dump"
```

### 5.3 RPO, RTO, and post-restore behavior

| Target | Value (daily dump) | Value (6-hourly dump option) |
|---|---|---|
| **RPO** (max data loss) | <= 24 hours | <= 6 hours |
| **RTO** (time to restore service) | <= 45 minutes | <= 45 minutes |

What happens automatically when `api` and `worker` boot against a restored database (`persistence-and-recovery.md` section 8):
1. Runs that were `running` at backup time have stale leases; the leader re-queues them within 70 s. Because `checkpoints` data was excluded, the runner detects no checkpoint tuple and restarts them from `runs.question` (budget ledger rows from before the dump still prevent double-spending completed units, or re-run uncompleted units cleanly).
2. Runs in `awaiting_clarification` past `expires_at` are immediately expired by the leader (`inactivity_timeout`); unexpired ones that receive a reply restart cleanly with the stored clarification answer injected (`persistence-and-recovery.md` 5.3).
3. The shared collection is empty and refills organically from Wikipedia as users ask questions. Past answers, citations, and research maps remain 100% intact (D-52).
4. Recent `notifications` still `pending_browser` or `pending_email` at backup time may re-send (at-least-once delivery, REL-4).

### 5.4 Restore drill procedure (mandatory pre-launch + quarterly)

An untested backup is not a backup. Run a full restore drill **before day-one launch** (`rollout-checklist.md` 2.6) and **quarterly** thereafter, using an ephemeral local Docker container (`pgvector/pgvector:pg<same major>`) so production is never touched:

1. Start an isolated container: `docker run --rm -d --name wk-restore-test -e POSTGRES_PASSWORD=test pgvector/pgvector:pg16`.
2. Pull the latest snapshot from offsite storage using `restic restore` and verify decryption with the password manager's copy of `RESTIC_PASSWORD` (proves the offline key works).
3. Bootstrap extensions (`vector`, `citext`) and roles (`wk_migrate`, `wk_app`) inside the test container, then run `pg_restore --no-owner --no-privileges --role=wk_migrate --dbname=wikiwoowoo <dump>`.
4. Verify:
   - `pg_restore` exits 0 with zero errors.
   - `alembic_version` matches the production release tag.
   - Row counts in `users`, `chats`, `runs`, `answers`, `citations`, `wiki_limiter` (1 row), and `wiki_permits` (3 rows) are non-zero and sensible; excluded tables (`chunks`, `checkpoints`) exist with 0 rows and intact indexes (`chunks_hnsw`, `chunks_fts`).
   - Run `wikiwoowoo cli` read-only invariant check (`I1..I11`) and `alembic check` against the test container.
5. Record date, snapshot id, dump size, restore duration (must be < RTO 45 min), and pass/fail in the operator log (or `operator_audit` via `wikiwoowoo audit note`). Tear down `wk-restore-test`.

## Sources

Fetched previously in this folder (2026-12-21):

- pgvector README (version 1.0.0, Postgres 15+, `halfvec`, iterative scans): <https://github.com/pgvector/pgvector>

Vendor docs (`re-check at install`):

- PostgreSQL `pg_dump` and `--exclude-table-data`: <https://www.postgresql.org/docs/current/app-pgdump.html>
- PostgreSQL `pg_restore`: <https://www.postgresql.org/docs/current/app-pgrestore.html>
- PostgreSQL runtime configuration (connections, memory, WAL, autovacuum): <https://www.postgresql.org/docs/current/runtime-config.html>
- PostgreSQL `pg_hba.conf` and `scram-sha-256`: <https://www.postgresql.org/docs/current/auth-pg-hba-conf.html>
- PostgreSQL `ALTER DEFAULT PRIVILEGES`: <https://www.postgresql.org/docs/current/sql-alterdefaultprivileges.html>
- restic documentation (encryption, `forget --prune`, `check`): <https://restic.readthedocs.io/>

## Open questions

1. Which exact PostgreSQL major version runs on the VPS today, and is it installed via Debian/Ubuntu packages, Docker, or a managed provider? (If PG 14 or older, an upgrade to PG 15+ is required before pgvector 1.0.)
2. How many connections and how much RAM/disk does the user's existing site consume on Postgres today? Needed to compute exact `max_connections` and `shared_buffers`.
3. Which S3-compatible offsite storage provider (Backblaze B2, Cloudflare R2, Hetzner Object Storage, AWS S3) does the operator prefer for backups?
4. Is `pg_stat_statements` already enabled on the existing Postgres cluster?

## Decisions needed

1. **Backup tooling and offsite encryption for `wikiwoowoo` logical dumps (OPS-2)?**
   - (a) `pg_dump -Fc` (with D-70 exclusions) + `restic` to an offsite S3-compatible bucket (AES-256 client-side encryption, built-in pruning and `restic check`).
   - (b) `pg_dump -Fc` encrypted with `age` + uploaded with `rclone` (custom pruning script).
   - (c) Cluster-wide `pgBackRest` / `WAL-G` continuous WAL archiving (adds PITR, requires `archive_mode = on` and affects the existing site's Postgres config).
   - **Recommendation: (a).** Gives verified encrypted offsite backups with zero changes to the shared Postgres cluster's WAL settings.

2. **Backup cadence and RPO at launch?**
   - (a) Daily at 04:00 UTC (RPO <= 24 h) plus an automatic pre-deploy dump before contract migrations.
   - (b) Every 6 hours (RPO <= 6 h) plus pre-deploy dump.
   - **Recommendation: (a) at launch**, switching to (b) trivially via cron once active user volume warrants RPO <= 6 h (excluded dumps are small, so 6-hourly runs cost negligible CPU/storage).

3. **Schedule for `REINDEX INDEX CONCURRENTLY chunks_hnsw`?**
   - (a) Condition-triggered only: run manually (or alert-triggered) when HNSW bytes/live-chunk exceeds 2x baseline or retrieval p95 regresses > 50% (relying on tuned autovacuum day-to-day).
   - (b) Unconditional weekly Sunday cron reindex.
   - **Recommendation: (a).** Avoids unnecessary weekly RAM/disk spikes on a 16 GB VPS while keeping a clear, measurable trigger if 7-day purge churn degrades the graph.
