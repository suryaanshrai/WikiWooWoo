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
