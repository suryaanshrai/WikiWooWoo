# Backend project layout, dependencies, config, and CLI

Status: draft v0.1 (2026-12-21). Owner: backend (`docs/02-backend/`).

Requirements: FR-13, NFR-1, REL-1, REL-2, SEC-1, SEC-4, MU-1, OBS-1, OPS-1, OPS-3. Decisions: D-02, D-04, D-05, D-12, D-26, D-36, D-37, D-44, D-45, D-54, D-55, D-56, D-61, D-62, D-63, D-64, D-67, D-68, D-70.

Inputs: `../01-architecture/overview.md` 4, 5 & 9, `persistence-and-recovery.md` 4 & 7, `multi-user-and-security.md` 5 & 9, `../08-langgraph/adoption-plan.md` 12, `../07-deployment/compose-and-config.md`, `../07-deployment/database-ops.md` 4.2, `../07-deployment/observability-and-alerts.md` 5.1, `../05-performance/cost-guardrails.md` 5.3.

## 1. Repository and Python package layout

Monorepo with clean top-level separation between `backend/`, `frontend/`, `config/`, `evals/`, and `docs/`. Backend uses a `src/` layout managed with `uv` on **Python 3.12** (D-44, D-45).

```text
WikiWooWoo/
├── config/
│   ├── app.env.example              # Non-secret settings template (tracked in git)
│   ├── model-presets.yaml           # Operator presets per mode & stage (D-61, D-68)
│   └── pricing.yaml                 # Versioned model token rates with effective_from (cost-guardrails 5.3)
├── compose.yaml                     # Production Compose (07-deployment/compose-and-config.md)
├── compose.dev.yaml                 # Local dev override: Postgres+pgvector, Mailpit, optional Langfuse (D-05)
├── Dockerfile                       # Multi-stage: Node SPA build -> uv Python deps -> python:3.12-slim runtime
├── frontend/                        # React + Vite SPA (owned by 03-frontend/)
├── evals/                           # /eval harness, cases, cassettes, reports (owned by 06-evals-tests/)
└── backend/
    ├── pyproject.toml               # Pinned major constraints + ruff/mypy/pytest config
    ├── uv.lock                      # Committed lockfile (weekly upgrade behind smoke evals, D-45)
    ├── alembic.ini
    ├── migrations/
    │   ├── env.py                   # Sync psycopg driver for Alembic + checkpointer setup() step
    │   └── versions/                # Hand-written SQL migrations (expand-then-contract)
    ├── src/wikiwoowoo/
    │   ├── __init__.py
    │   ├── cli/                     # Typer/Click entrypoint: `wikiwoowoo ...`
    │   │   ├── main.py              # api, worker, migrate, health, config, selftest
    │   │   ├── collection.py        # collection reset, article purge, db stats (FR-13, D-26, D-70)
    │   │   └── admin.py             # user disable/enable/quota, spend-cap, report spend, audit note
    │   ├── core/
    │   │   ├── config.py            # Pydantic Settings reading app.env + WK_SECRETS_DIR (redacted repr, SEC-4)
    │   │   ├── logging.py           # structlog JSON + redaction processor (OBS-1, SEC-4)
    │   │   ├── metrics.py           # Prometheus counters/histograms (OBS-2)
    │   │   ├── ids.py               # UUIDv7 generator, request fingerprint helper
    │   │   └── errors.py            # Domain exception hierarchy -> standard API error envelope
    │   ├── db/
    │   │   ├── pools.py             # Lifespan-owned AsyncConnectionPool (app + checkpointer, D-44)
    │   │   ├── context.py           # UserContext (required by all private repos, MU-1)
    │   │   └── repos/               # One repo per aggregate; private queries MUST accept UserContext
    │   │       ├── users.py         # users, sessions, tokens, verifications, resets
    │   │       ├── chats.py         # chats (owned by UserContext)
    │   │       ├── runs.py          # runs, clarifications, sub_questions, answers, claims, citations
    │   │       ├── events.py        # Idempotent run_events insert + pg_notify (ADR-006)
    │   │       ├── ledger.py        # budget_ledger, llm_usage, daily_spend (ADR-005)
    │   │       ├── collection.py    # Shared articles, sections, chunks, article_sources (no user_id)
    │   │       ├── notifications.py # notifications + outbound_emails outbox (ADR-007)
    │   │       ├── limits.py        # wiki_limiter, wiki_permits, rate_counters, service_flags
    │   │       └── research_map.py  # topics, run_topics, research_maps (FR-16)
    │   ├── api/
    │   │   ├── app.py               # FastAPI factory, lifespan, OpenAPI SSE schema registration, static SPA
    │   │   ├── deps.py              # Auth dependency (JWT + personal token + revocation cache), rate limiters
    │   │   ├── hub.py               # EventHub: 1 LISTEN conn/process, in-memory user & run fan-out (ADR-006)
    │   │   ├── selftest.py          # Startup streaming proxy self-test (D-64)
    │   │   └── routes/              # auth.py, me.py, tokens.py, chats.py, runs.py, streams.py,
    │   │                            # notifications.py, research_map.py, health.py
    │   ├── auth/
    │   │   ├── passwords.py         # argon2id + bundled breached-password check (SEC-2)
    │   │   ├── jwt.py               # EdDSA/HS256 sign/verify with kid rotation
    │   │   ├── tokens.py            # Personal token generation + HMAC-SHA256(pepper, secret)
    │   │   └── revocation.py        # 30 s background cache of revoked sessions/tokens/disabled users
    │   ├── sources/
    │   │   ├── limiter.py           # Shared Postgres wiki_permits (3) + wiki_limiter (150/min) (ADR-014)
    │   │   ├── wikimedia.py         # Raw httpx client: Action API search/lookup + Parsoid/TextExtracts fetch (D-50)
    │   │   ├── tavily.py            # Flagged search-only fallback (en.wikipedia.org, D-63)
    │   │   └── extractor.py         # selectolax Parsoid HTML + TextExtracts parser (09-sources/extraction.md)
    │   ├── indexing/
    │   │   ├── chunker.py           # Section-first 300-450 tok (max 512) + 1-2 sentence overlap (D-32)
    │   │   ├── pipeline.py          # Claim-row dedupe, waiter loop, atomic ingest tx (ADR-010)
    │   │   └── purge.py             # 7-day TTL purge job + active-run guard (D-51)
    │   ├── retrieval/
    │   │   ├── strategies.py        # Pluggable Retriever protocol: R1..R5 (D-33)
    │   │   └── snapshots.py         # run_evidence + run_articles(retrieved) snapshotter (ADR-011)
    │   ├── llm/
    │   │   ├── presets.py           # Load & validate model-presets.yaml + pricing.yaml + ANSWER_RESERVE_USD
    │   │   ├── factory.py           # init_chat_model + provider quirk adapters (Claude/Gemini/OpenAI)
    │   │   ├── gateway.py           # ModelGateway: semaphores, circuit breaker, fallback chain, cost ledger
    │   │   ├── usage.py             # 5-bucket mutually exclusive usage_metadata normalizer
    │   │   └── embeddings.py        # Single collection EmbeddingClient (OpenAI / Gemini MRL L2 norm, D-62)
    │   ├── agent/
    │   │   ├── state.py             # Primitive-only ResearchState TypedDict (D-45)
    │   │   ├── schemas.py           # Flat all-required Pydantic structured output models
    │   │   ├── prompts.py           # Cache-ordered templates + XML untrusted-data framing (SEC-3)
    │   │   ├── validator.py         # Deterministic code citation validator + snapshot builder (FR-4)
    │   │   ├── tools.py             # Budget-checked search, lookup, fetch, retrieve wrappers
    │   │   ├── fast_graph.py        # Fast-mode StateGraph (eval-gated flags, D-30, D-65)
    │   │   └── detailed_graph.py    # Detailed-mode StateGraph (D-31, D-35, D-48)
    │   ├── worker/
    │   │   ├── main.py              # Worker lifecycle, SIGTERM 30 s drain (RunControl), heartbeat watchdog
    │   │   ├── admission.py         # Serialized advisory-lock slot scheduler (ADR-004)
    │   │   ├── runner.py            # LangGraph astream(v2) runner, lease heartbeat, cancel watch, REL-5 timer
    │   │   ├── leader.py            # Session advisory-lock maintenance leader (sweeper, expiry, purge, prune, alerts)
    │   │   └── mailer.py            # aiosmtplib EmailDispatcher + Jinja2 templates (ADR-007)
    │   └── templates/emails/        # Jinja2 plain-text + HTML templates (verify, reset, run_finished, alerts)
    └── tests/
        ├── unit/                    # Chunker, validator, ledger logic, usage normalizer, state transitions
        ├── integration/             # testcontainers Postgres: admission, dedupe, purge races, crash resume
        ├── api/                     # Contract tests (REST + SSE replay + auth + MU-1 isolation)
        └── fixtures/                # Golden Parsoid HTML revisions + fake LLM chat models
```

**MU-1 structural boundary:** Every private repository function in `db/repos/` takes `ctx: UserContext` as its first parameter and binds `WHERE user_id = $ctx.user_id`. A Ruff/custom AST check in CI flags any route handler calling SQL directly or omitting `UserContext` (`multi-user-and-security.md` 5).

## 2. Pinned dependencies (`backend/pyproject.toml`, Python 3.12)

Pin major versions in `pyproject.toml`, commit exact versions in `uv.lock`, and run weekly upgrades gated by the smoke eval suite (D-45, `../08-langgraph/adoption-plan.md` 12). Versions verified on 2026-12-21 where noted; mark unverified minor versions `re-check at implementation`.

### 2.1 Runtime dependencies

| Package | Constraint | Role | Notes |
|---|---|---|---|
| `python` | `>=3.12,<3.13` | Runtime | D-44; LangGraph 1.3 dropped 3.10 |
| `fastapi` | `>=0.135,<1` | HTTP API + native SSE (`EventSourceResponse`) | `adoption-plan.md` 12 (`re-check at implementation`) |
| `uvicorn[standard]` | `>=0.34,<1` | ASGI server (1 worker/container, `--proxy-headers`) | `re-check at implementation` |
| `pydantic` / `pydantic-settings` | `>=2.10,<3` | Validation (`extra="forbid"`), settings | `re-check at implementation` |
| `langgraph` | `>=1.3.5,<2` | `StateGraph`, `interrupt(response_schema=)`, `RunControl` | `adoption-plan.md` 12 |
| `langgraph-checkpoint-postgres` | `>=3.3,<4` | `AsyncPostgresSaver` + `PostgresSaver.setup()` | `adoption-plan.md` 12 |
| `langchain` | `>=1.7,<2` | `init_chat_model` | `adoption-plan.md` 12 |
| `langchain-core` | `>=1.9.4,<2` | Shared message & runnable core | `adoption-plan.md` 12 |
| `langchain-anthropic` | `>=1.9,<2` | Anthropic Claude | `adoption-plan.md` 12 |
| `langchain-openai` | `>=1.8.8,<2` | OpenAI chat + embeddings (`>=1.8.8` fixes Responses strict) | `pitfalls.md` 7.9 |
| `langchain-google-genai` | `>=4.6,<5` | Google Gemini chat + embeddings (`google-genai` SDK) | `adoption-plan.md` 12 |
| `langchain-text-splitters` | `>=1.2,<2` | Fallback token splitter | `adoption-plan.md` 12 |
| `psycopg[binary,pool]` | `>=3.2,<4` | Async Postgres pools, `LISTEN`/`NOTIFY`, checkpointer | `adoption-plan.md` 12 |
| `pgvector` | `>=0.5,<0.6` | `halfvec` / `vector` psycopg3 type adapter | `adoption-plan.md` 12 |
| `alembic` | `>=1.14,<2` | Hand-written SQL migrations | `re-check at implementation` |
| `httpx[http2]` | `>=0.28,<1` | Raw Wikimedia + Tavily + webhook HTTP client | D-50 (`re-check at implementation`) |
| `selectolax` | `>=1.0.2,<2` | Fast Lexbor Parsoid HTML extraction | `09-sources/extraction.md` 7 |
| `tiktoken` | `>=0.9,<1` | `cl100k_base` chunk token counting | `re-check at implementation` |
| `argon2-cffi` | `>=23.1,<26` | argon2id password hashing (OWASP params) | SEC-1 (`re-check at implementation`) |
| `pyjwt[crypto]` | `>=2.10,<3` | EdDSA / HS256 access JWT signing with `kid` | D-69 (`re-check at implementation`) |
| `aiosmtplib` | `>=3.0,<5` | Async SMTP client (STARTTLS/SMTPS, timeouts) | FR-10 (`re-check at implementation`) |
| `jinja2` | `>=3.1,<4` | Autoescaped email templates | `re-check at implementation` |
| `langfuse` | `>=3.0,<4` | Self-hosted Langfuse callback tracing | D-37 (`re-check at implementation`) |
| `structlog` | `>=25.1,<26` | Structured JSON logs (`run_id`, `user_id`) | OBS-1 (`re-check at implementation`) |
| `prometheus-client` | `>=0.21,<1` | `/metrics` exposition on internal port | OBS-2 (`re-check at implementation`) |
| `typer` | `>=0.15,<1` | `wikiwoowoo` CLI entrypoint | `re-check at implementation` |
| `pyyaml` | `>=6.0,<7` | `model-presets.yaml` & `pricing.yaml` | |
| `uuid-utils` | `>=0.10,<1` | Fast UUIDv7 generation (or stdlib `uuid.uuid7` when on 3.14+) | `re-check at implementation` |

### 2.2 Dev and test dependencies

`pytest`, `pytest-asyncio`, `testcontainers[postgres]`, `respx` (httpx mocking), `ruff`, `mypy`, `locust` (load tests, `../05-performance/load-and-observability.md`).

### 2.3 Explicitly excluded packages

`langchain-postgres` (pins `pgvector<0.4`, open filter bugs, `pitfalls.md` 1.7), `langgraph-cli` / `langgraph-api` (Enterprise license, D-36), `langchain-community`, `wikipedia` (2014 wrapper), `wikipedia-mcp`, `beautifulsoup4`.

## 3. Configuration and environment variables (`config/app.env` + `WK_SECRETS_DIR`)

Non-secret configuration is loaded from environment variables (`config/app.env`); secrets are loaded exclusively from files in `WK_SECRETS_DIR` (default `/run/secrets`, mode `0400`, never printed in logs or `repr`, SEC-4, `../07-deployment/compose-and-config.md` 3).

### 3.1 Required settings (startup refuses if missing or invalid)

| Key | Source | Description |
|---|---|---|
| `PUBLIC_BASE_URL` | env | Public HTTPS URL of the app (e.g. `https://research.example.com`) for verification links, email links, and SSE self-test |
| `GLOBAL_DAILY_SPEND_CAP_USD` | env | Hard daily LLM spend ceiling (no default; operator must size it, D-55, `cost-guardrails.md` 3.1) |
| `WIKIMEDIA_USER_AGENT_CONTACT` | env | URL + operator email formatted into `WikiWooWoo/<ver> (<contact>) httpx/<ver>` (Wikimedia policy, D-50) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM` | env | Outbound SMTP relay details (Mailpit in dev) |
| `MODEL_PRESETS_PATH` | env | Path to `model-presets.yaml` (default `/app/config/model-presets.yaml`) |
| `PRICING_CONFIG_PATH` | env | Path to `pricing.yaml` (default `/app/config/pricing.yaml`) |
| `db_app_url` | secret | Postgres connection string (`wk_app` role, DML only) |
| `db_migrate_url` | secret (`migrate`/`cli`) | Postgres connection string (`wk_migrate` role, DDL) |
| `jwt_signing_key` | secret | Ed25519 PEM or 32-byte key (JSON array with `kid` supported for zero-downtime rotation) |
| `token_pepper` | secret | 32-byte pepper for personal API token HMAC-SHA256 |
| `selftest_key` | secret | 32-byte HMAC key for `GET /v1/_selftest/stream` (D-64) |
| `anthropic_api_key`, `openai_api_key`, `gemini_api_key` | secrets | Required for every provider referenced in `active_presets` or `EMBEDDING_MODEL` |
| `smtp_password` | secret | Required when `SMTP_USERNAME` is set |
| `tavily_api_key` | secret | Required when `TAVILY_FALLBACK_ENABLED=true` (D-63) |
| `langfuse_public_key`, `langfuse_secret_key` | secrets | Required when `LANGFUSE_ENABLED=true` (D-37) |

### 3.2 Optional settings and defaults

| Key | Default | Ref |
|---|---|---|
| `LANGGRAPH_STRICT_MSGPACK` | `"true"` (set in container env before Python imports!) | D-45, `pitfalls.md` 4.2 |
| `GLOBAL_MAX_ACTIVE_RUNS` | `10` (target `50`) | D-40 |
| `PER_USER_MAX_ACTIVE_RUNS` | `2` | NFR-1, D-07 |
| `WORKER_MAX_RUNS` | `25` | `overview.md` 5.1 |
| `RUN_LEASE_SECONDS` / `RUN_HEARTBEAT_SECONDS` | `60` / `15` | REL-2 |
| `RUN_MAX_ACTIVE_SECONDS_FAST` / `_DETAILED` | `300` / `900` | REL-5, D-66 |
| `CLARIFICATION_TTL` / `CLARIFICATION_REMINDER_BEFORE` | `3h` / `30m` | D-53, D-66 |
| `INDEX_TTL` | `7d` | D-51, FR-20 |
| `CHECKPOINT_RETENTION_DAYS` | `30` | D-49 |
| `BROWSER_ACK_SECONDS` | `30` | FR-9, FR-10 |
| `RUN_COST_CAP_USD` | `0.50` | D-41 |
| `USER_DAILY_RUN_QUOTA` | `20` | D-55 |
| `EMBEDDING_MODEL` / `EMBEDDING_DIMENSIONS` | `openai:text-embedding-3-small` / `1536` | D-62 |
| `RETRIEVAL_STRATEGY_FAST` / `_DETAILED` | `R3` / `R3` | D-33 |
| `FAST_CLARIFY_POSITION` | `before_search` (`before_search\|after_search\|off`) | D-30, D-65 |
| `FAST_VALIDATOR_ENABLED` / `FAST_LIGHT_JUDGE_ENABLED` | `true` / `false` | D-30, D-65 |
| `WIKIMEDIA_MAX_CONCURRENCY` / `WIKIMEDIA_RATE_PER_MIN` | `3` / `150` | D-40 |
| `TAVILY_FALLBACK_ENABLED` / `TAVILY_FALLBACK_WAIT_SECONDS` / `TAVILY_DAILY_CREDIT_CAP` | `true` / `5` / `500` | D-63, `cost-guardrails.md` 4.2 |
| `LLM_MAX_CONCURRENCY_ANTHROPIC` / `_OPENAI` / `_GOOGLE` | `15` / `20` / `15` | `concurrency-and-budgets.md` 8 |
| `DB_API_POOL_MAX` / `DB_WORKER_APP_POOL_MAX` / `DB_WORKER_CP_POOL_MAX` | `10` / `15` / `15` | `concurrency-and-budgets.md` 9 |
| `REGISTRATION_MODE` | `open` (`open\|allowlist\|invite_only\|closed`) | D-55, D-70 abuse playbook |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` (proxy IP in prod) | SEC-5, `reverse-proxy.md` 5 |
| `SMTP_TLS_MODE` | `starttls` (`starttls\|smtps\|none`) | FR-10 |
| `EMAIL_INCLUDE_ANSWER_SUMMARY` | `true` | `notifications.md` |
| `LANGFUSE_ENABLED` / `LANGFUSE_HOST` | `true` / `http://langfuse-web:3000` | D-37 |
| `OPS_ALERT_EMAIL`, `OPS_WEBHOOK_URL`, `HEARTBEAT_URL` | `""` | OPS-3 |
| `RESEARCH_MAP_ENABLED` / `RESEARCH_MAP_INSIGHTS_ENABLED` | `false` / `false` (until FR-16 phases ship) | D-25 |

## 4. Local development Docker Compose (`compose.dev.yaml`, D-05, D-12)

Provides a self-contained local stack matching production Postgres+pgvector major version and Mailpit for SMTP verification, with optional Langfuse behind `--profile langfuse`:

```yaml
# Illustrative compose.dev.yaml
name: wikiwoowoo-dev

services:
  postgres:
    image: pgvector/pgvector:pg16            # match production Postgres major (D-05)
    environment:
      POSTGRES_USER: wk_dev
      POSTGRES_PASSWORD: wk_dev_password
      POSTGRES_DB: wikiwoowoo
    ports: ["127.0.0.1:5432:5432"]
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U wk_dev -d wikiwoowoo"]
      interval: 5s
      timeout: 3s
      retries: 10
    volumes: ["pg_dev_data:/var/lib/postgresql/data"]

  mailpit:
    image: axllent/mailpit:v1.22             # SMTP :1025, Web UI & REST API :8025 (D-12)
    ports:
      - "127.0.0.1:1025:1025"
      - "127.0.0.1:8025:8025"

  # Optional local Langfuse (start with: docker compose -f compose.dev.yaml --profile langfuse up -d)
  # Pulls upstream langfuse-web + langfuse-worker + clickhouse + redis + minio for trace testing (D-37)

volumes:
  pg_dev_data:
```

Local developer workflow:
1. `docker compose -f compose.dev.yaml up -d` (starts Postgres+pgvector + Mailpit).
2. `uv run wikiwoowoo migrate` (applies Alembic head + `PostgresSaver.setup()`).
3. Terminal 1: `uv run wikiwoowoo api --reload` (port `8080`).
4. Terminal 2: `uv run wikiwoowoo worker` (connects to Postgres, elects itself maintenance leader, sends emails to Mailpit).
5. Terminal 3: `cd frontend && npm run dev` (Vite dev server proxies `/v1`, `/healthz`, `/readyz` unbuffered to `127.0.0.1:8080`, `../03-frontend/skills-and-tooling.md` 1.1).

## 5. CLI command reference (`wikiwoowoo`)

Every mutating operator command writes an entry to `operator_audit` (actor = OS username, command, args, result, `persistence-and-recovery.md` 3.9).

| Command | Process / Profile | Purpose | Ref |
|---|---|---|---|
| `wikiwoowoo api [--host 0.0.0.0] [--port 8080] [--reload]` | `api` | Start uvicorn + FastAPI + EventHub + startup stream self-test | `overview.md` 5.1, D-64 |
| `wikiwoowoo worker` | `worker` | Start admission loop, LangGraph runner, email dispatcher, maintenance-leader election, heartbeat watchdog | `overview.md` 5.1 |
| `wikiwoowoo migrate` | `migrate` (one-shot) | Run `alembic upgrade head`, verify `vector` & `citext` extensions, run `PostgresSaver.setup()` on autocommit conn | `compose-and-config.md` 5, `pitfalls.md` 3.3 |
| `wikiwoowoo health api` | `api` healthcheck | Local HTTP `GET http://127.0.0.1:8080/readyz` (exit 0 on 200, 1 otherwise; no `curl` in image) | `compose-and-config.md` 2 |
| `wikiwoowoo health worker` | `worker` healthcheck | Assert `/tmp/heartbeat` mtime `< 45 s` (exit 0/1) | `compose-and-config.md` 2 |
| `wikiwoowoo config check` | deploy preflight | Validate `app.env`, `WK_SECRETS_DIR` file presence & `0400` perms, `model-presets.yaml`, `pricing.yaml`, and `ANSWER_RESERVE_USD` without starting servers | `compose-and-config.md` 6 |
| `wikiwoowoo collection reset [--wait SECONDS] [--force] [--yes]` | `cli` | Pause admission, refuse active runs unless `--force`, `TRUNCATE` collection tables, resume admission (history intact) | FR-13, D-26 |
| `wikiwoowoo article purge <page_id> [--yes]` | `cli` | Purge one article (vandalism remedy, respects active-run lock, keeps slim row) | D-70, T8 |
| `wikiwoowoo db stats` | `cli` | Print table sizes, live/expired chunk counts, HNSW bytes/chunk, connection usage | `database-ops.md` 4.2 |
| `wikiwoowoo spend-cap status` / `spend-cap set <usd>` | `cli` | Inspect daily spend or raise cap & clear `service_flags.spend_capped` immediately | D-55, D-67, `cost-guardrails.md` 3.2 |
| `wikiwoowoo report spend --from <YYYY-MM-DD> --to <YYYY-MM-DD>` | `cli` | Aggregate `llm_usage` (settled + abandoned) by `(provider, model)` for weekly billing reconciliation | `cost-guardrails.md` 5.4 |
| `wikiwoowoo user list [--status ...]`, `user disable <email>`, `user enable <email>`, `user quota <email> <n>` | `cli` | Operator user moderation, immediate session/token revocation, custom per-user daily run quota | `state-machine.md` 8, D-55 |
| `wikiwoowoo audit note "<message>"` | `cli` | Append manual incident/rotation note to `operator_audit` | `compose-and-config.md` 3.3 |
| `wikiwoowoo selftest stream` | `cli` | Run the end-to-end proxy streaming self-test on demand and print latency/buffering diagnostics | D-64 |

---

## Open questions

1. Should `backend/` expose Prometheus `/metrics` on a separate internal-only port (e.g. `9090` on `wk_app` network, never exposed by the reverse proxy) or as an authenticated/localhost-only route on `8080`?
2. Should `wikiwoowoo migrate` check for pending destructive (`contract`) migrations and require `--allow-contract` so `deploy.sh` can guarantee a pre-migration backup took place (`compose-and-config.md` 6)?
3. Should local `compose.dev.yaml` include a lightweight stub/mock mode for Wikipedia and LLMs (shared with Locust load tests in `05-performance/load-and-observability.md`) for offline frontend development?

## Decisions needed

1. **How should Prometheus `/metrics` be exposed by `api` and `worker`?**
   - (a) Dedicated internal-only HTTP metrics server per container (`METRICS_PORT=9090` on `wk_app` Docker network only, never proxied publicly).
   - (b) Route `/metrics` on the main FastAPI port `8080` blocked in reverse proxy config (requires a separate server for `worker` anyway).
   - **Recommendation: (a).** Works identically for both `api` and `worker`, eliminates any risk of accidentally exposing metrics through the user's existing reverse proxy, and takes ~10 lines with `prometheus_client.start_http_server`.

2. **Database query layer inside `backend/src/wikiwoowoo/db/repos/`:**
   - (a) Pure `psycopg` v3 async SQL with typed dataclasses/Pydantic row mappers (no ORM).
   - (b) SQLAlchemy 2.0 Core/ORM over `psycopg`.
   - **Recommendation: (a).** Matches our hand-written Alembic SQL migrations (`persistence-and-recovery.md` 4), shares the exact same `psycopg_pool.AsyncConnectionPool` driver as `AsyncPostgresSaver` and `pgvector`, and makes lock clauses (`FOR UPDATE SKIP LOCKED`, `FOR SHARE`, `pg_advisory_xact_lock`, `SET LOCAL hnsw.*`) explicit and reviewable.

3. **Should `backend/` use `uv` exclusively for dependency management and Docker builds?**
   - (a) Yes: `uv` + `pyproject.toml` + committed `uv.lock` (`uv sync --frozen --no-dev` in Dockerfile, aligned with `07-deployment/compose-and-config.md` 4 and `08-langgraph/adoption-plan.md` 12).
   - (b) `pip` + `pip-tools` (`requirements.txt`).
   - **Recommendation: (a).** Already assumed by `07-deployment/` and `08-langgraph/`, deterministic cross-platform lockfile, and fast container layer builds.
