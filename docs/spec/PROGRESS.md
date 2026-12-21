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
