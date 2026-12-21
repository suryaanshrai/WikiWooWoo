# Load testing and observability

Status: draft v0.1 (2026-12-21). Owner: 05-performance.

Requirements: NFR-1..4, FR-5, FR-6, FR-9, FR-10, FR-20, FR-21, REL-1..5, SEC-4, SEC-5, MU-1, MU-2, OBS-1, OBS-2, OBS-3, OPS-3. Decisions: D-04, D-07, D-12, D-34, D-37, D-40, D-41, D-42, D-44, D-51, D-53, D-55, D-63, D-64, D-66, D-67, D-68, D-69, D-70.

Inputs: `budgets-and-slos.md` (provisional targets, capacity model, M4/M6), `../01-architecture/concurrency-and-budgets.md`, `../01-architecture/persistence-and-recovery.md` (schema, invariants, purge), `../01-architecture/overview.md` (SSE hub, two streams), `../07-deployment/topology.md` & `compose-and-config.md`.

## 1. Load testing tool and harness

### 1.1 Tool choice: Locust (recommended)

| Option | Pros | Cons | Verdict |
|---|---|---|---|
| **Locust (Python + `gevent` + streaming SSE client)** | Same language as backend (Python 3.12, D-02); easily sends `Authorization: Bearer` + `Last-Event-ID` headers, parses `text/event-stream` lines, handles `event: reauth` token refresh (D-69), asserts per-run gap-free `seq` (I8), ACKs notifications, and runs Postgres invariant queries (I1–I11) in the same harness; 1 process easily holds 1,000+ concurrent streams | Higher RAM per VU than Go at > 20k VUs (far above our 50-run / ~500-stream target) | **Recommended** |
| **k6 (Grafana)** | Fast Go runtime; native Prometheus remote-write | No built-in SSE client — requires compiling a custom Go binary with `xk6-sse` (`re-check at implementation` for native SSE); second language (JS) for stream assertions and DB invariant checks | Alternative if k6 is already standard in ops |
| Custom `asyncio` + `httpx` scripts | Zero extra framework | Re-implements VU scheduling, ramp-up, percentile reporting, and HTML/JSON summaries | Rejected |

References: [Locust documentation](https://docs.locust.io/), [k6 documentation](https://grafana.com/docs/k6/latest/) (`re-check at implementation` for latest Locust/k6 versions).

### 1.2 Stubbed external dependencies (zero cost, zero Wikipedia load)

Load tests **never** hit live Wikipedia or live LLM APIs (except the low-rate M6 sanity probe). A lightweight FastAPI stub server runs inside the load-test Docker Compose stack alongside `api`, `worker`, `pgvector/pgvector`, and `Mailpit` (`07-deployment/topology.md` section 8):

```mermaid
flowchart LR
  LOC["Locust load generator<br/>(REST + fetch-SSE + ACK)"] --> API["api replica(s)<br/>+ optional nginx/Caddy"]
  API <--> PG[("Postgres + pgvector<br/>(instrumented)")]
  WRK["worker replica(s)"] <--> PG
  WRK --> STUB["External fault/latency stub<br/>Wikimedia / Tavily / LLM / Embed"]
  WRK --> MP["Mailpit (SMTP)"]
  LOC -. "post-scenario SQL<br/>invariants I1..I11" .-> PG
  PROM["Prometheus scrape"] --> API
  PROM --> WRK
```

- **Wikimedia stub:** Serves realistic cached Parsoid HTML fixtures (small ~30 KB, typical ~250 KB, long ~2.7 MB like "United States") with configurable latency (log-normal p50 350 ms, p95 1.5 s) and runtime fault toggles (`429` + `Retry-After`, `503`, slow body, disambiguation).
- **LLM & embedding stubs:** Return valid schema-conforming JSON for each stage (`analyze`, `decompose`, `decide`, `write`, `judge`) with realistic token counts and latency distributions from `budgets-and-slos.md` section 2 (fast ~15 s, detailed ~45 s), plus fault toggles (`429`, `500`, timeout) per provider to exercise D-68 fallback chains.
- **Tavily stub:** Returns `en.wikipedia.org` search URLs with configurable latency and credit counter.
- **Verification hook:** After every scenario, a Python assertion script queries Postgres for invariants **I1–I11** (`state-machine.md` 2.4), `budget_ledger` exactness, zero leaked `wiki_permits` / `ingest_owner_run` leases, and Prometheus metrics.

## 2. Load test scenarios (S1–S7)

Run S1–S7 before launch at **cap 10** (milestone **M4** in `budgets-and-slos.md` 6), and re-run at **cap 50** before raising `GLOBAL_MAX_ACTIVE_RUNS` above 10 (milestone **M6**).

| ID | Scenario | Workload & fault injection | Duration | Pass / fail acceptance criteria |
|---|---|---|---|---|
| **S1** | **Steady-state & cap saturation** (`budgets-and-slos.md` 4) | 30 users (cap 10) or 120 users (cap 50); 50/50 fast/detailed mix; 10% "heavy" users submit 5 runs rapidly while normal users submit 1. Every user opens both `/v1/stream` and `/v1/runs/{id}/events` and ACKs notifications within 2 s. | 15 min (5 min ramp, 10 min hold) | - `POST /v1/runs` p50 <= 80 ms, p95 <= 300 ms<br/>- Time from admission to first progress event p95 <= 2 s<br/>- Finish to browser toast/ACK p95 <= 3 s<br/>- Invariant I1 holds at every 1 s sample (never > 2 per user, never > global cap)<br/>- Normal users are not starved behind heavy users' 3rd+ runs (FIFO fairness)<br/>- 0 HTTP 5xx; DB pool wait < 50 ms p95 |
| **S2** | **Duplicate `request_id` floods & overlapping ingestion** (NFR-2, ADR-010) | Part A: 20 concurrent `POST /v1/runs` with the exact same `(user, request_id)` and body, plus 5 with the same `request_id` and a *different* question. Part B: 20 distinct users submit questions that all resolve to the same 3 cold Wikipedia articles simultaneously. | 5 min | - Part A: exactly **1** row in `runs` and **1** chat created; identical retries get `200`, differing payloads get `409 request_id_conflict`; daily quota charged once<br/>- Part B: Wikimedia stub receives **1** HTML fetch per `page_id` (not 20); 1 run logs `article.added`, 19 log `article.reused` with 0 fetches spent; 0 DB deadlocks or pool exhaustion |
| **S3** | **Wikipedia limiter saturation, 429 backoff & Tavily fallback** (D-40, D-63) | Cap 50 (or cap 10 with limiter tightened to 30/min for fast test): 100% cold articles. At t=3 min, Wikimedia stub returns `429 Retry-After: 8` on 10% of calls for 2 min. | 10 min | - Concurrent in-flight requests at Wikimedia stub never exceed **3**; sustained rate never exceeds `WIKIMEDIA_RATE_PER_MIN` (+ burst 10)<br/>- During `blocked_until`, **0** Wikimedia calls leave any worker<br/>- Searches waiting > `TAVILY_FALLBACK_WAIT_SECONDS` (5 s) switch to Tavily stub, emit `"searched via fallback"`, and still count as 1 search unit<br/>- Fetches **never** call Tavily<br/>- Runs waiting > 2 s emit `phase = waiting_wikipedia` |
| **S4** | **LLM provider 429 / outage & cross-provider fallback** (D-68, `pitfalls.md` 5.4) | Active runs at cap 10/50. At t=2 min, primary provider stub returns `429` for 2 min, then hard timeout (65 s) for 2 min, then recovers. Backup provider stays healthy. | 10 min | - Runs fail over to backup provider; `llm_usage.fallback_from` populated; detail event `"Switched to backup model"` emitted<br/>- Per-process circuit breaker trips after 3 failures/60 s: subsequent runs switch in < 5 s instead of waiting for timeouts<br/>- **0** REL-5 timeouts caused by retry multiplication<br/>- Primary resumes cleanly within 90 s of stub recovery |
| **S5** | **SSE stream reconnect storms** (`budgets-and-slos.md` 4, ADR-006, D-69) | 200 concurrent users (400 open SSE streams: 2 per user) while runs emit ~1–2 events/s each. Trigger two storms: (a) synchronized 10-min JWT expiry wave (`event: reauth` -> refresh -> reconnect with `Last-Event-ID`); (b) kill/restart `api` replica (or drop proxy connections) mid-run. Also test 7th stream per user -> `429 too_many_streams`. | 10 min | - Event delivery lag (DB commit to client receive) p50 <= 200 ms, **p95 <= 1 s**<br/>- **0** missing or out-of-order `seq` numbers across all reconnected clients (I8)<br/>- Zero idle Postgres connections held by SSE handlers (api pool active <= 10)<br/>- Reconnect storm completes within 10 s without HTTP 5xx; `LWLock:NotifyQueue` wait < 2% |
| **S6** | **Index purge under active read & ingest load** (D-51, `concurrency-and-budgets.md` 4.4) | Pre-seed 50,000 chunks (~1,600 articles), 50% with `expires_at < now()` (including 20 articles actively linked by running runs). Trigger nightly purge job + 5 `article purge <page_id>` CLI calls while S1 load runs continuously. | 10 min | - **0** articles linked to `queued`/`running`/`awaiting_clarification` runs are purged (I11)<br/>- **0** active runs fail or lose evidence (snapshots in `run_evidence` and `citations` intact)<br/>- **0** expired chunks returned by retrieval (`expires_at > now()`)<br/>- Retrieval p95 latency increases < 50% during purge batches; 0 lock timeouts |
| **S7** | **Crash / drain recovery & 2-hour soak** (REL-2, OPS-1) | Run steady S1 load at 70% of cap for 2 hours. Every 20 min: send `SIGTERM` to one worker (graceful drain) and `SIGKILL` to another (hard crash), plus drop SMTP stub for 10 min to test Mailpit outbox retries. | 2 hours | - Graceful drain re-queues active runs within 30 s; `SIGKILL` runs re-queue within 70 s (60 s lease + 10 s sweep)<br/>- **0** budget double-spends (NFR-3: searches <= 3, fetches <= 3, fetch failures <= 3 across crashes)<br/>- **0** duplicate `run_events` (idempotent `event_key`)<br/>- Outbox delivers all emails after SMTP recovers; run results remain readable throughout<br/>- Flat RSS memory (< 10% drift after warmup), flat Postgres connection count, **0** invariant violations (I1–I11) |

## 3. Metrics catalogue (OBS-2, OPS-3)

Exposed in Prometheus/OpenMetrics text format on an **internal-only** endpoint (e.g. `api:9090/metrics`, `worker:9091/metrics` on the `wk_app` Docker network, never exposed through the public reverse proxy).

**Cardinality rule:** Never put `user_id`, `run_id`, `chat_id`, `page_id`, or `query` in Prometheus metric labels. Bound every label to small enums (`mode`, `status`, `phase`, `end_reason`, `provider`, `model`, `stage`, `route`).

### 3.1 API, streaming & auth

| Metric name | Type | Labels | Purpose |
|---|---|---|---|
| `wk_http_requests_total` | Counter | `route`, `method`, `status_class` | Request rate, 4xx/5xx error rate |
| `wk_http_request_duration_seconds` | Histogram | `route`, `method` | Submit API latency (`budgets-and-slos.md` 4: p50 80 ms / p95 300 ms) |
| `wk_sse_connections_active` | Gauge | `stream_type` (`run`, `user`) | Active open streams per api replica |
| `wk_sse_reconnects_total` | Counter | `stream_type`, `reason` (`reauth`, `error`, `client`) | Track reconnect storms and proxy drops |
| `wk_sse_event_lag_seconds` | Histogram | `stream_type` | `now() - run_events.created_at` at write-to-socket (p95 <= 1 s) |
| `wk_sse_listen_connected` | Gauge | `process` | 1 if `LISTEN` conn alive, 0 if reconnecting (feeds `/readyz`) |
| `wk_stream_selftest_ok` | Gauge | | 1 if startup reverse-proxy streaming self-test passed (D-64) |
| `wk_auth_events_total` | Counter | `action` (`register`, `verify`, `login_ok`, `login_fail`, `refresh_reuse`, `rate_limited`) | Security & registration surge detection (T1, T2, D-55) |

### 3.2 Run lifecycle, queue & budgets (OBS-2)

| Metric name | Type | Labels | Purpose |
|---|---|---|---|
| `wk_runs_submitted_total` | Counter | `mode`, `interactive`, `outcome` (`created`, `idempotent_hit`, `conflict_409`, `quota_429`, `spend_cap_503`) | Demand, idempotency hits, quota/cap rejections |
| `wk_runs_active` | Gauge | `mode` | Current `status = 'running'` count (DB-sourced by leader) |
| `wk_runs_queued` | Gauge | `queued_reason` | Current queue depth |
| `wk_runs_awaiting_clarification` | Gauge | | Paused runs count |
| `wk_runs_terminal_total` | Counter | `mode`, `status`, `end_reason` | Completion, gap, failure, timeout, inactivity rates |
| `wk_run_active_duration_seconds` | Histogram | `mode`, `revised` (`true`, `false`) | Active run latency (excl. queue & pause; drives SLOs) |
| `wk_run_queue_wait_seconds` | Histogram | `mode`, `queued_reason` | Queue wait time (reported separately per `budgets-and-slos.md` 4) |
| `wk_run_first_event_seconds` | Histogram | `mode` | Admission to first event (p95 <= 2 s) |
| `wk_run_stage_duration_seconds` | Histogram | `mode`, `phase` | Per-stage latency (OBS-2) |
| `wk_run_budget_used` | Histogram | `mode`, `kind` (`search`, `fetch`, `fetch_failure`, `lookup`) | NFR-3 utilization distribution |
| `wk_run_resumes_total` | Counter | `reason` (`clarification`, `crash`, `drain`) | Crash and deploy recovery visibility |

### 3.3 LLM, embeddings, Wikipedia & Tavily

| Metric name | Type | Labels | Purpose |
|---|---|---|---|
| `wk_llm_calls_total` | Counter | `provider`, `model`, `stage`, `outcome` (`ok`, `429`, `5xx`, `timeout`, `validation_error`) | Per-provider health & error rates |
| `wk_llm_call_duration_seconds` | Histogram | `provider`, `model`, `stage` | Model latency tracking |
| `wk_llm_tokens_total` | Counter | `provider`, `model`, `stage`, `token_kind` (`input`, `cache_read`, `cache_write`, `output`, `reasoning`) | Exact token accounting (OBS-2, `cost-guardrails.md` 5) |
| `wk_llm_cost_usd_total` | Counter | `provider`, `model`, `stage`, `mode` | Real-time spend attribution |
| `wk_llm_fallbacks_total` | Counter | `stage`, `from_model`, `to_model`, `reason` | Cross-provider fallback rate (D-68) |
| `wk_llm_circuit_open` | Gauge | `provider`, `model` | 1 when per-process circuit breaker is open |
| `wk_daily_spend_usd` | Gauge | `kind` (`spent`, `reserved`, `cap`) | Progress toward `GLOBAL_DAILY_SPEND_CAP_USD` (D-55) |
| `wk_spend_capped` | Gauge | | 1 when `service_flags.spend_capped` is active (D-67) |
| `wk_wiki_requests_total` | Counter | `op` (`search`, `lookup`, `fetch_parsoid`, `fetch_textextracts`), `status_class` | Wikimedia traffic & error mix |
| `wk_wiki_limiter_wait_seconds` | Histogram | `op` | Queueing time inside the Postgres limiter |
| `wk_wiki_permits_in_use` | Gauge | | Active permits (0..3) |
| `wk_wiki_blocked` | Gauge | | 1 when global `blocked_until > now()` |
| `wk_tavily_fallback_total` | Counter | `outcome` (`ok`, `error`, `capped`) | Tavily search fallback rate & credit guard (D-63) |
| `wk_collection_articles_total` | Gauge | `status` (`ready`, `ingesting`, `failed`, `purged`) | Collection size & purge health |
| `wk_article_reuse_total` | Counter | `outcome` (`reused`, `fetched`, `waited_reused`, `failed`) | Reuse hit rate (key capacity lever) |
| `wk_retrieval_duration_seconds` | Histogram | `strategy` (`rrf`, `rrf_rerank`) | Query embed + pgvector/FTS SQL (+ rerank) time |

### 3.4 Postgres, notifications & maintenance

| Metric name | Type | Labels | Purpose |
|---|---|---|---|
| `wk_db_pool_connections` | Gauge | `process`, `pool` (`app`, `checkpointer`), `state` (`used`, `idle`, `max`) | Connection pool saturation (`concurrency-and-budgets.md` 9) |
| `wk_db_pool_wait_seconds` | Histogram | `process`, `pool` | Pool acquisition contention |
| `wk_notifications_total` | Counter | `outcome` (`delivered_browser`, `delivered_email`, `failed`, `skipped`) | FR-6/FR-9/FR-10 delivery rate |
| `wk_notification_delivery_seconds` | Histogram | `channel` (`browser`, `email`) | Finish-to-ACK and finish-to-SMTP latency |
| `wk_email_outbox_backlog` | Gauge | `status` (`queued`, `retry_wait`, `failed`) | SMTP health & retry queue depth |
| `wk_maintenance_job_last_success_timestamp` | Gauge | `job` (`lease_sweep`, `rel5`, `clarify_expiry`, `purge`, `prune`, `invariants`) | Dead-man checks on leader jobs |
| `wk_invariant_violations_total` | Counter | `invariant` (`I1`..`I11`) | Any non-zero value is an immediate critical alert |

## 4. Dashboards (Grafana)

| Dashboard | Audience | Key panels |
|---|---|---|
| **1. Service health & SLOs** | Operator (landing view) | Active runs vs global cap; queue depth; provisional p50/p95 active latency per mode (with 2x provisional / committed SLO lines); 28-day error budget remaining; HTTP 5xx rate; `/readyz` & `wk_stream_selftest_ok`; active alerts |
| **2. Pipeline & LLM cost** | Operator / eval review | Cost/run p50/p95 by mode & preset; daily spend vs `GLOBAL_DAILY_SPEND_CAP_USD` gauge; token breakdown (`input`, `cache_read`, `cache_write`, `output`, `reasoning`); per-stage latency stacked bars; provider 429/5xx & fallback Sankey; circuit-breaker states |
| **3. Concurrency, queue & Wikipedia** | Operator (scaling to cap 50) | Queue wait p50/p95; per-user cap rejections; Wikimedia req/min vs 150/min limit; `wk_wiki_permits_in_use`; limiter wait p95; `waiting_wikipedia` share; Tavily fallback rate & daily credits; article reuse rate |
| **4. Postgres, pgvector & VPS** | Operator / infra | Pool utilization per process; total Postgres connections vs `max_connections`; `chunks` row count & expired backlog; retrieval SQL p95; HNSW cache hit ratio (`pg_statio_user_indexes`); VPS CPU, RAM (Postgres vs Langfuse vs workers), disk free |
| **5. Notifications, auth & abuse** | Operator / security | Browser vs email delivery share; email outbox backlog & failure rate; registrations/hour vs 50-alert line (SEC-5, D-55); login failures & refresh-reuse revocations; `daily_quota_exceeded` hits; top spenders (SQL panel, not Prometheus) |

## 5. Alerts (OPS-3, SLO error-budget burn)

Alerts route to `OPS_ALERT_EMAIL` and `OPS_WEBHOOK_URL` (`07-deployment/compose-and-config.md`).

### 5.1 SLO burn-rate alerts (after M5 commits SLOs; `budgets-and-slos.md` section 4)

Objective: **95% of runs finish under the committed p95 active-latency target over a 28-day rolling window** (5% error budget). Before M5 commits SLOs (D-42), only the **gross-breach** provisional alert fires.

| Alert | Window / condition | Severity | Action |
|---|---|---|---|
| `ProvisionalLatencyGrossBreach` (pre-M5 only) | Active latency p95 > **2x provisional target** (fast > 70 s, detailed > 200 s) over 15 min with >= 10 runs | Warning | Inspect stage breakdown & provider latency in Dashboard 2 |
| `LatencySloFastBurn` (post-M5) | Multi-window burn rate > **14.4x** (2% of 28d budget burned in 1 h) on both 1 h and 5 min windows | **Critical** | Page/immediate check: provider slowdown, limiter stall, or regression |
| `LatencySloSlowBurn` (post-M5) | Multi-window burn rate > **6x** (5% of 28d budget burned in 6 h) on both 6 h and 30 min windows | Warning | Investigate during work hours; compare against recent preset/deploy |

### 5.2 Operational, reliability & cost alerts

| Alert | Condition | Severity | Runbook cue |
|---|---|---|---|
| `InvariantViolation` | `increase(wk_invariant_violations_total[5m]) > 0` | **Critical** | Stop deploys; inspect offending invariant (I1–I11) SQL query immediately |
| `GlobalSpendCapHit` | `wk_spend_capped == 1` | **Critical** | Service returning 503 until 00:00 UTC (D-67); check abuse dashboard, decide whether to raise cap via CLI |
| `GlobalSpendCapApproaching` | `(spent + reserved) / cap >= 0.80` (Warning at 0.50 if before 12:00 UTC) | Warning | Check hourly spend velocity & registration count |
| `HighRunFailureRate` | `failed` runs > 5% of terminal runs over 15 min (min 10 runs) | **Critical** | Check `end_reason` breakdown (`provider_unavailable`, `timeout`, `crash_loop`, `internal_error`) |
| `ProviderFallbackSustained` | `wk_llm_fallbacks_total` > 20% of calls for any stage over 10 min, or `wk_llm_circuit_open == 1` for > 5 min | Warning | Check primary provider status page & account tier/spend cap |
| `WikimediaBlockedOr403` | `wk_wiki_blocked == 1` for > 2 min, or any HTTP 403 from Wikimedia | **Critical** | Verify compliant `WIKIMEDIA_USER_AGENT`, inspect rate/concurrency, pause admission if 403 |
| `TavilyFallbackHigh` | Tavily fallback > 30% of searches for 15 min, or daily credits >= 80% of `TAVILY_DAILY_CREDIT_CAP` | Warning | Wikimedia bottleneck; review limiter & reuse rate (`cost-guardrails.md` 4) |
| `DbPoolNearSaturation` | `used / max > 0.85` for 5 min on any process pool | Warning (Critical > 0.95) | Check slow queries, long transactions, or `max_connections` |
| `SseLagOrListenDown` | `wk_sse_listen_connected == 0` for > 30 s, or `wk_sse_event_lag_seconds` p95 > 2 s for 5 min | **Critical** | Check Postgres connectivity, `NOTIFY` lock contention, or api CPU |
| `StreamSelfTestFailed` | `wk_stream_selftest_ok == 0` (D-64) | Warning | Reverse proxy is buffering SSE; apply snippet in `07-deployment/reverse-proxy.md` |
| `EmailOutboxStalled` | `wk_email_outbox_backlog{status="retry_wait"} > 20` or any `failed` notification emails in 15 min | Warning | Check SMTP credentials, relay quota, and Mailpit/SPF/DKIM |
| `MaintenanceJobMissed` | `lease_sweep` > 2 min stale, or nightly `purge` > 26 h stale | **Critical** (sweep) / Warning (purge) | Check leader lock (`worker_heartbeats`) and worker logs |
| `RegistrationSurge` | Registrations > 50/hour (`multi-user-and-security.md` 6, D-55) | Warning | Inspect IP/domain patterns; prepare D-70 abuse playbook (domain allowlist / invite codes) |
| `RunCostCapSpike` | `end_reason = cost_cap` > 2% of runs over 1 h | Warning | Likely prompt loop, token accounting bug, or mispriced model (`cost-guardrails.md` 6) |

## 6. Structured logging and trace correlation (OBS-1, OBS-3, SEC-4)

All `api` and `worker` processes emit single-line JSON logs to `stdout` (captured by Docker's rotated `local` driver, `07-deployment/compose-and-config.md`).

### 6.1 Required fields

| Field | Example | Always present? | Notes |
|---|---|---|---|
| `ts` | `"2026-12-21T17:20:05.123Z"` | Yes | UTC ISO-8601 millisecond precision |
| `level` | `"INFO"` / `"WARN"` / `"ERROR"` | Yes | `INFO` default in prod |
| `service` | `"api"` / `"worker"` / `"cli"` | Yes | Plus `instance_id` (container hostname) |
| `event` | `"llm.call.settled"`, `"run.admitted"` | Yes | Dot-delimited stable event name (easy to grep) |
| `request_id` | `"req-9a81..."` | On HTTP requests | HTTP correlation id (also returned as `X-Request-Id`) |
| `user_id` | `"0194..."` | Whenever authenticated / run-scoped | Required by OBS-1 |
| `run_id` | `"0194..."` | Whenever run-scoped | Required by OBS-1; equals Langfuse `trace_id` (ADR-008) |
| `chat_id` | `"0194..."` | Whenever chat-scoped | Equals Langfuse `session_id` |
| `phase` / `stage` | `"writing"` / `"decide"` | Inside pipeline | Matches Prometheus `phase`/`stage` labels |
| `provider` / `model` | `"anthropic"` / `"claude-sonnet-5-5"` | On LLM/embed calls | Answering model (plus `fallback_from` if fallback) |
| `duration_ms` | `1420` | On timed operations | Integer ms |
| `cost_usd` / `tokens` | `0.0142` / `{in, out, cache_r, cache_w, reason}` | On LLM/embed settle | Mirrors `llm_usage` |
| `error_code` / `error_id` | `"provider_unavailable"` / `"err_7f2a"` | On errors | `error_id` returned to client; stack trace only in server log |

### 6.2 Strict redaction rules (SEC-4, MU-1)

A central logging processor scrubs every log event before serialization:
- **Never log:** `question` text, `answers` prose, Wikipedia passage text, `password`, `Authorization` headers, `Cookie` / refresh tokens, personal API token secrets, verification/reset tokens, email bodies, or raw client IPs (log only `ip_hash` if needed for rate-limit forensics).
- **Where content lives for debugging:** Self-hosted Langfuse (ADR-008, operator-only via SSH tunnel) holds full prompts, tool outputs, and model responses, correlated 1:1 by `trace_id = run_id` and masked for auth secrets.

## Open questions

1. Will Prometheus and Grafana run on the same VPS as WikiWooWoo (~600–800 MB RAM, `budgets-and-slos.md` 5.3) or on a separate monitoring box / managed free tier (e.g., Grafana Cloud)? Co-locating on a 16 GB VPS is tight with Langfuse.
2. Should load tests S1–S5 run automatically on a nightly CI schedule (against ephemeral Docker Compose) or only manually before releases and cap increases (M4/M6)?
3. Does the operator want PagerDuty/ntfy/Telegram webhook routing for `Critical` alerts (`OPS_WEBHOOK_URL`), or SMTP email only at launch?

## Decisions needed

1. **Load-testing tool for scenarios S1–S7?**
   - (a) Locust (Python) with a lightweight `gevent` fetch-SSE user and integrated Postgres invariant checks (I1–I11).
   - (b) k6 with a custom-compiled `xk6-sse` binary and a separate Python post-check script.
   - **Recommendation: (a).** Keeps the entire backend + test + load-test stack in Python, avoids maintaining a custom Go binary, and easily supports our 500-stream target and Bearer + `Last-Event-ID` + `event: reauth` protocol (D-69).

2. **Where do Prometheus and Grafana run at launch?**
   - (a) Lightweight Prometheus + Grafana (or VictoriaMetrics) in an optional `monitoring` Compose profile on the VPS only if the VPS has >= 24 GB RAM; on a 16 GB VPS, scrape from a small remote/managed collector (or expose `/metrics` to a host/external scraper) and run leader-based Postgres alert rules via `OPS_WEBHOOK_URL` / `OPS_ALERT_EMAIL`.
   - (b) Always run Prometheus + Grafana on the same VPS regardless of RAM.
   - (c) Skip Prometheus at launch; rely solely on Langfuse + Postgres SQL queries.
   - **Recommendation: (a).** Protects Postgres HNSW RAM on a 16 GB box while still guaranteeing full OBS-2 metrics and OPS-3 alerts from day one.

3. **When are load tests S1–S7 required as a gate?**
   - (a) Full S1–S6 before launch (M4) and before any `GLOBAL_MAX_ACTIVE_RUNS` increase above 10 (M6); 2-hour soak S7 before launch and before major persistence/concurrency refactors.
   - (b) S1–S5 on every PR in CI.
   - (c) Manual ad-hoc runs only.
   - **Recommendation: (a).** Running S1–S7 on every PR is too slow (~3 h total); gating launch, cap increases, and concurrency refactors catches real regressions without slowing daily iteration.
