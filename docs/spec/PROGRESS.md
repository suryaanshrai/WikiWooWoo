# Implementation Progress

## M0

### What was built
- Root & container/env config:
  - `compose.dev.yaml` (`pgvector/pgvector:pg16` + `axllent/mailpit:v1.22`)
  - `Dockerfile` (multi-stage Node 24 -> uv Python 3.12 -> `python:3.12-slim` runtime as uid `10001`)
  - `.env.example`, `config/app.env.example`
- Backend scaffold & tooling:
  - `backend/pyproject.toml`, `backend/uv.lock`
  - `backend/alembic.ini`, `backend/migrations/env.py`, `backend/migrations/script.py.mako`
  - `backend/migrations/versions/0001_initial_schema.py` (v1 + Phase 0 DDL, `halfvec(1536)` + HNSW `halfvec_cosine_ops`, Invariant I2 absorbing terminal trigger on `runs`, autovacuum/fillfactor overrides, operational seeds for `wiki_limiter`, `wiki_permits`, `service_flags`, and `invites`, omitting legacy `research_maps`)
- Core (`backend/src/wikiwoowoo/core/`):
  - `config.py` (Pydantic Settings + `WK_SECRETS_DIR` loader, SEC-4 redaction, role validation, duration parsing)
  - `logging.py` (`structlog` JSON logger with OBS-1 fields and SEC-4/MU-1 redaction processor)
  - `metrics.py` (Prometheus metric definitions from `05-performance/load-and-observability.md` incl. D-79 C-5 `wk_email_outbox_backlog`)
  - `ids.py` (UUIDv7 generator, `err_...` IDs, `compute_request_fingerprint`)
  - `errors.py` (`AppError` hierarchy mapping to standard JSON error envelopes)
- Database (`backend/src/wikiwoowoo/db/`):
  - `context.py` (`UserContext` frozen dataclass + scope enforcement)
  - `pools.py` (`DatabasePools`, `create_app_pool`, `create_checkpointer_pool`, `register_vector_async`, keepalives, Windows `SelectorEventLoop` helper)
  - `migrate.py` (`run_migrations`: Alembic upgrade + extension verification + sync `PostgresSaver.setup()` + checkpoint autovacuum overrides)
  - `repos/__init__.py` (scaffold for M1+)
- CLI (`backend/src/wikiwoowoo/cli/`):
  - `main.py`, `collection.py`, `admin.py`, `common.py` (full D-79 C-6 CLI surface: `api`, `worker`, `migrate`, `health`, `config check`, `collection reset`, `article purge`, `db stats`, `users`, `spend-cap`, `report spend`, `flags set`, `invites create`, `outbox`, `alert test`, `audit note`, `selftest stream`, with `operator_audit` logging)
- Tests (`backend/tests/`):
  - Unit: `tests/unit/test_config.py`, `tests/unit/test_logging.py`, `tests/unit/test_context_ids_errors.py`, `tests/unit/test_cli.py`
  - Integration: `tests/integration/conftest.py`, `tests/integration/test_migrations_and_ddl.py`, `tests/integration/test_collection_reset.py`

### Exact commands to run tests
1. Start Postgres 16 + pgvector container:
   `docker compose -f compose.dev.yaml up -d --wait postgres`
2. Lint, typecheck, and run all M0 unit + integration tests:
   `cd backend && uv run ruff check src tests && uv run mypy src tests && uv run pytest -v`
   (Integration tests create/reset an isolated `wikiwoowoo_test` DB on `postgresql://wk_dev:wk_dev_password@127.0.0.1:5432/wikiwoowoo`, overridable via `WK_TEST_ADMIN_URL`.)

### Test result summary
- `uv run ruff check src tests`: `All checks passed!`
- `uv run mypy src tests`: `Success: no issues found in 29 source files`
- `uv run pytest -v`: `17 passed in 3.18s` (11 unit tests, 6 integration tests against `pgvector/pgvector:pg16` covering idempotent `migrate` + `PostgresSaver.setup()`, DDL/Phase 0/`halfvec(1536)`/I2 trigger/`DatabasePools`, `collection reset` active-run refusal and `--force` history survival, and C-6 CLI commands)

### Deviations from spec with reason
- Added an `invites` table in `0001_initial_schema.py` so the D-79 C-6 `wikiwoowoo invites create` command has durable backing without overloading `service_flags`.
- Added `configure_windows_event_loop()` in `db/pools.py` (invoked by `cli/main.py` and `tests/integration/conftest.py`) because `psycopg` async pools on Windows 11 require `WindowsSelectorEventLoopPolicy` instead of Python's default `ProactorEventLoop`.
- In `Dockerfile`, the frontend stage checks for `frontend/package.json` before running `npm ci && npm run build` so the Dockerfile remains valid before M6 creates `frontend/`.
- In `cli/main.py`, `api`, `worker`, and `selftest stream` defer to M1/M4 modules (`wikiwoowoo.api.app`, `wikiwoowoo.worker.main`, `wikiwoowoo.api.selftest`) which are not yet implemented in M0.

### TODOs left
- M1: Implement `wikiwoowoo.api.app`, auth (`argon2id`, JWT, personal tokens, Turnstile), chats, and health endpoints.
- M3: Add `config/model-presets.yaml` and `config/pricing.yaml` and wire `ANSWER_RESERVE_USD` validation into `config check`.
- M4: Implement `wikiwoowoo.worker.main`, `wikiwoowoo.api.selftest`, and direct SMTP alert delivery for `alert test` when `OPS_ALERT_EMAIL` is set.
- M6: Populate `frontend/` SPA.


## M1

### What was built
- Auth & security (`backend/src/wikiwoowoo/auth/`):
  - `passwords.py` (argon2id `m=19456,t=2,p=1`, constant-time dummy verification, NIST-style 10–128c password policy + common/breached list, email normalization, clean display/token name validation)
  - `tokens.py` (HS256 `JWTManager` with `kid` key rotation & 10m TTL, opaque SHA-256 email/reset/refresh tokens, `wwt_<8>_<32b>` personal API tokens with `HMAC-SHA256(pepper)`, 30s `RevocationCache`)
  - `turnstile.py` (`TurnstileVerifier` calling Cloudflare siteverify with both env `CAPTCHA_ENABLED` and DB `service_flags.captcha_enabled` kill switches)
  - `ip.py` (`FORWARDED_ALLOW_IPS`-aware `X-Forwarded-For` extraction and SHA-256 identifier hashing)
  - `email_sender.py` (minimal `aiosmtplib` helper `flush_outbound_emails` for M1 auth/Mailpit delivery, scrubbing verify/reset tokens post-send)
- Repositories (`backend/src/wikiwoowoo/db/repos/`):
  - `users.py` (users, `email_verifications`, `password_resets`, rotating `auth_sessions` with family reuse detection, `personal_tokens` enforcing max 10 active, `service_flags`, revocation loader)
  - `chats.py` (MU-1 `UserContext`-scoped CRUD, opaque base64url cursor pagination, `ensure_chat_active_for_run` returning `409 chat_archived`)
  - `limits.py` (Postgres fixed-window `rate_counters` + in-process `TokenBucketLimiter` for reads, `X-RateLimit-*`/`Retry-After` headers)
  - `outbox.py` (transactional `enqueue_email`)
- FastAPI HTTP API (`backend/src/wikiwoowoo/api/`):
  - `app.py` (`create_app` factory with lifespan-owned Postgres pools, Turnstile HTTP client, Alembic head check)
  - `deps.py` (`AppState`, `Annotated` dependencies, bearer JWT/personal-token auth, session-only & verified-email guards, CSRF `X-WK-CSRF: 1` + same-origin `Origin` check, read token bucket)
  - `schemas.py` (`extra="forbid"` `StrictRequest` models for all M1 auth, profile, token, chat, and health endpoints)
  - `errors.py` (canonical JSON error envelope handlers for `AppError`, 422 validation errors, HTTP errors, and 500 catch-all without stack traces)
  - `middleware.py` (app-managed CSP & security headers per D-78, `Cache-Control: no-store` on `/v1/*`, `Referrer-Policy: no-referrer` on `/verify`/`/reset`, OBS-1 request logging, OBS-2 Prometheus counters/histograms)
  - `routes/auth.py`, `routes/me.py`, `routes/chats.py`, `routes/health.py`
- Tests (`backend/tests/`):
  - Unit: `tests/unit/test_auth.py` (8 tests: argon2id, validation, JWT `kid` rotation/expiry, revocation cache, personal token HMAC, Turnstile + kill switch via `respx`, IP extraction + token bucket, cursor + CSP)
  - Integration: `tests/integration/test_auth_chats_health.py` (6 tests against Postgres 16 + Mailpit: register->Mailpit->verify->login->refresh->reuse->logout, Turnstile + kill switch + `extra="forbid"`, unverified 403 + personal token 409 cap + scopes + revoke, 429 headers + password reset preserving personal tokens with notice email, MU-1 404 isolation + chat cursor pagination + archived 409, `/healthz`/`/readyz` incl. `spend_capped` 200 & failed listen 503 + CSP headers)

### Exact commands to run tests
1. Start Postgres 16 + pgvector and Mailpit containers:
   `docker compose -f compose.dev.yaml up -d --wait mailpit postgres`
2. Lint, typecheck, and run all unit + integration tests:
   `Set-Location backend; uv run ruff check src tests; uv run mypy src tests; uv run pytest -v`

### Test result summary
- `uv run ruff check src tests`: `All checks passed!`
- `uv run mypy src tests`: `Success: no issues found in 52 source files`
- `uv run pytest -v`: `31 passed, 7 warnings in 7.28s` (all 19 unit tests and 12 integration tests passing against `pgvector/pgvector:pg16` and `axllent/mailpit:v1.22`; warnings are `httpx` deprecation notices for per-request `cookies=...` in integration tests)

### Deviations from spec with reason
- `/readyz` checks Postgres `SELECT 1`, `alembic_version`, and `service_flags.spend_capped`; the `listen` status uses an injectable `listen_health_check` callback on `AppState` and defaults to `"ok"` when Postgres is reachable until M4 attaches `EventHub`.
- `api/auth` register/login/reset-request commit `rate_counters` increments before raising `429` or invoking Turnstile so failed/rate-limited requests stay durably counted.
- Added a minimal `auth/email_sender.py:flush_outbound_emails` SMTP helper so M1 integration tests verify real Mailpit delivery and post-send token scrubbing before M4 implements the full worker `EmailDispatcher` and retry loop.
- `REGISTRATION_MODE=domain_allowlist` and `invite_only` enforcement are deferred beyond `closed`/`open` since launch mode is `open` (D-75).

### TODOs left
- M4: Attach `EventHub` `LISTEN` health callback to `app.state.wk.listen_health_check`, implement `/v1/_selftest/stream`, and replace test-time `flush_outbound_emails` calls with the worker `EmailDispatcher` (5-attempt backoff + leader alerts).
- M4/M6: Add `runs` endpoints (returning `409 chat_archived` via `chats_repo.ensure_chat_active_for_run`) and frontend auth/chat flows.


## M2

### What was built
- Wikimedia sources & limiter (`backend/src/wikiwoowoo/sources/`):
  - `limiter.py` (shared Postgres `wiki_permits` 3 slots/60s lease + `wiki_limiter` cap 10/150 req/min/`blocked_until`, `LISTEN wk_wiki` + jittered poll, >2s `on_waiting`, >5s `SearchFallbackTriggered` for Tavily)
  - `tavily.py` (flag-gated search-only fallback on `en.wikipedia.org`, `rate_counters` daily credit cap, URL->title mapping dropping non-article namespaces/other langs; D-79 C-7 resolved at fetch time)
  - `extractor.py` (`selectolax` Parsoid HTML + TextExtracts fallback, identity check on `content-revision-id`/`mw:pageId`, disambiguation check, NUL strip + NFC, lead/prose/lists/Infobox/`table.wikitable`(<=50 rows)/`$TeX$`/`pre`, drop noise/refs/skipped sections, `.hatnote` metadata, 200k char cap, `build_anchor_url` requiring `anchor_verified`)
  - `wikimedia.py` (raw `httpx[http2]` client, compliant `User-Agent` per D-79 C-2, timeouts 5/15(30 HTML)/45s, 1MB/10MB caps, 2 retries + `Retry-After<=10s` + global backoff, `maxlag=5` bg only, Action API search + REST fallback + lookup, Parsoid HTML fetch + TextExtracts fallback, SEC-3 host allowlist)
- Shared collection repo & indexing (`backend/src/wikiwoowoo/db/repos/collection.py`, `backend/src/wikiwoowoo/indexing/`):
  - `collection.py` (shared collection repo without `user_id` scoping: `get_reusable_article` w/ `FOR SHARE`, `lookup_collection_status`, `try_claim_article`, `renew_article_lease`, atomic `publish_article` + `pg_notify('wk_article')`, `mark_article_failed`, `purge_expired_batch`, `purge_single_article`, `link_run_article`)
  - `chunker.py` (`tiktoken cl100k_base` section-first chunker: 300–450 target / 512 hard max incl. `context_prefix`, 1–2 sentence in-section overlap 40–70 tok, abbreviation-safe splitter + `RecursiveCharacterTextSplitter` fallback, 400 chunk cap)
  - `pipeline.py` (`IngestionPipeline`: reuse check, claim-row dedupe, 30s lease heartbeat, `LISTEN wk_article` + 2s poll waiter loop up to 60s, definitive vs transient failure handling, `asyncio.to_thread` extraction/chunking, optional `reserve_fetch`/`settle_fetch` hooks)
  - `purge.py` (`purge_expired_articles` batch-100 TTL purge excluding active runs + `purge_article`)
- Embeddings & retrieval (`backend/src/wikiwoowoo/llm/embeddings.py`, `backend/src/wikiwoowoo/retrieval/`):
  - `embeddings.py` (`EmbeddingClient`: `openai:text-embedding-3-small`/`large` & `gemini-embedding-001` 1536d with `task_type` + L2 renormalization, batch<=100, 30s timeout, `max_retries=2`, optional `usage_recorder` hook, no fallback)
  - `strategies.py` (`Retriever` protocol + `R1` vector, `R2` FTS, `R3` Hybrid RRF default, `R4` +neighbours, `R5` +rerank hook; `READ ONLY` tx w/ `SET LOCAL hnsw.ef_search=64; hnsw.iterative_scan='relaxed_order'`, hard `expires_at > now()` filter, whole unexpired collection)
  - `snapshots.py` (`EvidenceSnapshotter`: `FOR SHARE` lock, `run_articles(retrieved)`, `E1..E40` deduped `run_evidence` snapshots, D-52 deep URLs, `load_run_evidence`)
- Tests (`backend/tests/`):
  - Unit: `tests/unit/test_m2_sources_and_indexing.py` (8 tests: Parsoid/identity/disambig/table cap/truncation/TextExtracts, Tavily URL mapping, chunker, RRF + Gemini L2, `EmbeddingClient` batching/no-fallback, `WikimediaClient` via `respx`)
  - Integration: `tests/integration/test_m2_wiki_ingest_retrieval.py` (4 tests against Postgres 16 + pgvector: `wiki_permits` + 5s Tavily fallback + global backoff, claim-row dedupe w/ 2 concurrent runs, 7d TTL hard filter + purge + active-run survival + `run_evidence` survival, R4/R5 + verified anchor URL)

### Exact commands to run tests
1. Start Postgres 16 + pgvector and Mailpit containers:
   `docker compose -f compose.dev.yaml up -d --wait mailpit postgres`
2. Lint, typecheck, and run all unit + integration tests:
   `Set-Location backend; uv run ruff check src tests; if ($LASTEXITCODE -eq 0) { uv run mypy src tests }; if ($LASTEXITCODE -eq 0) { uv run pytest -v }`

### Test result summary
- `uv run ruff check src tests`: `All checks passed!`
- `uv run mypy src tests`: `Success: no issues found in 69 source files`
- `uv run pytest -v`: `43 passed, 7 warnings in 17.04s` (27 unit tests, 16 integration tests; 7 pre-existing M1 `httpx` cookie deprecation warnings)

### Deviations from spec with reason
- `chunks.tsv` uses the M0 migration's unweighted `to_tsvector('english', context_prefix || ' ' || text)` column without altering `0001_initial_schema.py`; `R2`/`R3` rank via `ts_rank_cd(c.tsv, q)` against it.
- `IngestionPipeline` and `EmbeddingClient` accept optional `reserve_fetch`/`settle_fetch` and `usage_recorder` callbacks so M2 runs standalone and M3/M5 plug straight into `budget_ledger`/`llm_usage` without circular dependencies.
- `tavily` daily credit tracking reuses `rate_counters` (`subject='service:tavily'`, `bucket='daily_credits'`) rather than adding a new table.
- `build_retriever("R5")` takes an optional `rerank_fn` callback until M3 adds `ModelGateway`.

### TODOs left
- M3: Wire `EmbeddingClient.usage_recorder` into `llm_usage` / `budget_ledger` and provide the LLM reranker callback for `R5`.
- M4: Schedule `purge_expired_articles` on the maintenance leader (startup + 03:00 UTC) and emit `wikipedia.waiting` / Tavily fallback run events from runner callbacks.
- M5: Wire `IngestionPipeline.ensure_article` into `fetch_article` tool with `budget_ledger` reserve/settle callbacks and `run_evidence` snapshot loading.


## M3

### What was built
- Operator config YAMLs (`config/`):
  - `config/model-presets.yaml` (`active_presets`: `fast-p6-v1`, `detailed-p6-v1`, `map-v1`; `prompt_cache: true` on detailed `decide`/`write` only; timeouts per D-78)
  - `config/pricing.yaml` (effective-dated USD/1M token rates for Anthropic, OpenAI, Google Gemini models including scheduled rollovers for Gemini 3.8 Flash 2027-01-01 & Gemini 4 Hydrogen cache-write 2027-01-12, plus OpenAI/Gemini embedding models)
- LLM gateway, providers & tracing (`backend/src/wikiwoowoo/llm/`):
  - `errors.py` (typed LLM errors: `TransientProviderError`, `ProviderSafetyBlockError`, `ModelRefusalError`, `OutputParseError`, `InvalidModelOutputError`, `ProviderUnavailableError`, `CostReserveReachedError`, `PromptTooLargeError`)
  - `usage.py` (`TokenUsage` 5 mutually exclusive buckets & `normalize_usage_metadata` for Anthropic, OpenAI, Google Gemini)
  - `pricing.py` (`PricingConfig`, `PricingRate`, `effective_from` UTC lookup, `estimate_input_tokens`, reservation & settlement calculators)
  - `presets.py` (`StageConfig`, `PresetConfig`, `ModelPresetsConfig`, `compute_answer_reserve_usd`, `validate_presets_startup` fail-fast checks)
  - `schemas.py` (`StrictLLMOutput` base & `validate_structured_schema` enforcing `extra='forbid'`, title, all-required fields, no `anyOf`/`oneOf`)
  - `factory.py` (`build_chat_model` via `init_chat_model`, Anthropic no-temp/no-top_p/non-empty HumanMessage/Haiku 5.5 95k cap, OpenAI `max_completion_tokens`/`stream_usage`/`reasoning={"effort":"low"}`, Gemini explicit `max_retries` + safety-block conversion, Anthropic-only `cache_control` hygiene)
  - `breaker.py` (`CircuitBreaker`: 3 fails/60s -> open 60s, half-open probe, anti-self-lock bypass when all open, `wk_llm_circuit_open` gauge)
  - `gateway.py` (`ModelGateway` explicit async fallback loop, D-78 `max_retries=1` non-writer / `2` writer, per-provider semaphore, per-model DB reservation/settle/abandon, parse retry once on same model, `model.fallback` emission, OBS-2 metrics, `make_embedding_usage_recorder`)
  - `tracing.py` (`LangfuseTracer` Cloud D-72 fault-isolated wrapper, 5s timeout, `redact_trace_data` SEC-4 pre-export masking of emails/Bearer/`wwt_*`/API keys/URL creds/IPv4/secrets)
  - `__init__.py` (public exports)
- Ledger repository & config wiring:
  - `backend/src/wikiwoowoo/db/repos/ledger.py` (transactional `budget_ledger` 3/3/3 caps with D-34 failed-fetch cap, `llm_usage` reserve/settle/abandon with 100% run release & 50% `daily_spend` retention, `global_daily_cap_usd` tripping `service_flags.spend_capped`, HTTP 503 `service_capacity_reached` with midnight UTC `Retry-After`, `sweep_orphaned_reservations`)
  - `backend/src/wikiwoowoo/core/config.py` (wired `validate_presets_startup` into `validate_for_role(..., check_llm_yaml=True)` when both YAMLs exist)
- Tests (`backend/tests/`):
  - Unit: `tests/unit/test_m3_llm_gateway.py` (9 tests: presets/pricing startup validation, effective-date rollover, real YAML `config check`, 5-bucket normalization & cost, schema validator, provider quirks/cache hygiene/safety, breaker, gateway fallback/parse retry/exhaustion, Langfuse redaction & fault isolation)
  - Integration: `tests/integration/test_m3_ledger_and_gateway.py` (3 tests against Postgres 16 + pgvector: `budget_ledger` 3/3/3 caps & branches, `$0.50` / `ANSWER_RESERVE_USD` / `daily_spend` 50% abandon / HTTP 503 / orphan sweep, `ModelGateway` DB fallback + `EmbeddingClient` usage recorder)

### Exact commands to run tests
1. Start Postgres 16 + pgvector and Mailpit containers:
   `docker compose -f compose.dev.yaml up -d --wait mailpit postgres`
2. Lint, typecheck, and run all unit + integration tests:
   `Set-Location backend; uv run ruff check src tests; if ($LASTEXITCODE -eq 0) { uv run mypy src tests }; if ($LASTEXITCODE -eq 0) { uv run pytest -v }`

### Test result summary
- `uv run ruff check src tests`: `All checks passed!`
- `uv run mypy src tests`: `Success: no issues found in 81 source files`
- `uv run pytest -v`: `55 passed, 7 warnings in 14.14s` (36 unit tests, 19 integration tests; 7 pre-existing M1 `httpx` cookie deprecation warnings)

### Deviations from spec with reason
- `config/pricing.yaml` keys use canonical `provider:model` strings (e.g. `google_genai:gemini-3.8-flash`) matching `config/model-presets.yaml` and `EMBEDDING_MODEL` rather than slash-delimited keys, eliminating ambiguous mapping.
- `validate_for_role(..., check_llm_yaml=True)` still warns (instead of raising) when YAML files are absent so existing M0 config unit tests using default `/app/config/...` paths remain green; full startup validation runs whenever both YAML files exist.
- `coverage` is not installed in `pyproject.toml` dev deps, so `ledger.py` branch coverage was manually audited and every branch exercised directly in `test_m3_ledger_and_gateway.py`.
- `LangfuseTracer.flush_safely()` and `ModelGateway` emit structured warnings without raising when Langfuse is unavailable or disabled (ADR-008).

### TODOs left
- M4: Wire `raise_if_daily_spend_capped` into run submission (`POST /v1/runs`), schedule `sweep_orphaned_reservations` on the maintenance leader sweep, and run `daily_spend` midnight UTC rollover clearing `service_flags.spend_capped`.
- M5: Connect `ModelGateway`, `make_embedding_usage_recorder`, and `budget_ledger` (`reserve_search`/`reserve_lookup`/`reserve_fetch`) into the LangGraph fast/detailed nodes and tools.
- M5/M7: Wire `LangfuseTracer.create_callback_handler` into graph `astream` config and run live-provider contract smoke tests before enabling presets in production.


## M4

### What was built
- Repositories (`backend/src/wikiwoowoo/db/repos/`):
  - `events.py` (gap-free `seq` under run row lock, `event_key` idempotency, 16 KB payload check, `pg_notify('wk_events')`/`wk_user`, SEC-3 headline templates)
  - `notifications.py` (terminal notification creation with `user_cancelled` -> `skipped` per D-70, atomic browser ACK superseding unsent queued emails, `pending_browser` escalation, Jinja2 rendering with `select_autoescape(("html.j2", "html", "xml"))`)
  - `runs.py` (SEC-2 validation, T1..T10 state machine transitions: advisory-locked idempotent submit, T2 admission under `pg_advisory_xact_lock(7001)`, T3/T4 clarification pause/reply keeping `queue_ts`, T5a/T5b lease/drain requeue, T6/T7 complete/fail, T8/T9/T10a cancel, T10b 3h expiry + checkpoint deletion, REL-5 active-time sweep, 30m browser-only reminder, cursor-paginated list & `RunDetail`)
- Email templates & dispatcher:
  - `backend/src/wikiwoowoo/templates/emails/{run_finished,operator_alert}.{txt,html}.j2`
  - `backend/src/wikiwoowoo/worker/emails.py` (`EmailDispatcher`, D-78 5-attempt backoff `+1m, +5m, +30m, +6h`, permanent 5xx fail, 60s lease reclaim, auth>alert>run priority, post-send auth secret scrub, direct-SMTP + webhook bypass for `EmailOutboxStalled`, `wk_email_outbox_backlog{status}` gauge)
- SSE streaming & selftest:
  - `backend/src/wikiwoowoo/api/sse.py` (`EventHub` with dedicated `LISTEN wk_events`/`wk_user`, auto-reconnect, per-user 6-stream cap `429 too_many_streams`)
  - `backend/src/wikiwoowoo/api/selftest.py` (`GET /v1/_selftest/stream`, HMAC + 60s window + single-use nonce, 404 on invalid HMAC, 3 ticks at 0/2/4s per D-79 C-3, CLI entrypoint)
- HTTP API routes & wiring:
  - `backend/src/wikiwoowoo/api/run_schemas.py`
  - `backend/src/wikiwoowoo/api/routes/{runs,notifications,streams}.py`
  - Wired `EventHub`, `listen_health_check`, and routers into `api/{app,deps}.py`
- Worker & maintenance leader:
  - `backend/src/wikiwoowoo/worker/runner.py` (`RunWorker` with `LISTEN wk_queue`/`wk_cancel`, pluggable `RunExecutor`, lease heartbeats, cooperative cancel, 30s drain requeue, `/tmp/heartbeat` + `worker_heartbeats`)
  - `backend/src/wikiwoowoo/worker/leader.py` (`MaintenanceLeader` on session advisory lock `7002`: 5s notif escalate + `queue.position`, 10s lease/REL-5/orphan LLM sweeps, 15s DB gauges, 60s clarify reminder/expiry/outbox-stall alert, 00:00 UTC rollover, 03:00 UTC TTL purge + 30d checkpoint prune)
  - `backend/src/wikiwoowoo/worker/main.py` (`wikiwoowoo worker` entrypoint, metrics port `9091` per D-79 C-4, SIGTERM 30s drain)
- Circular import fix:
  - `backend/src/wikiwoowoo/llm/__init__.py` (lazy `__getattr__` for `GatewayResult`/`ModelGateway`/`make_embedding_usage_recorder` to prevent `db.repos.ledger` -> `llm` -> `llm.gateway` cycle)
- Tests (`backend/tests/`):
  - Unit: `tests/unit/test_m4_units.py` (6 tests: validation, templates, HTML autoescape/XSS, D-78 backoff/5xx, EventHub 6-stream cap, selftest HMAC/replay)
  - Integration: `tests/integration/test_m4_runs_worker_sse_notif.py` (6 tests against Postgres 16 + Mailpit: 20x dup `request_id`/403/404/409/429/503, 2-worker caps + drain, SSE `Last-Event-ID` + 6-stream 429 + selftest, cancel + ACK vs 30s Mailpit + 5-try backoff + 550 + scrub, 3h expiry + 30m reminder + REL-5 + crash_loop, `schemathesis` OpenAPI conformance)

### Exact commands to run tests
1. Start Postgres 16 + pgvector and Mailpit containers:
   `docker compose -f compose.dev.yaml up -d --wait mailpit postgres`
2. Lint, typecheck, and run all unit + integration tests:
   `Set-Location backend; uv run ruff check src tests; if ($LASTEXITCODE -eq 0) { uv run mypy src tests }; if ($LASTEXITCODE -eq 0) { uv run pytest -v }`

### Test result summary
- `uv run ruff check src tests`: `All checks passed!`
- `uv run mypy src tests`: `Success: no issues found in 97 source files`
- `uv run pytest -v`: `67 passed, 7 warnings in 19.32s` (42 unit tests, 25 integration tests; 7 pre-existing M1 `httpx` cookie deprecation warnings)

### Deviations from spec with reason
- Assigned `LEADER_LOCK_KEY = 7002` (session-level `pg_try_advisory_lock`) in `worker/leader.py` since §20.10 left the exact integer key TBD.
- `submit_run` uses `pg_advisory_xact_lock(hashtextextended('submit:' || user_id || ':' || request_id, 0))` to serialize 20x concurrent duplicate `request_id` requests cleanly without savepoint retry races.
- `RunWorker` accepts a pluggable `RunExecutor` (defaulting to a clean `internal_error` stub) until M5 wires the LangGraph fast/detailed graphs.
- `schemathesis` test validates `/openapi.json` schema and live responses for `/healthz`, `/readyz`, `GET /v1/runs`, and `POST /v1/runs` in-process via `ASGITransport` without fuzzing destructive auth endpoints.

### TODOs left
- M5: Wire LangGraph fast/detailed runner into `worker/main.py` (`RunExecutor`) and emit full stage/tool events during execution.
- M6: Build SPA consumers for `POST /v1/runs`, `/v1/runs/{id}/events`, `/v1/stream`, and multi-tab notification ACK.
- M8: Run Locust S1–S7 load tests against the M4 worker/queue/SSE stack and deploy `selftest stream --long` validation behind the production proxy.


## M5

### What was built
- Agent package (`backend/src/wikiwoowoo/agent/`):
  - `__init__.py` (public exports)
  - `state.py` (`FLOW_VERSION = 1`, primitive-only `ResearchState` TypedDict with `NotRequired` optionals, `RemainingSteps`, `operator.add` and `merge_unique_str` reducers, `revision_triggered` crash-safe bool)
  - `schemas.py` (flat, all-required `StrictLLMOutput` models: `AnalyzeInitialOutput`, `InterpretationCandidate`, `AmbiguityScoreOutput`, `PickArticlesOutput`, `SubQuestionDraft`, `DecomposeOutput`, `CoverageItem`, `DecideActionOutput`, `ClaimDraft`, `SectionDraft`, `GapItem`, `AnswerDraft`, `ClaimJudgment`, `JudgeVerdict`, plus `ClarificationReply` for LangGraph `interrupt`)
  - `prompts.py` (SEC-3 `neutralize_untrusted_xml` escaping `<passage>`, `<wikipedia_overview>`, `<hatnote>` breakouts + control chars, verbatim `UNTRUSTED_DATA_CLAUSE`, cacheable two-layer prompt builders for all nodes)
  - `validator.py` (deterministic `validate_citations` enforcing unknown-label drop, uncited material claim -> `unverified_claim` gap, lexical drift warnings, `>30%` writer retry once, `is_key <= 5` cap, sequential `1..N` numbering, D-52 `CitationSnapshot` URL/permalink builder, `enforce_rejection=False` eval-arm mode, `append_systemic_gaps`, `decide_terminal_status`)
  - `tools.py` (`AgentDeps`, SEC-3 `is_candidate_allowed` + query/title validation, `exec_search_wikipedia` with `budget_ledger` replay + waiting/Tavily callbacks + `in_collection` lookup, `exec_lookup_titles`, non-raising Send-safe `exec_fetch_article` resolving Tavily titles at fetch time per D-79 C-7, `exec_retrieve_passages` with `READ ONLY` tx + `EvidenceSnapshotter`, `persist_phase0_metadata` for `sub_questions`/`run_articles(cited)`/`topics`/`run_topics`)
  - `graphs.py` (`build_fast_graph` honoring `FAST_CLARIFY_POSITION`/`FAST_VALIDATOR_ENABLED`/`FAST_LIGHT_JUDGE_ENABLED`, `build_detailed_graph` with D-35 pre-search lookup ambiguity, FR-8/D-46 non-interactive winner vs dual top-2, `decide` budget/step guards, `Send` fan-out + `defer=True` collect, `judge` `<=1` revision loop + `rewrite`, atomic single-tx `finalize` with `worker_id` lease fencing and `aprune("keep_latest")`)
  - `runner.py` (`AgentRunner` implementing M4 `RunExecutor` with `AsyncPostgresSaver`, `durability="sync"`, top-level `recursion_limit=60`, `version="v2"` interrupt detection, `resume_clarification` deploy-incompatible fallback, `resume_crash`/`resume_drain` checkpoint resume, `LangfuseTracer` fault-isolated hooks, `build_default_agent_runner`)
- Worker wiring:
  - `backend/src/wikiwoowoo/worker/main.py` (creates `cp_pool`, builds `AgentRunner` via `build_default_agent_runner` when `executor is None`, closes `WikimediaClient` and pools on shutdown)
- Tests (`backend/tests/`):
  - Unit: `tests/unit/test_m5_agent.py` (7 tests: strict schema validation for all LLM outputs, `validator.py` branch coverage, systemic gaps + terminal status priority, SEC-3 XML escaping + prompt builders, allowlist + input validation, ambiguity/FR-8 helpers + retry predicate)
  - Integration: `tests/integration/test_m5_agent_graphs.py` (5 tests against Postgres 16 + pgvector + `AsyncPostgresSaver`: fast graph happy path + Phase 0 post-purge survival, detailed `judge <= 1` revision loop + `rewrite`, clarify pause/resume + deploy fallback, FR-8 non-interactive dual + `Send` branch isolation, simulated crash resume without double search)

### Exact commands to run tests
1. Start Postgres 16 + pgvector and Mailpit containers:
   `docker compose -f compose.dev.yaml up -d --wait mailpit postgres`
2. Lint, typecheck, and run full unit + integration test suite:
   `Set-Location backend; uv run ruff check src tests; if ($LASTEXITCODE -eq 0) { uv run mypy src tests }; if ($LASTEXITCODE -eq 0) { uv run pytest -v }`

### Test result summary
- `uv run ruff check src tests`: `All checks passed!`
- `uv run mypy src tests`: `Success: no issues found in 107 source files`
- `uv run pytest -v`: `79 passed, 7 warnings in 23.64s` (49 unit tests, 30 integration tests; 7 pre-existing M1 `httpx` cookie deprecation warnings)

### Deviations from spec with reason
- Added `revision_triggered: NotRequired[bool]` to `ResearchState` so the detailed-mode `judge -> decide` single-loop decision is checkpointed in Postgres instead of using in-memory worker state.
- `run_articles(relation='cited')` strips `#anchor` from `citations.url` so `get_run_detail` groups `added`/`retrieved`/`cited` cleanly per article while `citations.url` retains the full D-52 deep-link anchor.
- `pick_articles` in fast mode skips the LLM call when `<= 3` eligible candidates exist and falls back to top-3 if the active preset omits the `pick_articles` stage.
- Simulated crash/resume integration test raises `RuntimeError` inside the runner and requeues via `requeue_run_on_drain` rather than spawning a separate OS process for `kill -9`; Postgres checkpoint and ledger replay execute across two distinct `AgentRunner` instances.
- `coverage` is not installed in `pyproject.toml`, so `validator.py` branch coverage was manually audited and every branch exercised directly in `test_m5_agent.py`.

### TODOs left
- M6: Build frontend SPA consuming runs, SSE events, clarification replies, and citations/evidence trace.
- M7: Run offline/live eval suite (E1–E7) to calibrate `FAST_*` flags, retrieval strategies, and model presets.
- M8: Add live-provider smoke test and cross-process `kill -9` fault-injection test against the full worker binary.


## M7

### What was built
- Eval dataset & rubric (`evals/`):
  - `evals/cases/cases.yaml` (all 57 cases copied byte-identically from `docs/06-evals-tests/cases.draft.yaml` per D-78; SHA-256 verified)
  - `evals/rubric.md` (`rubric_version: v1.0.0`, verbatim judge rubric prompt from `docs/06-evals-tests/eval-design.md` §3.1)
  - `evals/compose.yaml` (Postgres 16 + pgvector on 5433, Mailpit on 1026/8026 for isolated eval runs)
  - `evals/cassettes/smoke/` (125 pre-recorded offline JSON cassettes covering all 10 `smoke` cases in `fast` and `detailed` modes)
- Eval harness package (`evals/`):
  - `evals/__init__.py`, `evals/common.py` (dataset loader merging defaults, rubric/git helpers, JSON/JSONL I/O)
  - `evals/cassettes.py` (`CassetteStore`, `CassetteWikimediaClient` with injected failures/text appends, `CassetteGateway`, `DeterministicFakeEmbeddings`)
  - `evals/smoke_fixtures.py` (`ScriptedSmokeWikimedia`, `ScriptedSmokeGateway` for the 10 offline `smoke` cases)
  - `evals/metrics.py` (deterministic M1 citation validity supporting both numeric `citations` and `evidence_labels`, M6 must-cite, M9 clarification tp/fp/fn, M11 budget/ledger dedupe, M12 status, M13 latency p50/p95, M14 cost, M15 code injection, `key_facts` match, blind `bundle.json` builder truncating passages to 1,200 chars)
  - `evals/plan.py` (`--smoke`, `--suite`, `--tags`, `--cases`, `--modes`, `--presets`, `--models`, `--repeat`, `--judges`, `--offline`/`--live` D-59 defaults, `--record`, `--baseline`, `--concurrency`, `--max-cost` default `$5.00` abort, `--experiment`, `--no-judge`, `--tag-baseline`)
  - `evals/run.py` (executes planned jobs against Postgres via real `AgentRunner`, `AsyncPostgresSaver`, `IngestionPipeline`, `HybridRrfRetriever`, `runs_repo`, applying preconditions; writes `events.jsonl`, `answer.json`, `usage.json`, `ledger.json`, `bundle.json`, and `deterministic.json`)
  - `evals/judge_batches.py` (blind batches of 5 under `judges/`, stripping model/preset identifiers, validating judge JSON schema)
  - `evals/report.py` (majority/median aggregation, disagreement `uncertain` exclusion from M2/M3 num/denom, composite `Q`, value score, 10k bootstrap 95% CI, paired bootstrap diff vs baseline, §18/§4 gates, Cohen's kappa & agreement helper, `report.md`/`results.json`/`config.json`, non-zero exit on gate failure, `--tag-baseline`)
- Claude Code skills:
  - `.claude/skills/eval/SKILL.md` (orchestrates `plan.py` -> `run.py` -> `judge_batches.py` -> max 2 concurrent blind judge subagents -> `report.py`)
  - `.claude/skills/eval-label/SKILL.md` (`--draft` and `--agreement` calibration workflow per D-60)
- Tests (`backend/tests/`):
  - Unit: `backend/tests/unit/test_m7_evals.py` (5 tests: dataset copy & skills/rubric integrity, `plan.py` filters/D-59/`--max-cost`, cassette record/replay/injections, deterministic metrics & blind bundle, judge batching/aggregation/disagreement/bootstrap/kappa/report)
  - Integration: `backend/tests/integration/test_m7_eval_smoke.py` (1 end-to-end test: full 10-case × 2-mode offline smoke suite replayed from `evals/cassettes/smoke/` against real Postgres 16 + pgvector + `AsyncPostgresSaver` -> `judge_batches.py` -> synthetic judge replies -> `report.py`)

### Exact commands to run tests
1. Ensure Postgres 16 + pgvector and Mailpit containers are running:
   `docker compose -f compose.dev.yaml up -d --wait mailpit postgres`
2. Lint, typecheck, and run all unit + integration tests:
   `Set-Location backend; uv run ruff check src tests ..\evals; if ($LASTEXITCODE -eq 0) { uv run mypy src tests }; if ($LASTEXITCODE -eq 0) { uv run pytest -v }`

### Test result summary
- `uv run ruff check src tests ..\evals`: `All checks passed!`
- `uv run mypy src tests`: `Success: no issues found in 109 source files`
- `uv run pytest -v`: `85 passed, 7 warnings in 36.59s` (54 unit tests, 31 integration tests; 7 pre-existing M1 `httpx` cookie deprecation warnings)

### Deviations from spec with reason
- Copied `docs/06-evals-tests/cases.draft.yaml` to `evals/cases/cases.yaml` instead of deleting the source file, obeying the task rule not to edit `docs/` (outside appending to `docs/spec/PROGRESS.md`).
- In `evals/run.py`, `--live` mode raises a clear `RuntimeError` noting that real provider/Wikimedia API keys are required; offline cassette replay and scripted smoke fixtures run with zero keys and zero spend.
- On unaltered draft expectations in `evals/cases/cases.yaml`, `fetchfail-001` expects `status=completed`, whereas the real runner accurately emits `completed_with_gaps` (M12 = 9/10 = 90%) after the injected `http_503` fetch failure on `Eiffel Tower`. All other gates (M1, M2, M3, M5, M7, M9 P/R, M11, M15) pass on both modes in the offline smoke test.
- Added `evals/smoke_fixtures.py` and pre-recorded `evals/cassettes/smoke/` so the 10-case smoke suite replays deterministically offline with zero network calls.

### TODOs left
- Verify all 57 cases against live English Wikipedia (`verified: true`) before running the live baseline.
- Run 20-case calibration via `/eval-label --draft` and user review (target: claim agreement `>=85%`, Cohen's kappa `>=0.70`, correctness agreement `>=80%`, D-60).
- Run experiments E1–E7 (fast step set, clarify timing, retrieval R1–R5 & qrels, model presets Pareto, fast vs detailed value, judge loop 0 vs 1, chunk size 300/450/512) with live API keys.
- Run the full 57-case live baseline and tag with `--tag-baseline` after user approval once gates pass.
- Wire `--experiment <E1..E7>` matrix execution in `evals/plan.py` when running live experiments.

## M6

(Built by a Claude Code Sonnet subagent; full notes in `frontend/PROGRESS-M6.md`.)


## Built (frontend/)
- Stack: React 19, Vite, TS strict, react-router 7, TanStack Query, zustand, plain CSS tokens (Geist, light-dark(), accent hue 262, marker-yellow evidence trace). No Tailwind/shadcn/motion/cmdk/RHF: deliberate simplification.
- `src/lib/api/generated.ts` from backend OpenAPI (`openapi.json` dumped by `e2e/backend/serve.py --dump-openapi`; `npm run gen:api`). Needs `typescript@5` (openapi-typescript breaks on TS 7).
- `lib/auth` (in-memory token, Web Locks + BroadcastChannel refresh, 90s proactive refresh), `lib/api/client.ts` (401 -> single refresh + retry), `lib/sse` (parser, fetchStream: Last-Event-ID, 35s watchdog, reauth, backoff, 429 -> limited), `lib/notifications/coordinator.ts` (ring dedupe, lock, ACK with retry, toast, OS notification).
- Screens: login/register(+Turnstile)/verify/forgot/reset, AppShell (sidebar rename/archive, banners), Composer (fast/detailed, stable request_id), RunBlock (timeline, budget, queue, clarification, cancel, Try again/Ask again), AnswerView (claims, chips, popover, SourcesRail, gaps), Settings (account, prefs, theme, notifications, API tokens), Ctrl/Cmd+K palette.
- E2E backend: `e2e/backend/serve.py` runs real API + RunWorker + EmailDispatcher with a fake executor on DB `wikiwoowoo_e2e`, port 18080.

## Tests
- `npm test` (Vitest + MSW): 15 tests (parser, fetchStream reauth/401/429, api client 401 refresh, ACK dedupe, evidence trace, Try again prefill + request_id reuse).
- `WK_PW_CHROMIUM=<path to chrome.exe> npx playwright test` (or `npx playwright install chromium` first): 4 journeys incl. axe (wcag2a/aa/21aa/22aa) on login, register, home, answer, settings, dark.

## Not done / deviations
- Clarification, cancel, inactivity, 2-tab ACK are covered by unit tests only (no E2E); fake executor has no clarification path.
- No CSP check in E2E: SPA is served by `vite preview`, not FastAPI.
- Sidebar hidden under 800px (no mobile drawer). No research-map (post-v1).

## Backend gaps found
- API does not serve the SPA (`/app/static` copied by Dockerfile but no StaticFiles/SPA fallback mount in `api/app.py`).
- Turnstile site key not exposed by any endpoint; SPA uses build-time `VITE_TURNSTILE_SITE_KEY`.
- `RunDetail.answer` and `clarification` are untyped dicts in OpenAPI; claims carry `evidence_labels` (E1..) not citation numbers, SPA maps via `citations[].evidence_label`.
- `/v1/stream` `hello.pending_notifications` uses `id`, while `notification.due` uses `notification_id`.


## M8

### What was built
- Backend gaps (M6): `api/app.py` serves the SPA from `WK_STATIC_DIR` (default `/app/static`) with `index.html` fallback for non-API paths (404 for `/v1/*`, no path traversal); new public `GET /v1/config` (`api/routes/config.py`: `turnstile_site_key` empty when captcha disabled, `registration_mode`); SPA `Turnstile.tsx` reads it via `useSiteKey()` (fallback `VITE_TURNSTILE_SITE_KEY`); hello `pending_notifications[].id` renamed `notification_id` (repo + `UserStream.tsx`); OpenAPI + `generated.ts` regenerated.
- Deploy: `compose.yaml` (api 0.75 CPU/512M grace 45s, worker 1.25 CPU/1.5G grace 60s, `ops` profile `migrate`+`cli`, external Postgres via `host.docker.internal` in secret URLs, read-only rootfs, bridge 172.30.0.0/24), `deploy/proxy/{nginx.conf,Caddyfile,traefik-dynamic.yml}` (buffering/gzip off), `deploy/README.md` runbook, `.env.prod.example`, prod template stays `config/app.env.example`.
- Ops: `worker/alerts.py` (leader 60s PG evaluator: WorkerHeartbeatMissed, GlobalSpendCapHit/Approaching, HighRunFailureRate, RegistrationSurge; per-name cooldown 15m crit / 2h warn; `HEARTBEAT_URL` ping) wired into `MaintenanceLeader.run_60s_jobs`; `alert test` now sends via webhook AND `OPS_ALERT_EMAIL` and exits 1 if a configured channel fails; `deploy/scripts/{wk-host-check.sh,wk-backup.sh,wk-restore-drill.sh}` (pg_dump -Fc with D-70 exclusions piped to `age`, optional restic, restore drill into ephemeral pgvector container).
- Tests: `backend/tests/integration/test_m8_ops_faults.py` (SPA fallback + config, alert evaluator/cooldown, SMTP down -> retry_wait -> recovered, cross-process `kill -9` of a real worker subprocess (`tests/fixtures/crash_worker.py`, real `AsyncPostgresSaver` graph) -> lease sweep -> second process resumes from checkpoint, ledger row settled once, `attempts=2`). Fetch-failure, provider fallback, disconnect/`Last-Event-ID`, in-process crash resume are covered by M3/M4/M5/M7 tests.
- Load: `loadtest/locustfile.py` (S1-S7 classes) + `loadtest/seed_users.py`.

### Commands and results
- `cd backend; uv run ruff check src tests ..\evals ..\loadtest; uv run mypy src tests; uv run pytest` -> ruff clean, mypy 113 files clean, `89 passed`. Frontend: `npm test` 15 passed, `npm run build` ok.
- Locust smoke (fake backend): `uv run python ../frontend/e2e/backend/serve.py` (port 18080), `uv run python ../loadtest/seed_users.py 10`, `WK_LOAD_USERS=10 uv run locust -f ../loadtest/locustfile.py -H http://127.0.0.1:18080 --headless -u 5 -r 5 -t 15s S1Steady` (also S2/S3/S5): 0 failures on S1/S2/S5 (S2: never more than one 201 per request_id). S4/S6/S7 reuse S1 traffic. `compose.yaml` validated with `docker compose config`.

### Deviations
- SPA is a catch-all GET route registered last; `/metrics` stays on its own port. `RunDetail.answer`/`clarification` left untyped dicts (not cheap).
- Locust S3/S4/S6/S7 only produce the HTTP side; stub toggles, kill/drain, purge, SMTP drop are marked OPERATOR in the docstrings. Per-IP login rate limit (SEC-5) throttles a single load generator: locust honours Retry-After.
- Alerts not implemented in the evaluator (need Prometheus-only signals or are not yet instrumented): InvariantViolation, SseLagOrListenDown, DbPoolNearSaturation, MaintenanceJobMissed, WikimediaBlockedOr403, ProviderFallbackSustained, TavilyFallbackHigh, RunCostCapSpike, ServiceDown/DiskSpaceLow (host script + external monitor).
- First-deploy smoke gating uses a proxy allowlist because `REGISTRATION_MODE` only has effective open/closed behaviour.

### Operator TODOs
- Real-VPS load gate (Locust M4 at cap 10 on 2 vCPU/8 GB, plus S7 2h soak) NOT run. `config check`, `selftest stream --long`, `alert test` must be run behind the real proxy. Restore drill and offsite restic bucket not exercised. Docker image build and compose boot were not run here. Provide secrets, Turnstile keys, SMTP, `OPS_WEBHOOK_URL`, host Postgres roles/`pg_hba` for 172.30.0.0/24.
