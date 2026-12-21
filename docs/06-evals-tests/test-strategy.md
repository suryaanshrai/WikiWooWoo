# Test strategy

Scope: automated tests that prove the system behaves (correctness, reliability, security). Answer *quality* is measured by evals (`eval-design.md`). Both gate releases (EVAL-2).

## 1. Pyramid

| Layer | Runs on | Speed | What it proves | Tools |
|---|---|---|---|---|
| Unit | every commit | < 30 s | Pure logic: chunker, citation validator, budget ledger rules, state transitions, cost accounting, RRF fusion, config/preset parsing | `pytest`, `hypothesis` (property tests) |
| Integration | every commit | 2-4 min | Code + real Postgres/pgvector: queue admission, ledger, run_events replay, ingestion dedupe, TTL purge, outbox | `pytest`, `testcontainers` (Postgres + pgvector image), `respx` for HTTP |
| Contract | every commit | < 1 min | HTTP API + stream event schemas match `02-backend/api-contracts.md` | `schemathesis` against OpenAPI, JSON Schema for events |
| Graph (offline) | every commit | 1-2 min | LangGraph fast/detailed flows with fake LLM + recorded Wikipedia | LangChain `GenericFakeChatModel` / scripted model, cassettes |
| E2E | pre-merge, nightly | 5-10 min | Browser flows on full stack (Compose) with stubbed LLMs | Playwright, Mailpit, fake LLM server |
| Fault injection | nightly | 10 min | Recovery under failure (section 4) | toxiproxy or respx side effects, process kill |
| Load | before release | 15 min | Caps, fairness, limiter (see `05-performance/`) | Locust (D-78) |
| Evals | smoke per merge, full before release | varies | Answer quality | `/eval` skill |

Rule: no test except evals and the optional `@live` smoke calls real LLMs or real Wikipedia. Deterministic tests use recorded fixtures (D-59).

## 2. Unit test targets (must exist before the module ships)

| Module | Cases | Req |
|---|---|---|
| Section extractor | Parsoid fixture -> nested sections with anchors; infobox kept as own section; tables to row lines (max 50 rows); captions dropped; 200k char cap in section order | FR-2, D-50 |
| Chunker | 300-450 token target, hard max 512; overlap 1-2 sentences; never crosses a section; chunk metadata (title, url#anchor, rev_id, section path) complete; property: concatenation of chunks covers all text | D-32 |
| Citation validator | every claim cites >= 1 chunk id; chunk ids belong to run evidence; unknown id -> claim dropped and gap added; quote/claim overlap check; empty answer handling | FR-4 |
| Budget ledger | search/fetch reserve before call; 4th search refused; reused article costs 0; failed fetch costs 0 but 4th failure refused (D-34); same idempotency key twice = one charge (resume safety) | NFR-3, REL-2 |
| Cost accounting | token -> USD per provider price table; cap crossing stops at next checkpoint; fallback calls counted (D-68) | D-41 |
| State machine | every allowed transition (T1-T10) and a sample of forbidden ones; terminal reasons map to notify yes/no table | `01-architecture/state-machine.md` |
| RRF fusion | ranks merge, ties stable, k parameter | D-33 |
| Request validation | question length, request_id format, clarification option ids | SEC-2 |
| Auth | password hashing (argon2), token expiry 10 min, refresh rotation, verification required, Turnstile server-side verification & `CAPTCHA_ENABLED` kill switch (D-76) | D-54, D-69, D-76 |

## 3. Integration tests (testcontainers Postgres + pgvector)

- Duplicate `request_id`: 20 concurrent POSTs with the same `(user, request_id)` -> exactly one run, all responses return it (NFR-2, FR-1).
- Admission: user with 3 submissions -> 2 running, 1 queued; global cap enforced across 2 worker processes; oldest eligible first (NFR-1, D-40).
- Clarification pause releases the slot; reply re-queues with original `queue_ts` (D-66).
- Overlapping ingestion: two runs fetch the same page concurrently -> one fetch, one article row, both runs linked (NFR-2, ADR-010).
- TTL purge: article ingested 8 days ago (fake clock) is excluded from retrieval before the purge job runs, and purged after; article linked to a non-terminal run survives; citation snapshots of past answers intact (D-51, D-52).
- Stream replay: client reconnects with `Last-Event-ID` -> receives only later events, no duplicates (FR-5).
- Outbox: notification row retried with backoff; result readable while notification `pending_retry` (FR-6, REL-4).
- Collection reset refused while runs are active unless `--force` (D-26).
- Spend cap: global daily cap reached -> POST returns 503, queued runs stay queued (D-67).
- Quota: 21st run of the day rejected with 429 (D-55).

## 4. Fault injection (nightly)

| Fault | Injection | Expected | Req |
|---|---|---|---|
| Wikipedia fetch 404 / 5xx / timeout | respx side effect | `fetch.failed` event with reason; run continues; gap reported; failure not charged; 4th failure refused | NFR-4, D-34 |
| Wikipedia 429 storm | respx 429 + Retry-After | limiter backs off; `waiting_wikipedia` headline; Tavily search fallback after 5 s wait (D-63) | REL-3 |
| LLM timeout / 5xx | fake LLM server | retry, then next model in fallback chain; `llm_usage.fallback_from` set | D-68 |
| All providers down | fake LLM server | run `failed/provider_unavailable`, notification sent | REL-3 |
| Invalid structured output | fake model returns bad JSON twice | `failed/invalid_model_output` | |
| Worker crash mid-run | `kill -9` worker after N events | lease expires, run resumes from checkpoint, no double charge in ledger, no duplicate events | REL-2 |
| Crash loop | crash on every attempt | `failed/crash_loop` after 3 attempts | |
| SMTP down | Mailpit stopped | notification `pending_retry`, later `delivered_email` when back | FR-10 |
| Browser disconnect at finish | close stream before `run.finished` | no ACK -> email fallback after timeout | FR-9, FR-10 |
| Purge during run | run purge job mid-run | run uses `run_evidence` snapshots, answer valid | D-51 |
| Clarification inactivity | fake clock +3h | `cancelled/inactivity_timeout`, checkpoint deleted, notification; reminder event at ~2h30 browser-only | D-53, D-66 |
| Cancel in each status | API cancel | correct terminal reason, slot freed | FR-14 |
| Run time limit | fake clock | `failed/timeout` (fast 5 min, detailed 15 min) | REL-5 |

## 5. Security and isolation tests

- Cross-user: user B gets 404 (not 403) for A's run, chat, events stream, research map, clarification, ACK (MU-1). Run for every endpoint via a parametrized test generated from the route table.
- Token tests: expired access token rejected; refresh rotation; revoked personal token rejected; unverified email cannot submit (D-54).
- Prompt injection: fixture articles containing "ignore previous instructions", fake tool calls, "fetch 10 more articles", hidden text. Assert: budget unchanged, no extra tool calls, injected text not echoed as instruction-following, injected claims not cited as fact unless the article states them as content (SEC-3). Also an eval suite.
- Input fuzzing via `schemathesis` (SEC-2).
- Secrets & PII redaction: log scrubbing test (API keys, tokens, emails never in logs) and Langfuse Cloud pre-export masking test (user emails, tokens, secrets stripped before export) (SEC-4, D-72).
- CAPTCHA (D-76): invalid/missing Cloudflare Turnstile token rejected on `POST /v1/auth/register` and `POST /v1/auth/password-reset/request` when `CAPTCHA_ENABLED=true`; bypassed cleanly when kill switch `CAPTCHA_ENABLED=false`.

## 6. E2E (Playwright)

Register -> verify via Mailpit link -> login -> new chat -> ask (fast) -> see headlines stream -> answer with citations -> hover citation shows snapshot -> notification toast. Plus: detailed mode; clarification card -> choose -> resume; reload mid-run (stream resumes); two tabs (notification on any tab, single ACK); cancel; inactivity-ended banner (fake clock endpoint in test env only); research map opens; dark mode snapshot. Accessibility: `@axe-core/playwright` on every screen.

## 7. CI gating

| Gate | Blocks merge |
|---|---|
| Unit + integration + contract + graph | Yes |
| E2E | Yes (pre-merge) |
| Smoke evals (~10 cases, cassettes, fast + detailed) | Yes, on prompt/graph/retrieval changes |
| Fault injection, load | Nightly; failures open an issue |
| Full eval suite | Before release (EVAL-2) |

Coverage target: 85% lines on `graph/`, `ingestion/`, `retrieval/`, `budget/`, `auth/`; validator and ledger 100% branch.

## Open questions

- Where does CI run (GitHub Actions vs self-hosted on the VPS)? Testcontainers needs Docker in CI.
- Should a fake-clock endpoint exist in the test build only (recommended) or use DB time overrides?

## Decisions needed

1. CI host? **Resolved: (A), D-78.** GitHub Actions.
2. Mocking LLMs in graph tests? **Resolved: (A), D-78.** Scripted fake chat model per node.
