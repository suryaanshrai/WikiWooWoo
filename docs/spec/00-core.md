# Spec: Core: scope, stack, layout, processes, state machine, config

Part of the implementation spec; start at `README.md`. Decisions log wins on conflict.

## 1. Scope (v1) & Out of Scope
- **In (v1):** Hosted multi-user English Wikipedia research app on 2 vCPU/8 GB VPS (`GLOBAL_MAX_ACTIVE_RUNS=2`, D-71/84); self-reg/verify/reset/Turnstile/JWT+personal tokens (D-54/69/75/76); chats (FR-17); Fast & Detailed operator-preset modes w/ fallback (D-27/61/68); interactive/non-interactive clarification + 3h expiry (D-46/53); shared Postgres+`halfvec(1536)` w/ 7d TTL purge & citation snapshots (D-51/52); 3/3/3 & cost caps; fetch-SSE replay + post-validation reveal (D-39); browser+SMTP outbox; Langfuse Cloud w/ redaction (D-72) & leader alerts (D-73); Research Map **Phase 0 capture only** (D-25); `Ctrl/Cmd+K` & evidence-trace UI (D-77); `/eval` + Claude judges (D-18).
- **Out (v1):** Non-English/non-Wiki sources; Research Map Phases 1–4; OAuth, billing, email change, MFA, account/chat delete; Postgres RLS; native mobile; fine-tuning; self-hosted Langfuse; VPS Prom/Grafana; per-user spend cap; user model picker (D-61).


## 2. Stack & Pinned Versions
(`02-backend/project-layout.md:110-154`, `03-frontend/stack.md:9-39`, `07-deployment/topology.md:77-181`)
- **Backend (`uv.lock`, pin majors):** python>=3.12,<3.13; fastapi>=0.135; uvicorn[standard]>=0.34; pydantic/-settings>=2.10; langgraph>=1.3.5; langgraph-checkpoint-postgres>=3.3; langchain>=1.7; langchain-core>=1.9.4; langchain-anthropic>=1.9; langchain-openai>=1.8.8; langchain-google-genai>=4.6; langchain-text-splitters>=1.2; psycopg[binary,pool]>=3.2; pgvector>=0.5,<0.6; alembic>=1.14; httpx[http2]>=0.28; selectolax>=1.0.2; tiktoken>=0.9; argon2-cffi>=23.1; pyjwt[crypto]>=2.10; aiosmtplib>=3.0; jinja2>=3.1; langfuse>=3.0; structlog>=25.1; prometheus-client>=0.21; typer>=0.15; pyyaml>=6.0; uuid-utils>=0.10. Dev: pytest, pytest-asyncio, hypothesis, testcontainers, respx, schemathesis, ruff, mypy, locust. Excl: langchain-postgres, langgraph-cli/-api, langchain-community, wikipedia, wikipedia-mcp, beautifulsoup4.
- **Infra:** Host Postgres (dev `pgvector/pgvector:pg16`), pgvector>=0.8/1.0, citext, no PgBouncer (D-44), Mailpit `v1.22`, Compose (uid 10001, read_only, cap_drop ALL, init, `172.30.0.0/24`).
- **Frontend (`pnpm`):** react/react-dom 19, ts 5 strict, vite 6/7, pnpm 9/10, tailwindcss 4, shadcn/ui (Radix), cmdk, lucide-react, geist WOFF2, motion 12+, react-router 7, @tanstack/react-query 5, zustand 5, react-hook-form 7, zod 3–4. Dev: vitest, TL, msw 2, playwright, axe-core, ESLint 9+jsx-a11y+Prettier, openapi-typescript.


## 3. Repo Layout
(`02-backend/project-layout.md:9-109`, `03-frontend/stack.md:62-115`)
- `config/`: `app.env.example`, `model-presets.yaml`, `pricing.yaml`; root: `compose.yaml`, `compose.dev.yaml`, `Dockerfile` (Node->uv->py3.12-slim)
- `evals/`: `plan.py`, `run.py`, `judge_batches.py`, `report.py`, `cases/`, `cassettes/`, `reports/`
- `backend/`: `pyproject.toml`, `uv.lock`, `alembic.ini`, `migrations/` (SQL + `PostgresSaver.setup()`), `tests/{unit,integration,api,fixtures}/`, `src/wikiwoowoo/{cli,core,db/repos,api/routes,auth,sources,indexing,retrieval,llm,agent,worker,templates/emails}/`
- `frontend/`: `index.html`, `public/theme-init.js`, `e2e/`, `src/{app,styles,components/ui,lib/{api,auth,sse,notifications},features/{auth,chats,runs,settings,research-map},test}/`


## 4. Processes & Maintenance Leader
(`01-architecture/overview.md:157-189`, `persistence-and-recovery.md:625-645`, `07-deployment/compose-and-config.md:26-129`)
- **api** (1/2; 0.75 CPU/512M/25s grace; `127.0.0.1:8080`, `:9090` metrics; PG pool 10+1 LISTEN): uvicorn 1 proc `--proxy-headers`, REST, SSE, `EventHub`, SPA, startup self-test.
- **worker** (1/2–3; 1.25 CPU/1.5G/45s grace; `:9091` TBD C-4; PG 15+15 cp+1 LISTEN+1 leader): admission (`pg_advisory_xact_lock(7001)`, `wk_queue`+2s poll), `WORKER_MAX_RUNS=25`, LangGraph runner, `to_thread` parse/chunk, `EmailDispatcher` (5s `SKIP LOCKED`), `/tmp/heartbeat` (15s; exit >60s), SIGTERM 30s drain.
- **migrate** (`ops`, `db_migrate_url`): `alembic upgrade head`, verify `vector`/`citext`, sync `PostgresSaver.setup()` autocommit. **cli** (`ops`): `wikiwoowoo` audited to `operator_audit` (TBD C-6).
- **Leader** (`pg_try_advisory_lock(LEADER_LOCK)` TBD §20.10): 5s ACK escalate+queue pos; 10s lease sweep+REL-5; 15s DB gauges; 60s clarify expiry+30m reminder+PG alerts+`HEARTBEAT_URL`; 5m invariants `I1..I11`; 1h auth/rate cleanup; 00:00 UTC spend rollover+`wk_queue`; 03:00 UTC+start 7d TTL purge(batch 100)+30d checkpoint prune(`adelete_thread`+`budget_ledger.result=NULL`)+daily self-test.


## 6. Run State Machine
(`01-architecture/state-machine.md:7-240`) Slot held iff `running`.
- **status:** queued, running, awaiting_clarification, completed, completed_with_gaps, failed, cancelled. **phase:** starting, analyzing, decomposing, searching, waiting_wikipedia, reading, retrieving, writing, validating, judging, revising, finalizing. **queued_reason:** new|resume_clarification|resume_crash|resume_drain.
- **end_reason (notify?):** completed: answered(Y); completed_with_gaps: gaps_reported|budget_exhausted|cost_cap|no_evidence(Y); failed: timeout|provider_unavailable|invalid_model_output|crash_loop|internal_error|collection_reset(Y); cancelled: user_cancelled(**N** D-70), inactivity_timeout(Y D-53), operator_cancelled(Y).
- **Transitions (1 tx `WHERE status=<from>`+event):** T1 `->queued`(api: ver, UQ, auto-chat, `wk_queue`); T2 `queued->running`(lock 7001, caps, 60s lease, `attempts+1`); T3 `running->awaiting`(clarify +3h, clear lease); T4 `awaiting->queued`(keep `queue_ts` D-66, `wk_queue`); T5 `running->queued`(lease exp `attempts<3`/drain); T6 `running->comp*`(answers+citations+notif+`answer.ready`); T7 `running->failed`(REL-5 300/900s/`attempts>=3`/fatal); T8/9 `q/run->cancel`(`user_cancelled` skipped/`operator_cancelled` notif); T10 `awaiting->cancel`(del cp; 3h TTL->`inactivity_timeout`+`run.expired`).
- **Invariants I1–I11:** caps, terminal absorbing, running=>lease, awaiting=>clarify&!lease, comp*=>answer, terminal=>notif, counters<=3, gap-free seq, user==chat owner, cost reserve, no purge if active. Chat `active<->archived`(409, stays active on inactivity); User `unverified->active<->disabled`.


## 16. Configuration
(`02-backend/project-layout.md:155-212`, `07-deployment/compose-and-config.md:130-157`, `09-sources/recommendation.md:239-253`)
```text
Req env: PUBLIC_BASE_URL, GLOBAL_DAILY_SPEND_CAP_USD, WIKIMEDIA_USER_AGENT_CONTACT(TBD C-2), SMTP_{HOST,PORT,FROM}, MODEL_PRESETS_PATH(/app/config/model-presets.yaml), PRICING_CONFIG_PATH(/app/config/pricing.yaml)
Req secrets (WK_SECRETS_DIR=/run/secrets, 0400): db_app_url, db_migrate_url, jwt_signing_key, token_pepper, selftest_key, active {anthropic,openai,gemini}_api_key, smtp_password, tavily_api_key, langfuse_{public,secret}_key, turnstile_secret_key
Opt defaults: LANGGRAPH_STRICT_MSGPACK=true, GLOBAL_MAX_ACTIVE_RUNS=2 (max 2, D-84), PER_USER_MAX_ACTIVE_RUNS=2, WORKER_MAX_RUNS=25, RUN_{LEASE=60,HEARTBEAT=15}_SECONDS, RUN_MAX_ACTIVE_SECONDS_{FAST=300,DETAILED=900}, CLARIFICATION_{TTL=3h,REMINDER_BEFORE=30m}, INDEX_TTL=7d, CHECKPOINT_RETENTION_DAYS=30, BROWSER_ACK_SECONDS=30, RUN_COST_CAP_USD=0.50, USER_DAILY_RUN_QUOTA=20, SUBMIT_PER_MIN=10, REGISTER_{PER_IP=5,GLOBAL=100}_HOUR, REGISTRATION_MODE=open, CAPTCHA_ENABLED=true, TURNSTILE_SITE_KEY=<key>, FORWARDED_ALLOW_IPS=127.0.0.1(172.30.0.1 prod), EMBEDDING_{MODEL=openai:text-embedding-3-small,DIMENSIONS=1536}, RETRIEVAL_STRATEGY_{FAST,DETAILED}=R3, FAST_{CLARIFY_POSITION=before_search,VALIDATOR_ENABLED=true,LIGHT_JUDGE_ENABLED=false}, WIKIMEDIA_{MAX_CONCURRENCY=3,RATE_PER_MIN=150(TBD C-1)}, SEARCH_CANDIDATES=10, OVERVIEW_CHARS=600, MAX_{ARTICLE_WIKITEXT=1000000,HTML=10000000}_BYTES, MAX_LOOKUPS_PER_RUN=3, TAVILY_{FALLBACK_ENABLED=true,FALLBACK_WAIT_SECONDS=5,DAILY_CREDIT_CAP=500}, LLM_MAX_CONCURRENCY_{ANTHROPIC=15,OPENAI=20,GOOGLE=15}, DB_{API=10,WORKER_APP=15,WORKER_CP=15}_POOL_MAX, METRICS_PORT=9090/9091(TBD C-4), SMTP_TLS_MODE=starttls, EMAIL_INCLUDE_ANSWER_SUMMARY=true, LANGFUSE_{ENABLED=true,HOST=https://cloud.langfuse.com}, OPS_{ALERT_EMAIL,WEBHOOK_URL}="", {HEARTBEAT,BACKUP_HEARTBEAT}_URL="", RESEARCH_MAP_{ENABLED,INSIGHTS_ENABLED}=false
```
