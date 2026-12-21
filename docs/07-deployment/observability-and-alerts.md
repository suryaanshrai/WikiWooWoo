# Observability and alerts

Status: draft v0.1 (2026-12-21). Owner: wave 3, deployment and operations.

Requirements: OBS-1, OBS-2, OBS-3, OPS-1, OPS-3, REL-2, REL-4, REL-5, SEC-4, SEC-5, MU-1, MU-2. Decisions: D-37, D-40, D-42, D-49, D-53, D-55, D-56, D-61, D-63, D-64, D-67, D-68, D-70.

Inputs: `topology.md`, `compose-and-config.md`, `reverse-proxy.md`, `../01-architecture/adr/ADR-008-langfuse-self-hosted.md`, `../01-architecture/state-machine.md` 2.4, `../05-performance/load-and-observability.md` 3 to 6, `../05-performance/cost-guardrails.md` 6.

## 1. Observability architecture

Four lightweight pillars run on or alongside the VPS without starving PostgreSQL on a 16 GB box (`topology.md` 7.2):

```mermaid
flowchart LR
  subgraph App["wikiwoowoo Compose project"]
    API["api<br/>/healthz, /readyz<br/>:9090/metrics"]
    WRK["worker + leader<br/>:9091/metrics<br/>alert evaluator (60s)"]
  end
  subgraph LF["langfuse Compose project"]
    LFW["langfuse-web<br/>127.0.0.1:3000"]
    LFK["langfuse-worker"]
    CH[("ClickHouse (30d TTL)")]
    RD[("Valkey/Redis")]
    S3[("MinIO (30d TTL)")]
    LPG[("Langfuse Postgres")]
  end
  subgraph Host["VPS host"]
    LOGS["Docker local logs<br/>(JSON, rotated)"]
    CRON["host cron<br/>disk + backup check"]
  end
  subgraph Ext["External / operator"]
    OP["Operator (SSH tunnel)"]
    UP["External uptime<br/>(GET /readyz)"]
    HC["Heartbeat service<br/>(dead man's switch)"]
    ALERT["OPS_WEBHOOK_URL +<br/>OPS_ALERT_EMAIL"]
    PROM["Prometheus + Grafana<br/>(>=24 GB VPS or remote)"]
  end

  WRK -- "async SDK batches" --> LFW
  LFW --> CH & RD & S3 & LPG
  LFK --> CH & RD & S3
  API & WRK --> LOGS
  API & WRK -. "internal scrape" .-> PROM
  WRK -- "60s leader ping" --> HC
  CRON -- "backup ping + disk alert" --> HC & ALERT
  WRK -- "Postgres alert rules" --> ALERT
  UP -- "HTTPS /readyz" --> API
  OP -- "ssh -L 3000:127.0.0.1:3000" --> LFW
```

| Pillar | Tooling | Requirement | Source of truth |
|---|---|---|---|
| **Traces** | Self-hosted Langfuse in `/opt/langfuse/` (separate Compose project) | OBS-3, D-37 | Prompts, tool calls, model outputs (never authoritative for billing) |
| **Logs** | Structured JSON to `stdout`, Docker `local` rotated driver | OBS-1, SEC-4 | Per-request and per-run operational events (strictly redacted) |
| **Metrics** | Internal Prometheus `/metrics` (`api:9090`, `worker:9091`) + Postgres SQL views | OBS-2 | Exact metric catalogue in `05-performance/load-and-observability.md` 3 |
| **Health, uptime & alerts** | `/healthz`, `/readyz`, external uptime check, dead-man heartbeats, built-in leader alert evaluator (+ optional Prometheus Alertmanager) | OPS-3 | Works out of the box even on a 16 GB VPS without local Prometheus |

## 2. Self-hosted Langfuse deployment (OBS-3, D-37, ADR-008)

### 2.1 Layout and Compose boundaries

Langfuse runs as its own Compose project in `/opt/langfuse/` using Langfuse's official v3 `docker-compose.yml` (`topology.md` section 3, Decisions needed 1) with **pinned image tags** (never `latest`). Leave out Langfuse's optional AI Gateway service if the upstream file allows it (`re-check at install`: <https://langfuse.com/self-hosting/deployment/docker-compose>).

| Service | RAM limit (cap 10 / cap 50) | CPU limit | Network / port | Notes |
|---|---|---|---|---|
| `langfuse-web` | 1 GB / 1.5 GB | 0.5 / 1.0 | `127.0.0.1:3000` (loopback only) | Operator UI + trace ingestion endpoint for `worker` via `langfuse_default` |
| `langfuse-worker` | 1 GB / 1.5 GB | 0.5 / 1.0 | internal only | Async trace ingestion into ClickHouse and MinIO |
| `clickhouse` | 3 GB / 4 GB | 1.0 / 2.0 | internal only | Largest consumer; hard memory limit prevents OOMing host Postgres |
| `redis` (Valkey) | 256 MB / 384 MB | 0.25 | internal only | Langfuse queue only; WikiWooWoo never touches it (ADR-002) |
| `minio` | 512 MB / 768 MB | 0.25 | internal only | Raw event blobs; console port not published |
| `postgres` (Langfuse) | 256 MB / 384 MB | 0.25 | internal only | Langfuse users, projects, API keys only (`topology.md` 4) |

Apply a local `compose.override.yaml` in `/opt/langfuse/` to enforce `deploy.resources.limits`, `logging: { driver: local, options: { max-size: "30m", max-file: "3" } }`, and loopback-only binding (`127.0.0.1:3000:3000`) so upstream `docker-compose.yml` updates merge cleanly.

### 2.2 Access control and hardening (T20, SEC-4)

Traces hold full user questions, retrieved Wikipedia passages, and model responses (MU-1, T20).

1. **Not on the public subdomain:** `langfuse-web` listens only on `127.0.0.1:3000` (`reverse-proxy.md` P9, Decisions needed 2). The operator opens it with `ssh -L 3000:127.0.0.1:3000 <user>@<vps>` and browses `http://localhost:3000`.
2. **Disable open sign-up:** After creating the single operator account and the `wikiwoowoo-prod` project on first boot, set `AUTH_DISABLE_SIGNUP=true` in `/opt/langfuse/.env` (`0600`) and recreate `langfuse-web`.
3. **Secrets:** Generate distinct 32-byte random secrets for `NEXTAUTH_SECRET`, `SALT`, `ENCRYPTION_KEY` (64 hex chars), `CLICKHOUSE_PASSWORD`, `REDIS_AUTH`, `MINIO_ROOT_PASSWORD`, and `POSTGRES_PASSWORD`; store `/opt/langfuse/.env` copies in the operator password manager.
4. **Project keys:** Copy the generated `pk-lf-...` and `sk-lf-...` keys into `/opt/wikiwoowoo/secrets/langfuse_public_key` and `langfuse_secret_key` (`compose-and-config.md` 3.1).

### 2.3 Trace retention and disk bounding

At ~0.3–0.5 MB per detailed run (`topology.md` 7.3), unbounded traces will fill a 160 GB VPS disk within months.

- Configure **30-day retention** on Langfuse data (`re-check exact Langfuse v3 retention env vars and ClickHouse table TTL settings at install`: <https://langfuse.com/self-hosting/configuration>).
- Configure a **30-day MinIO bucket lifecycle expiration** rule (`mc ilm rule add --expire-days 30`) on the Langfuse event/media buckets so raw S3 payloads expire alongside ClickHouse rows.
- Expected steady-state disk at 1,000 runs/day: ~10–15 GB.

### 2.4 Worker SDK integration and failure isolation (ADR-008)

- Workers send batches to `http://langfuse-web:3000` over the external `langfuse_default` Docker network (never through the public proxy).
- Trace correlation: `trace_id = run_id`, `session_id = chat_id`, `user_id = user_id`, tags `mode`, `preset_id`, answering `model` (after any D-68 fallback), and `flow_version`.
- Masking callback: strips `Authorization`, `Cookie`, `password`, `token`, and `wwt_*` patterns before enqueueing spans (SEC-4).
- **Zero-impact failure mode:** SDK runs asynchronously with a bounded in-memory queue and short HTTP timeout (5 s); if Langfuse is down, restarting, or slow, spans are dropped and counted via a warning log—runs **never** fail or wait on Langfuse.
- **Billing authority:** Langfuse cost estimates are advisory only; `llm_usage` and `daily_spend` in PostgreSQL are the sole authority for D-41 and D-55 caps (ADR-008).

### 2.5 Backups and upgrades

- **Backups:** Back up only `langfuse_postgres_data` via a small nightly `pg_dump` encrypted into the same offsite `restic` repo (Decisions needed 4). Do **not** back up ClickHouse or MinIO (losing historical traces is an acceptable operational loss; backing up 15 GB of ClickHouse daily wastes bandwidth and I/O).
- **Upgrades:** Pin tags, check Langfuse release notes for ClickHouse/Postgres schema migrations, snapshot `langfuse_postgres_data`, run `docker compose pull && docker compose up -d` inside `/opt/langfuse/`. Because worker tracing degrades gracefully, Langfuse can be restarted without pausing WikiWooWoo runs.

## 3. Structured logging and retention (OBS-1, SEC-4)

App containers write single-line JSON logs to `stdout` and `stderr`; Docker captures them with the `local` log driver (`compose-and-config.md` 2):

```yaml
logging:
  driver: local
  options:
    max-size: "50m"
    max-file: "5"
```

- **Disk bound:** At most 250 MB per app container (~500 MB–1.25 GB total across 1–2 `api` + 1–3 `worker` containers), compressed automatically by Docker's `local` driver, with zero extra RAM or sidecar daemon.
- **Required fields (contract in `05-performance/load-and-observability.md` 6.1):** `ts` (UTC ISO-8601 ms), `level`, `service`, `instance_id`, `event` (dot-delimited stable name), `request_id` (HTTP), `user_id` (OBS-1), `run_id` (OBS-1, matches Langfuse `trace_id`), `chat_id`, `phase`/`stage`, `provider`/`model`/`fallback_from`, `duration_ms`, `cost_usd`/`tokens`, `error_code`/`error_id`.
- **Strict redaction (SEC-4, MU-1):** A central logging processor removes or hashes sensitive keys before JSON serialization. Logs **never** contain `question` text, answer prose, Wikipedia passages, passwords, bearer/refresh/personal/verification/reset tokens, cookies, email bodies, or raw client IPs (log `ip_hash` only). Full prompts and passages live exclusively in operator-only Langfuse.
- **Operator log inspection:**

```bash
# Follow one run across api and worker
docker compose logs --since 2h api worker --no-log-prefix \
  | jq -R 'fromjson? | select(.run_id=="<run_id>")'

# Last hour of errors grouped by error_code
docker compose logs --since 1h api worker --no-log-prefix \
  | jq -R 'fromjson? | select(.level=="ERROR") | {ts, service, event, error_code, error_id, run_id}'
```

- **When to add centralized log shipping (Loki / Vector):** Only when moving to multiple VPS hosts or needing > 7–14 days of searchable operational logs. Not needed on a single VPS at launch.

## 4. Metrics and dashboards (OBS-2)

The complete Prometheus metric catalogue (35+ metrics across API/SSE, runs/queue, LLM/Wikipedia/Tavily, Postgres/outbox/maintenance) and the 5 Grafana dashboards live in `../05-performance/load-and-observability.md` sections 3 and 4. This section defines how they are wired in deployment:

- **Internal scrape ports:** `api` serves `/metrics` on `0.0.0.0:9090` and `worker` on `0.0.0.0:9091` inside the `wk_app` Docker network only. Neither port is published to the host or routed through the public reverse proxy.
- **Cardinality rule:** Labels are strictly bounded enums (`mode`, `status`, `phase`, `end_reason`, `provider`, `model`, `stage`, `route`). Never emit `user_id`, `run_id`, `chat_id`, or `page_id` as Prometheus labels.
- **DB-backed gauge cache:** The maintenance leader refreshes DB-sourced gauges (`wk_runs_active`, `wk_runs_queued`, `wk_runs_awaiting_clarification`, `wk_daily_spend_usd`, `wk_spend_capped`, `wk_collection_articles_total`, `wk_email_outbox_backlog`, `wk_stream_selftest_ok`, `wk_maintenance_job_last_success_timestamp`) every **15 s** into memory so Prometheus scrapes never trigger ad-hoc count queries on Postgres.
- **Collector placement (reconciled with `05-performance/load-and-observability.md` Decision 2):**
  - On a **>= 24 GB VPS** (or cap 50): enable the optional `monitoring` Compose profile (`prometheus` with 15-day retention + `grafana` bound to `127.0.0.1:3001` via SSH tunnel + `postgres_exporter` using `wk_monitor` + `node_exporter`, total ~600–800 MB RAM).
  - On a **16 GB VPS** at launch: do **not** co-locate Prometheus and Grafana on the VPS (protects Postgres HNSW memory). Either scrape/remote-write via a lightweight agent (Grafana Alloy, ~80 MB RAM) to a remote/free-tier collector, or rely on the built-in leader alert evaluator (section 6) + `wikiwoowoo db stats` / `wikiwoowoo report spend` CLI queries + Langfuse until RAM is upgraded.
- **Host-level disk & memory safety net:** A lightweight host cron script (`/usr/local/sbin/wk-host-check.sh`, every 15 min) checks root and `/var/lib/docker` disk usage (> 80% warn, > 90% critical) and available memory/swap, firing directly to `OPS_WEBHOOK_URL` so a full disk is caught even if containers stop.

## 5. Health, readiness, and external uptime monitoring (OPS-3)

### 5.1 Health and readiness endpoints

| Endpoint / check | Exposed | Checks performed | Pass (200) / Fail (503) |
|---|---|---|---|
| `GET /healthz` | Internal & public | Process alive, asyncio event loop responsive (< 10 ms). Never calls DB or external APIs. | Always `200 {"status":"ok"}` while event loop responds |
| `GET /readyz` | Public (for external uptime monitor & proxy healthcheck) and `api` Docker healthcheck | 1. Postgres `SELECT 1` (1 s timeout)<br/>2. `alembic_version` >= code expected head (`compose-and-config.md` 5)<br/>3. Event hub `LISTEN` connection alive (`wk_sse_listen_connected == 1`) | `200 {"status":"ready","db":"ok","schema":"ok","listen":"ok","spend_capped":false}`<br/>`503` if DB, schema, or `LISTEN` fails.<br/>**Note:** `spend_capped: true` still returns `200`—history, login, clarifications, and `/readyz` stay healthy while `POST /v1/runs` returns `503` (D-67). |
| `wikiwoowoo health worker` | Container Docker healthcheck (`compose-and-config.md` 2) | `/tmp/heartbeat` mtime < 45 s (touched every 15 s by worker asyncio loop; also writes `worker_heartbeats` table) | Exit 0 healthy; exit 1 unhealthy. Worker's internal watchdog thread exits the process if heartbeat is stale > 60 s so Docker `unless-stopped` restarts it. |
| `GET /v1/_selftest/stream` | Public (HMAC-gated, 404 without valid HMAC) | End-to-end proxy streaming check: HTTP/2, no buffering, no gzip, real client IP (`reverse-proxy.md` 8) | Writes `service_flags.selftest_stream`; failure raises `stream_selftest_failed` warning (never fails `/readyz`, D-64) |

### 5.2 External uptime check and dead man's switches

A monitor running **only on the VPS** cannot alert when the VPS loses network, power, or disk. Pair two external checks:

| Monitor | Type | Target / cadence | Alerts when |
|---|---|---|---|
| **External HTTP check** (e.g., UptimeRobot, Better Stack, or Uptime Kuma on another host) | Active probe | `GET https://research.example.com/readyz` every 1 min | Non-200 for 2 consecutive checks, timeout > 5 s, or TLS certificate expires in **< 14 days** |
| **Maintenance leader heartbeat** (e.g., Healthchecks.io) | Dead man's switch | Maintenance leader `GET`s `HEARTBEAT_URL` every 60 s | Missed for > 3 min (catches worker death, leader lock deadlock, or VPS outage) |
| **Nightly backup heartbeat** | Dead man's switch | `wk-backup.sh` pings `BACKUP_HEARTBEAT_URL` after verified offsite upload (`database-ops.md` 5.2) | Missed for > 26 h (catches silent cron, `pg_dump`, or `restic` failures) |

## 6. Alerting architecture and catalogue (OPS-3)

### 6.1 Two-tier delivery (works with or without Prometheus)

1. **Built-in maintenance-leader alert evaluator (always on):** Every 60 s the elected maintenance leader runs fast SQL checks against Postgres (`runs`, `daily_spend`, `service_flags`, `outbound_emails`, `worker_heartbeats`, `rate_counters`, `llm_usage`) and evaluates operational alerts. State and cooldown timestamps are stored in `service_flags` (`alerts_state`) so alerts do not spam—deduplicated with a 15 min repeat for Critical and 2 h repeat for Warning, plus a "resolved" notice when cleared. Delivery goes to:
   - `OPS_WEBHOOK_URL` (HTTP POST to ntfy, Telegram bot, Discord/Slack webhook, or PagerDuty—fast, does not depend on SMTP), **and**
   - `OPS_ALERT_EMAIL` via direct SMTP (bypasses `outbound_emails` if the alert itself is `EmailOutboxStalled`, otherwise enqueues `operator_alert`).
2. **Prometheus Alertmanager (when `monitoring` profile or external scraper is active):** Adds multi-window latency SLO burn-rate alerts (`LatencySloFastBurn` 14.4x, `LatencySloSlowBurn` 6x after milestone M5 commits SLOs per D-42; `ProvisionalLatencyGrossBreach` before M5, `05-performance/load-and-observability.md` 5.1) and sub-minute pool/SSE lag alerts.

### 6.2 Alert catalogue

Consolidated from `05-performance/load-and-observability.md` 5.2, `05-performance/cost-guardrails.md` 6, `reverse-proxy.md` 8.2, and VPS infra checks:

| Alert name | Evaluator | Condition | Severity | Runbook |
|---|---|---|---|---|
| `ServiceDown` | External uptime | `/readyz` non-200 for 2 min | **Critical** | R1 |
| `WorkerHeartbeatMissed` | Dead man's switch / leader | `HEARTBEAT_URL` missed > 3 min, or 0 active rows in `worker_heartbeats` (< 60 s old) | **Critical** | R7 |
| `InvariantViolation` | Leader (5 min) | Any invariant `I1..I11` fails (`state-machine.md` 2.4) | **Critical** | R10 |
| `GlobalSpendCapHit` | Leader (instant on trip) | `service_flags.spend_capped == true` (D-55, D-67) | **Critical** | R2 |
| `GlobalSpendCapApproaching` | Leader (60 s) | `(spent + reserved) / cap >= 0.80` (or `>= 0.50` before 12:00 UTC), or 1 h spend > 3x 7 d avg (min USD 2) | Warning | R2 |
| `HighRunFailureRate` | Leader / Prom | `failed` > 5% of terminal runs over 15 min (min 10 runs) | **Critical** | R5 / R7 |
| `ProviderFallbackSustained` | Leader / Prom | `llm_usage.fallback_from IS NOT NULL` > 20% of calls for any stage over 10 min, or circuit open > 5 min (D-68) | Warning | R5 |
| `WikimediaBlockedOr403` | Leader / Prom | `wiki_limiter.blocked_until > now()` for > 2 min, or any HTTP 403 from Wikimedia (T17) | **Critical** | R4 |
| `TavilyFallbackHigh` | Leader / Prom | Tavily > 30% of searches over 15 min, or daily credits >= 80% of `TAVILY_DAILY_CREDIT_CAP` (D-63) | Warning | R4 |
| `SseLagOrListenDown` | Prom / `/readyz` | `wk_sse_listen_connected == 0` > 30 s, or SSE lag p95 > 2 s for 5 min | **Critical** | R1 / R6 |
| `stream_selftest_failed` | Leader (`reverse-proxy.md` 8.2) | `service_flags.selftest_stream.ok == false` (D-64) | Warning | R6 |
| `DbPoolNearSaturation` | Prom / leader | Pool `used / max > 0.85` for 5 min (Critical > 0.95) | Warning / **Critical** | R1 |
| `EmailOutboxStalled` | Leader (60 s) | `outbound_emails` in `retry_wait` > 20, or any `failed` notification/auth email in 15 min | Warning | R8 |
| `MaintenanceJobMissed` | Leader (60 s) | `lease_sweep` > 2 min stale (**Critical**); nightly `purge` or `prune` > 26 h stale (Warning) | **Critical** / Warning | R7 |
| `RegistrationSurge` | Leader (60 s) | Registrations > 50/hour (`multi-user-and-security.md` 6, D-55) | Warning | R3 |
| `RunCostCapSpike` | Leader (5 min) | `end_reason = cost_cap` > 2% of runs over 1 h | Warning | R2 |
| `DiskSpaceLow` | Host cron (15 min) | `/` or `/var/lib/docker` > 80% (Warning) / > 90% (**Critical**) | Warning / **Critical** | R9 |
| `BackupMissed` | Dead man's switch | `BACKUP_HEARTBEAT_URL` missed > 26 h | **Critical** | R9 |
| `CertExpiringSoon` | External uptime | TLS certificate expires in < 14 days | Warning (**Critical** < 5 d) | R1 |
| `LatencySloFastBurn` / `SlowBurn` | Prom (post-M5) | 14.4x burn (1 h + 5 m) **Critical** / 6x burn (6 h + 30 m) Warning; pre-M5: > 2x provisional p95 | **Critical** / Warning | R4 / R5 |

## 7. Operator runbook basics

Run all `docker compose` commands from `/opt/wikiwoowoo/`. Every mutating CLI command logs automatically to `operator_audit`.

| ID | Incident | Diagnose | Immediate mitigation | Follow-up |
|---|---|---|---|---|
| **R1** | **Service down or `/readyz` 503** | `docker compose ps`; `curl -i http://127.0.0.1:8080/readyz`; `docker compose logs --tail=100 api`; check Postgres `systemctl status postgresql` and `SELECT count(*) FROM pg_stat_activity;` | If `api` crashed or stuck: `docker compose restart api`. If Postgres unreachable: check host Postgres logs and disk space (R9). If schema behind: run `docker compose run --rm migrate`. | Inspect root cause in logs; if caused by a bad deploy, roll back (`rollout-checklist.md` 4). |
| **R2** | **Global spend cap hit (`503`, D-67) or spend spike** | `docker compose run --rm cli report spend --today`; check top users and registration rate (`cli users list --recent`). | If **abuse**: execute R3 first, then decide whether to raise cap. If **organic**: `cli spend-cap set <new_usd>` (clears `spend_capped` and wakes admission) or wait until 00:00 UTC. | Verify provider billing dashboard; check `RunCostCapSpike` traces in Langfuse for prompt/loop bugs. |
| **R3** | **Registration surge / open sign-up abuse (D-55, D-70)** | `cli users list --recent --limit 50`; inspect email domains and `ip_hash` concentration in logs. | Escalate along the abuse playbook (`rollout-checklist.md` 3): disable bad accounts (`cli users disable <email>`), flip `cli flags set registration_mode invite_only` (or `domain_allowlist` / `closed`). | Block offending CIDR at reverse proxy; review SMTP bounce rate; consider enabling CAPTCHA if recurring. |
| **R4** | **Wikimedia 429 storm or 403 block (T17, D-40, D-63)** | Check `wiki_limiter` (`blocked_until`) and worker logs for status codes and `Retry-After`. Check Tavily fallback rate and remaining credits. | On **403**: pause admission immediately (`cli flags set admission_paused true`), verify compliant `WIKIMEDIA_USER_AGENT` with contact email (`09-sources`). On **429 storm**: lower `WIKIMEDIA_RATE_PER_MIN` (e.g. 90) or `GLOBAL_MAX_ACTIVE_RUNS`, verify Tavily fallback is active for searches. | Request higher Wikimedia rate limits / OAuth client if sustained; review 7-day reuse rate. |
| **R5** | **LLM provider outage / sustained fallback (D-68)** | Check provider status pages, worker logs (`event="llm.call.failed"`), and `llm_usage` fallback share. | Cross-provider fallback chain and 60 s circuit breaker handle single-provider outages automatically. If a provider is hard-down for hours or billing-exhausted, reorder `config/model-presets.yaml` to put the healthy provider primary and recreate workers (`compose-and-config.md` 7.2). | Verify provider tier/quota and invoice reconciliation (`cost-guardrails.md` 5.4). |
| **R6** | **`stream_selftest_failed` or frozen live UI (D-64)** | `docker compose run --rm cli selftest stream --long`; read which check failed (`buffering`, `gzip`, `http2`, `client_ip`, `timeout`). | Apply the matching proxy fix from `reverse-proxy.md` (`proxy_buffering off`, `gzip off`, `http2 on`, `X-Forwarded-For`, 300 s read timeout) and reload proxy; re-run `selftest stream`. | Check if a CDN (e.g. Cloudflare) was enabled in front of the subdomain. |
| **R7** | **Worker stuck, crash-looping, or queue growing** | `docker compose ps`; `docker compose logs --tail=200 worker`; check `worker_heartbeats`, `runs` with `status='queued'` and `end_reason='crash_loop'`. | Restart stuck worker (`docker compose restart worker`; drains 30 s, re-queues runs safely per REL-2). If one poison run crashes workers, `attempts >= 3` auto-fails it; if a deploy broke all runs, roll back (`rollout-checklist.md` 4). | Open the failing `run_id` trace in Langfuse via SSH tunnel to find the offending node. |
| **R8** | **Email outbox stalled / SMTP failures (FR-10, D-54)** | `cli outbox stats`; inspect `outbound_emails.last_error` for auth (535), rate-limit (421/450), or DNS/TLS errors. | Rotate/fix `secrets/smtp_password` or switch SMTP relay host in `config/app.env`, recreate worker; run `cli outbox retry-failed --since 6h` if transient. Note: research results stay visible in UI (FR-6). | Check SPF/DKIM/DMARC alignment and provider bounce/suppression list. |
| **R9** | **Disk space > 80% or backup missed** | `df -h`; `du -sh /var/lib/docker/volumes/* /var/backups/wikiwoowoo /var/lib/postgresql/*`; check `/var/log/wk-backup.log`. | Quick safe space wins: verify Langfuse ClickHouse/MinIO 30 d TTL is active; `docker image prune -f` (unused old tags); check if nightly `purge` missed (`cli db stats` expired chunk count). Never delete `PGDATA` or WAL manually! For missed backup: run `/usr/local/sbin/wk-backup.sh` manually and check `restic` credentials/quota. | Resize VPS volume or shorten Langfuse trace retention (e.g. 30 d -> 14 d). |
| **R10** | **Invariant violation (`I1..I11`) or vandalized article (T8)** | Read the invariant alert payload (which of `I1..I11` failed and offending `run_id`/`page_id`). | **Vandalized article:** `docker compose run --rm cli article purge <page_id> --yes` (D-70). **Invariant violation:** freeze deploys, pause admission if `I1` (slot leak) or `I7` (budget overrun) is firing, capture DB snapshot of offending rows before repairing. | Turn the root cause into a regression test (`06-evals-tests/`) before unfreezing deploys. |

## Sources

Fetched previously in this folder (2026-12-21):

- Langfuse Docker Compose deployment: <https://langfuse.com/self-hosting/deployment/docker-compose>

Vendor docs (`re-check at install`):

- Langfuse self-hosting configuration (retention, `AUTH_DISABLE_SIGNUP`, ClickHouse TTL): <https://langfuse.com/self-hosting/configuration>
- Langfuse Python SDK masking and error handling: <https://langfuse.com/docs/sdk/python/sdk-v3>
- Docker `local` logging driver: <https://docs.docker.com/engine/logging/drivers/local/>
- MinIO lifecycle management (`mc ilm`): <https://min.io/docs/minio/linux/reference/minio-mc/mc-ilm-rule-add.html>
- Prometheus exposition format: <https://prometheus.io/docs/instrumenting/exposition_formats/>
- Healthchecks.io ping API: <https://healthchecks.io/docs/>

## Open questions

1. Which notification receiver does the operator already use for personal ops alerts (Telegram, Discord, Slack, ntfy, PagerDuty, or email only)?
2. Does the operator already run an external uptime monitor (e.g., UptimeRobot, Better Stack, Healthchecks.io, or Uptime Kuma on another host)?
3. Does the VPS have >= 24 GB RAM (allowing the optional local `monitoring` Prometheus + Grafana profile) or 16 GB RAM (leader alerts + remote/minimal metrics)?

## Decisions needed

1. **Primary alert delivery channel (`OPS_WEBHOOK_URL` + email vs email only)?**
   - (a) Both `OPS_WEBHOOK_URL` (e.g. ntfy or Telegram/Discord webhook for immediate mobile push) **and** `OPS_ALERT_EMAIL`, with built-in leader alert evaluation active from day one.
   - (b) `OPS_ALERT_EMAIL` only.
   - **Recommendation: (a).** An SMTP outage (`EmailOutboxStalled`) silences email-only alerts; a lightweight webhook gives an independent, instant channel for Critical pages like `GlobalSpendCapHit` and `ServiceDown`.

2. **External uptime monitor and dead man's switch provider?**
   - (a) Managed free-tier pair: Healthchecks.io (leader + backup heartbeats) plus UptimeRobot or Better Stack (`/readyz` + TLS cert expiry check).
   - (b) Self-hosted Uptime Kuma on a second cheap VPS.
   - (c) Host-only checks (no external monitor).
   - **Recommendation: (a).** Zero maintenance, genuinely outside the VPS failure domain, and free at our check count (3 checks).

3. **Langfuse trace retention window (ClickHouse + MinIO)?**
   - (a) **30 days** (matches LangGraph checkpoint retention D-49; ~10–15 GB at 1,000 runs/day).
   - (b) **14 days** (~5–7 GB; tighter disk footprint on a 160 GB VPS).
   - (c) **7 days** (matches index TTL D-51).
   - **Recommendation: (a)** on a >= 160 GB disk, dropping to (b) if trace volume pushes disk usage past 70%.

4. **Back up Langfuse's Postgres metadata database (`langfuse_postgres_data`)?** *(Referenced by `topology.md` section 6.)*
   - (a) Small nightly encrypted `pg_dump` of `langfuse_postgres_data` uploaded alongside `wikiwoowoo` backups (ClickHouse traces and MinIO blobs excluded).
   - (b) Do not back up any Langfuse data (re-create the operator user, project, and SDK keys manually after a total VPS loss).
   - (c) Back up ClickHouse and MinIO in addition to Langfuse Postgres.
   - **Recommendation: (a).** The metadata dump is a few megabytes, takes < 2 s, and saves re-provisioning projects, keys, and prompt/eval tags after a VPS rebuild without paying the bandwidth cost of backing up ClickHouse.
