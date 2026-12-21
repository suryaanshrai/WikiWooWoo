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
