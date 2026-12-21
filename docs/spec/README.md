# Implementation spec (index)

Build contract for implementation agents. Read this file, then only the spec files your milestone needs, then the `Read:` doc pointers in that milestone. `docs/00-frd/decisions-log.md` wins on any conflict.

| File | Covers |
|---|---|
| `00-core.md` | Core: scope, stack, layout, processes, state machine, config |
| `01-database.md` | Database schema |
| `02-api.md` | HTTP API and streaming |
| `03-agent.md` | Agent graph, Wikipedia ingestion, retrieval, LLM providers |
| `04-security-notify.md` | Auth, security, notifications |
| `05-frontend.md` | Frontend and research map |
| `06-ops-tests.md` | Observability, testing, evals |

## Spec files per milestone

| Milestone | Spec files |
|---|---|
| M0 Scaffold/DB/CLI | `00-core.md`, `01-database.md` |
| M1 Auth/Chats/Health | `00-core.md`, `02-api.md`, `04-security-notify.md` |
| M2 Wiki/Ingest/Retrieval | `01-database.md`, `03-agent.md` |
| M3 LLM gateway/Ledger | `00-core.md` (config), `03-agent.md` (LLM providers), `06-ops-tests.md` (redaction) |
| M4 Runs/Queue/Worker/SSE/Notifications | `00-core.md`, `01-database.md`, `02-api.md`, `04-security-notify.md` |
| M5 Fast and detailed graphs | `00-core.md` (state machine), `03-agent.md` |
| M6 Frontend SPA | `02-api.md`, `05-frontend.md` |
| M7 Evals and calibration | `06-ops-tests.md` |
| M8 Ops/Faults/Load/Deploy | `00-core.md`, `06-ops-tests.md` |

Precedence: `00-frd/decisions-log.md` (D-01..D-78, later wins) > `00-frd/consistency-review.md` > docs. TBDs: §20.

## 19. Build Milestones (M0..M8)
- **M0 (Scaffold/DB/CLI):** Layout, `pyproject.toml`, `compose.dev.yaml`, `Dockerfile`, `core/*`, Alembic DDL (v1+Phase 0, `halfvec(1536)`, `PostgresSaver.setup()`), `db/{pools,context}`, CLI. *Tests:* `migrate` idempotent; config/log/`UserContext` unit; DDL+`collection reset` int. *Read:* `02-backend/project-layout.md:9-275`, `01-architecture/persistence-and-recovery.md:60-583`, `11-research-map/implementation-plan.md:33-46`, `07-deployment/database-ops.md:13-195`.
- **M1 (Auth/Chats/Health):** `auth/*`, Turnstile+kill switch, users/chats/limits repos & routes, CSP. *Tests:* argon2id/JWT/rotation/reuse/HMAC/Turnstile unit; register->Mailpit->verify->login->refresh->logout, 403/409/429, MU-1 404, `/healthz`/`/readyz` int. *Read:* `01-architecture/multi-user-and-security.md:7-227`, `02-backend/api-contracts.md:9-191,488-497`, `07-deployment/reverse-proxy.md:158-236`.
- **M2 (Wiki/Ingest/Retrieval):** `sources/*`, `indexing/*`, `llm/embeddings`, `retrieval/*`, `repos/collection`. *Tests:* Parsoid/chunker/RRF/Gemini L2 unit; `wiki_permits`+Tavily >5s, claim-row dedupe, 7d TTL filter+purge+active-run survival, `run_evidence` int. *Read:* `09-sources/recommendation.md:7-253`, `extraction.md:7-213`, `02-backend/indexing-and-retrieval.md:9-303`, `01-architecture/concurrency-and-budgets.md:110-178,257-281`.
- **M3 (LLM Gateway/Ledger):** `model-presets.yaml`, `pricing.yaml`, `llm/*`, `repos/ledger`, Langfuse redaction. *Tests:* preset/5-bucket/schema/breaker/fallback/redaction unit; `budget_ledger`(100% branch), 3/3/3 caps, $0.50, `daily_spend` 50% abandon & 503 int. *Read:* `02-backend/llm-providers.md:15-219`, `01-architecture/concurrency-and-budgets.md:179-256,282-325`, `05-performance/cost-guardrails.md:23-191`.
- **M4 (Runs/Queue/Worker/SSE/Notif):** runs/events/notif repos & routes, `EventHub`, `selftest`, `worker/*`, email templates. *Tests:* 20x dup `request_id`, caps(2 workers), `Last-Event-ID`, 6-stream 429, cancel, ACK vs 30s Mailpit+5-try backoff, 3h expiry+reminder, REL-5, 30s drain, `schemathesis`. *Read:* `01-architecture/state-machine.md:7-240`, `concurrency-and-budgets.md:20-109`, `02-backend/api-contracts.md:192-473`, `notifications.md:9-215`.
- **M5 (Fast & Detailed Graphs):** `agent/*`, runner wiring. *Tests:* `validator.py`(100% branch), SEC-3 XML/allowlist unit; offline fast/detailed graphs, clarify pause/resume+deploy fallback, FR-8 dual, judge <=1 loop, `Send` isolation, Phase 0 post-purge survival, `kill -9` resume. *Read:* `02-backend/agent-and-tools.md:9-390`, `08-langgraph/adoption-plan.md:60-205`, `pitfalls.md:31-115`.
- **M6 (Frontend SPA):** `frontend/`, `tokens.css`(D-58/77), `lib/*`, OpenAPI typegen, v1 screens+Evidence Trace+`Ctrl/Cmd+K`. *Tests:* Vitest+MSW (SSE/`reauth`/Web Locks/ACK/trace); Playwright+Mailpit E2E (all journeys, reload, 2-tab ACK, cancel, inactivity, dark, Try again prefill); `axe-core` 0 WCAG AA & 0 CSP. *Read:* `03-frontend/stack.md:9-233`, `screens.md:9-238`, `10-ui-design/tokens.md:7-250`, `components.md:20-270`, `accessibility.md:9-210`, `03-frontend/testing.md:9-129`.
- **M7 (Evals & Calibration):** `evals/{plan,run,judge_batches,report}.py`, 57 cases, cassettes, `/eval` & `/eval-label`. *Tests:* smoke green; 20-case calibration(`>=85%`, `kappa>=0.7`); E1–E7 lock fast flags/retrieval/presets; 57-case baseline passes §18 gates. *Read:* `06-evals-tests/eval-design.md:13-126`, `eval-skill-spec.md:5-103`, `eval-dataset.md:5-68`, `05-performance/embeddings-benchmark-plan.md:81-142`.
- **M8 (Ops/Faults/Load/Deploy):** Leader alerts, `wk-host-check.sh`, backups, prod `compose.yaml`+proxy snippets, fault suite, Locust S1–S7(M4). *Tests:* fault suite green; Locust M4 passes cap 10 on 2 vCPU/8 GB; `config check` & `selftest stream --long` pass; restore drill; smoke->`REGISTRATION_MODE=open`. *Read:* `07-deployment/compose-and-config.md:9-253`, `observability-and-alerts.md:9-187`, `reverse-proxy.md:9-236`, `rollout-checklist.md:9-164`, `05-performance/load-and-observability.md:9-196`.


## 20. Gaps & TBDs

C-1..C-7 resolved: recommended option for each (decisions-log D-79).
1. **C-1 (`WIKIMEDIA_RATE_PER_MIN`):** 150(D-40, rec.) vs 120(`09-sources/`).
2. **C-2 (UA env var):** `WIKIMEDIA_USER_AGENT_CONTACT`(rec.) vs `WIKIMEDIA_USER_AGENT`(`07-deployment/`).
3. **C-3 (`/v1/_selftest/stream` ticks):** 0/2/4s(`reverse-proxy.md`, rec.) vs 250ms(`api-contracts.md`).
4. **C-4 (Worker metrics port):** 9091(rec.) vs 9090(`project-layout.md`).
5. **C-5 (Email gauge):** `wk_email_outbox_backlog{status}`(rec.) vs `wk_email_outbox_depth`(`notifications.md`).
6. **C-6 (CLI surface):** `project-layout.md` omits `flags set`, `invites create`, `outbox stats/retry-failed`, `alert test`, `selftest stream --long`, `report spend --today` & uses `user` vs `users` (adopt full `07-deployment/` CLI, rec.).
7. **C-7 (Tavily resolution):** Confirm (a) resolve `page_id`/`rev_id` at Wikimedia fetch time.
8. **Test-strategy gaps (`consistency-review.md` §3):** Explicit tests for FR-8, FR-11, FR-17 rename/archive+409, FR-19, SEC-5 429s, OBS-1 log fields, OBS-2 `/metrics`, OBS-3 Langfuse outage, OPS-3 health/selftest/alerts.
9. **Operator host/account inputs:** VPS free disk & existing-site RAM/PG conns, host PG major, `pg_stat_statements`, proxy+Cloudflare CDN, subdomain/IPv6, provider RPM/TPM tiers, day-one `GLOBAL_DAILY_SPEND_CAP_USD`, Tavily plan, SMTP relay, `OPS_WEBHOOK_URL`, offsite S3 bucket.
10. **Open minor items:** Uncited `run_evidence.text` 30d prune; queued-run timeout; `LEADER_LOCK` int key; exact package minor versions (`re-check at implementation`).
