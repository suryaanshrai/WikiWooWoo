# Architecture overview

Status: draft v0.1 (2026-12-21). Owner: wave 2, architecture and reliability.

Inputs: `../../problem_statement.md`, `../00-frd/FRD.md`, `../00-frd/decisions-log.md` (D-01 to D-70; checkpoint 2 decisions D-61 to D-70 applied), `../00-frd/proposed-design.md`, `../04-design-review/`, `../08-langgraph/`, `../09-sources/`.

Companion docs in this folder:

| Doc | Covers |
|---|---|
| `overview.md` (this) | Context, containers, components, process model, key sequences |
| `state-machine.md` | Run, clarification, notification, ingestion and chat state machines; stage headlines (FR-19) |
| `persistence-and-recovery.md` | Postgres schema, migrations, idempotency, crash recovery, retention and the 7-day purge (D-51), reset, backups |
| `concurrency-and-budgets.md` | Slot scheduler, queue positions, ingestion dedupe, purge races, budget ledger, cost caps, Wikipedia limiter, timeouts |
| `multi-user-and-security.md` | Registration and tokens (D-54), SSE auth, isolation, rate limits and quotas (D-55), prompt injection, threat model |
| `adr/` | One short ADR per key choice |

Decisions D-01 to D-70 are treated as fixed. Notably: users choose only the answer mode; the operator sets provider and model per stage per mode through presets (D-61, overrides D-47); one embedding model for the collection (D-62); Tavily discovery fallback under Wikipedia load (D-63); cross-provider fallback chains per stage (D-68). Where a real conflict or risk was found, it is listed under "Decisions needed" with a proposal.

## 1. Summary

WikiWooWoo is a FastAPI service with two process types, **api** and **worker**, sharing one Postgres database that holds every piece of durable state: users and tokens, runs, events, the budget ledger, LangGraph checkpoints, the shared article collection with pgvector embeddings, notifications, outbound email and research history (D-04, ADR-002).

- **api** handles registration and sign-in (D-54), accepts questions (FR-1), serves chats and history (FR-11, FR-17), streams run events over SSE (FR-5), takes clarification replies (FR-7), cancels (FR-14) and ACKs notifications (FR-9). It never runs the agent.
- **worker** claims queued runs from a Postgres queue under a serialized admission rule (per-user 2, global cap, global daily spend cap: D-07, D-40, D-55), runs the open-source LangGraph graph for the run's mode (fast or detailed, D-27) with the operator's model preset for that mode (D-61), calls Wikipedia through a shared Postgres-backed limiter (D-40) with Tavily as a search-only fallback when the limiter is saturated (D-63), ingests each article once (NFR-2), and finalizes runs with an outbox row (REL-4). One worker is elected **maintenance leader** and runs the lease sweeper, REL-5 timeouts, clarification inactivity expiry (D-53), the 7-day index purge (D-51), checkpoint pruning (D-49) and the email dispatcher.
- Live progress is written once to `run_events` and fanned out by each api process through one `LISTEN` connection (ADR-006).
- Tracing goes to **Langfuse Cloud (free tier)** (D-72, overriding D-37 self-hosting; ADR-008), with user emails and tokens redacted before export (SEC-4). Email (verification, password reset, run fallback) goes out over SMTP from one outbox (D-12, D-54).
- Everything runs in Docker Compose on a Linux VPS, on a subdomain behind the user's existing reverse proxy (D-56).

## 2. System context

```mermaid
flowchart LR
  U["Browser user<br/>(React SPA)"]
  S["External sender<br/>(personal API token)"]
  O["Operator<br/>(CLI over SSH)"]
  WWW["WikiWooWoo<br/>live research service"]
  WP["Wikipedia<br/>en.wikipedia.org<br/>Action API + REST"]
  LLM["LLM providers<br/>Anthropic, Google, OpenAI<br/>(operator presets, D-61)"]
  EMB["Embedding provider<br/>(one model, D-62)"]
  TAV["Tavily search API<br/>(fallback, en.wikipedia.org only, D-63)"]
  SMTP["SMTP relay"]
  MAIL["User mailbox"]
  LF["Langfuse Cloud<br/>(free tier, D-72; PII/tokens redacted)"]

  U -- "HTTPS: sign up, sign in, submit, watch (SSE), clarify, cancel, ACK" --> WWW
  S -- "HTTPS: POST /v1/runs, poll, SSE" --> WWW
  O -- "migrate, reset, purge, users" --> WWW
  WWW -- "search, lookup, fetch (3 concurrent, ~150/min)" --> WP
  WWW -- "search only, when Wikipedia limiter is saturated" --> TAV
  WWW -- "chat completions, structured output" --> LLM
  WWW -- "embed chunks and queries" --> EMB
  WWW -- "verification, reset, fallback notifications" --> SMTP --> MAIL
  WWW -- "traces (OBS-3)" --> LF
  O -- "reads traces" --> LF
```

Trust boundaries: everything entering from users, senders, Wikipedia and LLM outputs is untrusted (SEC-2, SEC-3). Threat model: `multi-user-and-security.md` section 9.

## 3. Containers

```mermaid
flowchart TB
  subgraph Host["Linux VPS (2 vCPU / 8 GB RAM, D-56, D-71)"]
    RP["existing reverse proxy<br/>(user's, TLS, subdomain)<br/>must not buffer SSE"]
    subgraph Compose["Docker Compose project"]
      API1["api (uvicorn, FastAPI)<br/>REST + SSE + event hub<br/>serves SPA static files<br/>1 at launch, 2 at target"]
      WK1["worker (asyncio)<br/>run executor, ingestion,<br/>Wikipedia client, notifier,<br/>maintenance leader (one of N)<br/>1 at launch, 2-3 at target"]
      MIG["migrate (one-shot)<br/>Alembic + checkpointer setup()"]
      CLI["cli (one-shot)<br/>reset, purge, drain, users"]
    end
    PG[("Postgres 16+ (existing)<br/>pgvector, citext<br/>app schema + checkpoints")]
  end
  LF["Langfuse Cloud<br/>(free tier, D-72)"]
  RP --> API1
  API1 <--> PG
  WK1 <--> PG
  MIG --> PG
  CLI --> PG
  WK1 -- "SDK batches (redacted, SEC-4)" --> LF
```

Notes:

- The reverse proxy belongs to the user's existing site (D-56). Its SSE settings (section 7.5) and HTTP/2 must be checked on that proxy; we do not control it. Handled by config snippets plus a startup streaming self-test (D-64).
- The SPA is served by the api container from the same origin as the API. Same origin keeps the refresh cookie first-party and avoids CORS (`multi-user-and-security.md` 3).
- No Redis, ClickHouse, MinIO, or broker runs on the VPS (ADR-002, ADR-004, D-72).
- Tracing goes to Langfuse Cloud (free tier, D-72), so Langfuse uses zero Postgres connections and zero RAM on the VPS (`concurrency-and-budgets.md` 9).

## 4. Components

```mermaid
flowchart TB
  subgraph API["api process"]
    AUTHN["auth service<br/>register, verify, sign in,<br/>refresh, reset, personal tokens"]
    AUTHZ["token check<br/>access JWT or personal token"]
    RL["rate limits + quotas<br/>(SEC-5, MU-2, D-55)"]
    RUNS["runs + chats endpoints<br/>(FR-1, FR-11, FR-14, FR-17)"]
    CLAR["clarification endpoint<br/>(FR-7)"]
    ACK["notification ACK<br/>(FR-9)"]
    HUB["event hub<br/>1 LISTEN conn, in-memory fan-out"]
    SSE["SSE endpoints<br/>run stream (replay), user stream (signals)"]
  end
  subgraph WORKER["worker process"]
    ADM["admission loop<br/>(slot scheduler)"]
    RUNNER["LangGraph runner<br/>astream v2, durability sync,<br/>lease heartbeat, cancel watch"]
    GRAPH["graphs: fast, detailed<br/>(ADR-001)"]
    TOOLS["tools: search, lookup, fetch,<br/>retrieve (budget-checked)"]
    WIKI["Wikipedia client<br/>httpx + shared limiter"]
    IDX["indexer<br/>extract, chunk, embed, write"]
    RET["retriever<br/>pgvector + FTS + RRF,<br/>expiry filter, evidence snapshot"]
    LEDGER["budget + cost ledger"]
    EVW["event writer<br/>(idempotent, NOTIFY)"]
    MAINT["maintenance leader<br/>sweeper, expiry, purge, prune"]
    NOTIF["notifier + mailer<br/>outbox dispatcher, SMTP"]
  end
  PG[("Postgres")]
  AUTHN --> PG
  RUNS --> PG
  CLAR --> PG
  ACK --> PG
  HUB -- LISTEN --> PG
  SSE --> HUB
  ADM --> PG
  ADM --> RUNNER --> GRAPH --> TOOLS
  TOOLS --> LEDGER --> PG
  TOOLS --> WIKI
  TOOLS --> IDX --> PG
  TOOLS --> RET --> PG
  GRAPH --> EVW --> PG
  RUNNER -- "checkpoints" --> PG
  MAINT --> PG
  NOTIF --> PG
```

| Component | Responsibility | Requirements | Detail doc |
|---|---|---|---|
| auth service | Register (argon2id), email verification, sign in, refresh rotation, password reset, personal API tokens | SEC-1, D-54 | `multi-user-and-security.md` 2-3 |
| token check | Validates access JWT or personal token, loads user, enforces `email_verified` for run endpoints | SEC-1, MU-1 | same |
| rate limits + quotas | Per-user and per-IP request rates; daily run quota; global daily spend cap | SEC-5, MU-2, D-55 | `multi-user-and-security.md` 6 |
| runs + chats endpoints | Idempotent create, list, detail, cancel; chats list, rename, archive | FR-1, FR-11, FR-14, FR-17, NFR-2 | `persistence-and-recovery.md` 4 |
| clarification endpoint | Validates reply against offered options, re-queues run | FR-7, SEC-2, D-53 | `state-machine.md` 4 |
| event hub + SSE | One `LISTEN` connection per api process; run stream with replay; user signal stream | FR-5, FR-9 | section 7, ADR-006 |
| admission loop | Serialized admission: oldest eligible queued run, per-user 2, global cap, spend cap open | NFR-1, D-07, D-40, D-55 | `concurrency-and-budgets.md` 2 |
| LangGraph runner | Runs or resumes the graph, holds the lease, detects interrupts, handles cancel and drain | REL-1, REL-2, REL-5, FR-7, FR-14 | section 8 |
| graphs | `fast` and `detailed` `StateGraph`s, `thread_id = run_id` | FR-2..FR-4, FR-18, D-27, D-35 | ADR-001 |
| tools | The only code that spends budget: search, lookup, fetch; retrieve is free | NFR-3, NFR-4, D-34, D-50 | `concurrency-and-budgets.md` 5 |
| Wikipedia client | httpx, User-Agent, timeouts, retries, shared limiter; Tavily search fallback when limiter wait exceeds a threshold (fetches always Wikimedia) | REL-3, D-40, D-50, D-63 | `concurrency-and-budgets.md` 7 |
| model factory | Resolves the operator preset for the run's mode into per-stage models, with a cross-provider fallback chain per stage | FR-15, D-61, D-68 | `concurrency-and-budgets.md` 8, ADR-015 |
| indexer | Parsoid extraction, chunking (D-32), embedding, claim-then-write ingestion | FR-2, NFR-2, D-43, D-51 | `concurrency-and-budgets.md` 4 |
| retriever | Whole-collection hybrid retrieval (D-33, D-38), excludes expired content (D-51), snapshots evidence per run (D-52) | FR-3, FR-4, FR-20 | `persistence-and-recovery.md` 3.5 |
| budget + cost ledger | Reserve before every search, fetch, lookup and LLM call | NFR-3, D-34, D-41, D-45, D-55 | ADR-005 |
| event writer | Idempotent `run_events` insert with per-run `seq`, `pg_notify` in the same transaction | FR-5, FR-19, REL-2 | ADR-006 |
| maintenance leader | Lease sweeper, REL-5 timeouts, clarification expiry, index purge, checkpoint prune, queue-position signals, spend-cap reset | REL-2, REL-5, FR-20, FR-21 | `persistence-and-recovery.md` 6 |
| notifier + mailer | Run notification outbox (browser ACK window, then email) and all outbound email with retries | FR-6, FR-9, FR-10, REL-4, D-54 | ADR-007 |

## 5. Process model

### 5.1 Recommendation

| Process | Count (launch / target 50) | Runs | Notes |
|---|---|---|---|
| `api` | 1 / 2 | uvicorn, one event loop per process | Stateless; any replica serves any request or stream |
| `worker` | 1 / 2-3 | asyncio; `WORKER_MAX_RUNS` (default 25) concurrent runs; CPU work (HTML parse, chunking, tokenizing) in `asyncio.to_thread` | The global cap lives in Postgres, not in worker count |
| maintenance leader | exactly 1, inside a worker | Session-level `pg_try_advisory_lock(LEADER_LOCK)` on a dedicated connection; connection loss means leadership loss, another worker takes over within one poll | Single writer for jobs that must not overlap (prune, purge: `pitfalls.md` 3.10) |
| `migrate` | one-shot per deploy | Alembic upgrade, then `PostgresSaver.setup()` | Never on worker start (`pitfalls.md` 3.3) |
| `cli` | one-shot | Operator commands (D-26) | Same image |

Why api and worker are separate processes:

1. Parsing a 2.7 MB Parsoid page (`09-sources/extraction.md` section 5) would otherwise stall every SSE stream in that process (`pitfalls.md` 2.3).
2. Deploying the api does not interrupt runs; deploying workers drains runs cleanly (section 8.8).
3. SSE connections scale with viewers; workers scale with active runs.

At launch (global cap about 10, D-40) one worker is enough. At 50 active runs one worker can still hold them (they mostly wait on the Wikipedia limiter and LLMs), but two workers give crash isolation.

### 5.2 How work is dispatched: Postgres queue (recommended)

| Option | Pros | Cons | Verdict |
|---|---|---|---|
| **`runs` table as the queue, serialized admission under an advisory lock, `LISTEN` wake-up + 2 s poll** | No new infra (D-04); admission and status change commit atomically; per-user cap, global cap and spend cap in one SQL transaction; crash recovery is a lease query | Admission is serialized (fine at a few admissions per second) | **Recommended** (ADR-004) |
| Plain `FOR UPDATE SKIP LOCKED` without a mutex | Classic Postgres queue | Cannot enforce a count: two workers can each see one free slot and both admit | Used only for jobs without global constraints (outbox, purge batches) |
| Celery / arq / Dramatiq with Redis | Mature tooling | Second source of truth for run state; caps still need Postgres; one more stateful service | Rejected |
| LangGraph Agent Server queue | Built-in | Enterprise licence for self-host; per-thread, not per-user (D-36) | Rejected |

PostgreSQL's docs describe `SKIP LOCKED` as giving "an inconsistent view of the data", acceptable "to avoid lock contention with multiple consumers accessing a queue-like table" ([SELECT, locking clause](https://www.postgresql.org/docs/current/sql-select.html)). Admission needs a consistent count, so it takes a transaction-level advisory lock first (`concurrency-and-budgets.md` 2).

Wake-ups: the api sends `pg_notify('wk_queue', '')` when it inserts or re-queues a run; workers also poll every 2 s and after every slot release, so a lost notification only costs latency.

## 6. Graph shapes per mode (summary)

Rationale in ADR-001. Both modes share intake, ingestion, retrieval primitives and finalize (D-28). Clarification comes before any search in detailed mode (D-35). In fast mode, both the clarification position and whether the code citation validator runs are decided by evals (D-65); the diagram shows them as eval-gated. Fast mode must prove FR-4 compliance in evals either way.

```mermaid
flowchart LR
  subgraph FAST["fast mode (D-27, D-30)"]
    F0["intake"] --> F1["analyze (small LLM)<br/>ambiguity + first query"]
    F1 -->|"ambiguous, interactive<br/>(position eval-gated, D-65)"| F2[["clarify interrupt"]]
    F1 --> F3
    F2 --> F3["search x1"]
    F3 --> F4["fetch or reuse<br/>(parallel Send, budget)"]
    F4 --> F5["retrieve (hybrid,<br/>whole collection, unexpired)"]
    F5 --> F6["answer (mid LLM)<br/>claims + evidence labels"]
    F6 --> F7["validate citations (code)<br/>eval-gated, D-65"]
    F6 --> F8
    F7 --> F8["finalize"]
  end
  subgraph DET["detailed mode (D-27, D-31, D-35, D-48)"]
    D0["intake"] --> D1["analyze (small LLM)<br/>ambiguity from text,<br/>free title lookups"]
    D1 -->|"ambiguous, interactive"| D2[["clarify interrupt"]]
    D1 --> D3
    D2 --> D3["decompose<br/>max 3 sub-questions"]
    D3 --> D4["research loop<br/>decide, search, fetch, retrieve"]
    D4 --> D5["collect evidence"]
    D5 --> D6["write (mid LLM)"]
    D6 --> D7["validate (code)"]
    D7 --> D8["runtime judge<br/>(model from preset, D-61)"]
    D8 -->|"revise, loop unused,<br/>budget left (D-31)"| D4
    D8 --> D9["finalize"]
  end
```

Non-interactive ambiguity (FR-8): no interrupt; the graph keeps the top two interpretations and answers both briefly, each cited (D-46). The writer also emits a 2-sentence `summary`, up to 5 `topics` and a `key` flag on claims, which feed the research map (D-57) without an extra LLM call.

## 7. Data and event flow

### 7.1 Write paths

| Data | Written by | Transaction rule |
|---|---|---|
| `runs` row | api (create, cancel, reply), worker (admit, phase, finalize), leader (sweep, expire) | Every status change is a conditional `UPDATE ... WHERE status = <expected>`; zero rows updated means another actor won |
| `run_events` | Nodes via event writer; api and leader for their own transitions | Insert with per-run `seq` and `pg_notify` in the same transaction (ADR-006) |
| `budget_ledger`, `llm_usage` | Tools and the model wrapper | Reservation committed before the external call (ADR-005) |
| checkpoints | `AsyncPostgresSaver`, `durability="sync"` | Library-managed (D-45) |
| `articles`, `sections`, `chunks`, `article_sources` | Indexer; purge job | Claim row first; one transaction writes all chunks and flips status to `ready` (`concurrency-and-budgets.md` 4) |
| `run_evidence`, `run_articles` | Retriever, tools | Snapshot of every passage shown to an LLM; survives purge (ADR-011) |
| `answers`, `answer_claims`, `citations`, `run_topics`, `notifications` | `finalize` | One transaction with the terminal status (REL-4, D-52, D-57) |
| `outbound_emails` | auth service, notifier | Outbox row committed before any SMTP attempt |

### 7.2 Read paths

- History and detail (FR-11): REST reads of `runs`, `answers`, `citations`, `run_events`, `notifications`, always filtered by the caller's `user_id` (MU-1).
- Research map (FR-16, D-57): reads `chats`, `runs`, `answer_claims`, `citations`, `run_topics`/`topics`, `answers.summary`. All are snapshots, so the 7-day purge never breaks the map (D-52).

### 7.3 SSE fan-out across processes

Recommendation: **one `LISTEN` connection per api process plus a short poll fallback** (ADR-006).

```mermaid
sequenceDiagram
  autonumber
  participant N as Node (worker)
  participant DB as Postgres
  participant H as Event hub (api, 1 LISTEN conn)
  participant S as SSE handler (per client)
  participant B as Browser (fetch-based SSE)
  B->>S: GET /v1/runs/R/events, Authorization Bearer, Last-Event-ID 41
  S->>DB: SELECT events WHERE run_id=R AND seq > 41 ORDER BY seq
  DB-->>S: rows 42..45
  S-->>B: id 42..45
  S->>H: subscribe(R, last=45)
  N->>DB: BEGIN, insert event seq 46, pg_notify(wk_events, R:46), COMMIT
  DB-->>H: notification R:46 (after commit)
  H-->>S: wake(R)
  S->>DB: SELECT events WHERE run_id=R AND seq > 45
  S-->>B: id 46
  Note over S,B: comment keep-alive every 15 s. Server closes at access-token expiry, client reconnects with a fresh token and Last-Event-ID
```

Rules:

1. The notification payload is only `run_id:seq:user_id` (well under the 8,000-byte limit). Handlers always re-read the table, so a dropped or folded notification loses nothing. Postgres delivers notifications only on commit and folds identical payloads in one transaction ([NOTIFY](https://www.postgresql.org/docs/current/sql-notify.html)).
2. No SSE connection holds a database connection while idle. Reads are short queries from the api pool.
3. If the `LISTEN` connection drops, the hub reconnects and wakes every subscriber once. Each subscriber also polls every 5 s as a safety net.
4. `seq` is allocated per run under the run row lock, so it is gap-free and commit-ordered per run. A global `bigserial` is not commit-ordered: a transaction holding id 10 can commit after one holding id 11, and a reader at "after 11" would skip 10 forever. This is why the user-level stream does not replay (section 7.4).
5. Known Postgres cost: a transaction that issued `NOTIFY` takes a cluster-wide lock at commit, which serializes notifying commits ([Recall.ai](https://recall.ai/blog/postgres-listen-notify-does-not-scale), [DBOS](https://dbos.dev/blog/postgres-listen-notify-scalability)). At 50 runs x about 1 event/s this is negligible. If it shows up, batch events per node step or switch the hub to 250 ms polling of `max(seq)` per subscribed run.

Rejected alternatives: Redis pub/sub (new infra), polling only (0.5 to 2 s extra latency and constant queries per viewer), sticky routing to the worker that runs the run (breaks on crash and on reconnect to another api replica).

### 7.4 Two streams per browser tab

| Stream | Path | Content | Replay | Why |
|---|---|---|---|---|
| Run stream | `GET /v1/runs/{run_id}/events` | Every event of one run (headlines, details, answer, notification id) | Yes, `Last-Event-ID` = per-run `seq` (D-45) | FR-5, FR-11 |
| User stream | `GET /v1/stream` | Signals: `run.status_changed`, `queue.position`, `notification.due`, `chat.updated`, `service.paused` | No; on (re)connect the server sends `hello` with pending notifications and active runs, and the client refetches lists over REST | FR-9 when the user is in the app but not on that run's page |

The browser reads both with a fetch-based SSE client because native `EventSource` cannot send an `Authorization` header ([MDN EventSource constructor](https://developer.mozilla.org/en-US/docs/Web/API/EventSource/EventSource)); see `multi-user-and-security.md` 4. Over HTTP/1.1 browsers allow only 6 concurrent SSE connections per browser and domain across all tabs ([MDN EventSource](https://developer.mozilla.org/en-US/docs/Web/API/EventSource)), so the proxy should speak HTTP/2 to browsers, and the SPA opens at most 2 streams per tab.

The user stream widens D-12 ("a browser tab holding the run's SSE stream") to "any tab of that user holding a WikiWooWoo stream" (resolved, D-70). The user stream also carries the browser-only clarification reminder before expiry (D-66).

### 7.5 Reverse proxy requirements for SSE (user's existing proxy, D-56)

| Setting | Value | Source |
|---|---|---|
| Approach (D-64) | `07-deployment/` ships snippets for nginx, Caddy and Traefik; the api self-tests streaming through the public URL at startup and logs a warning if events arrive buffered | |
| Response headers from FastAPI | `Content-Type: text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no` | nginx honours `X-Accel-Buffering: no` per response ([nginx proxy module](https://nginx.org/en/docs/http/ngx_http_proxy_module.html)) |
| nginx | `proxy_buffering off` (or rely on the header), `proxy_read_timeout` above 15 s (default 60 s between reads), `proxy_http_version 1.1` upstream | same |
| Caddy | Nothing to change: it flushes immediately for `text/event-stream` ([Caddy reverse_proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)) | |
| Traefik / others | Check that response buffering is off and idle timeouts exceed 15 s | `07-deployment/` |
| Keep-alive | Comment line every 15 s | WHATWG suggests one "every 15 seconds or so" ([HTML SSE](https://html.spec.whatwg.org/multipage/server-sent-events.html)) |
| Reconnect hint | `retry: 3000` | same |
| Browser side | HTTP/2 enabled on the proxy | MDN connection limit above |

## 8. Key sequences

### 8.1 Submit, including the duplicate `request_id` race (FR-1, NFR-2)

```mermaid
sequenceDiagram
  autonumber
  participant C1 as Client attempt 1
  participant C2 as Client retry (same request_id)
  participant A as api
  participant DB as Postgres
  participant W as worker
  par two requests in flight
    C1->>A: POST /v1/runs {request_id q-17, question, mode, chat_id?}
  and
    C2->>A: POST /v1/runs {request_id q-17, same body}
  end
  A->>A: token check, email verified, validate (SEC-2), rate limit (SEC-5), daily quota (D-55)
  A->>DB: BEGIN, insert chat if none, INSERT run ON CONFLICT (user_id, request_id) DO NOTHING RETURNING id
  DB-->>A: attempt 1 gets id R
  A->>DB: insert event run.queued, pg_notify(wk_queue), COMMIT
  A-->>C1: 201 {run_id R, status queued, position 3}
  A->>DB: attempt 2 INSERT waits on the unique index until attempt 1 commits, then returns no row
  A->>DB: ROLLBACK (drops its speculative chat row), SELECT run by (user_id, q-17)
  alt fingerprint equal
    A-->>C2: 200 {run_id R, status queued}
  else different question, mode or chat
    A-->>C2: 409 request_id_conflict
  end
  DB-->>W: notification wk_queue
  W->>DB: admission transaction (concurrency-and-budgets.md 2)
```

The unique index makes the second insert wait for the first transaction and then skip, so exactly one run exists under any race. The fingerprint is `sha256` of the normalized question, mode, interactive flag and chat id (users do not pick a provider, D-61). The operator preset for the mode is resolved and frozen on the run at submit (FR-15). Quota is counted only for newly created runs, so retries do not burn quota.

### 8.2 Fast-mode run

```mermaid
sequenceDiagram
  autonumber
  participant W as worker runner
  participant G as fast graph
  participant L as ledger
  participant WK as Wikipedia (via limiter)
  participant DB as Postgres
  participant LLM as LLM (fast preset, D-61)
  W->>DB: admitted: status running, lease, event "Getting started"
  W->>G: astream(input, thread_id=R, durability=sync)
  G->>L: reserve llm analyze (cost caps)
  G->>LLM: analyze: ambiguous? first query
  G->>DB: event "Understanding your question"
  G->>L: reserve search unit
  alt limiter wait under threshold
    G->>WK: generator=search (intros, disambiguation, rev ids)
  else limiter saturated (D-63)
    G->>G: Tavily search, include_domains en.wikipedia.org (same search unit)
  end
  G->>DB: event "Searching Wikipedia for X" + candidates (detail)
  par up to 3 articles (Send)
    G->>DB: ready and not expired? (D-51)
    alt reusable
      G->>DB: link run_articles reused, event "Using saved article Y"
    else needs download
      G->>DB: claim ingestion (page_id), reserve fetch unit
      G->>WK: GET revision html
      G->>DB: one tx: sections, chunks+embeddings, status ready, expires_at, event "Read Y"
    end
  end
  G->>DB: retrieve over unexpired collection, snapshot run_evidence, event "Looking through saved passages"
  G->>L: reserve llm answer
  G->>LLM: answer with evidence labels E1..En
  opt validator enabled for fast mode (eval-gated, D-65)
    G->>G: validate citations (code)
  end
  G->>DB: finalize tx: answer, claims, citation snapshots, topics, status, notification row, event run.finished
  W->>DB: clear lease
```

### 8.3 Detailed-mode run

```mermaid
sequenceDiagram
  autonumber
  participant G as detailed graph
  participant WK as Wikipedia
  participant DB as Postgres
  participant LLM as LLM (detailed preset per stage, D-61)
  G->>LLM: analyze (small): ambiguous? interpretations
  opt grounding choices (D-35, D-50)
    G->>WK: title lookup (free, max 3 per run)
  end
  alt ambiguous and interactive
    G->>DB: interrupt, see 8.4
  else ambiguous and non-interactive
    G->>G: keep top 2 meanings (D-46)
  end
  G->>LLM: decompose (max 3 sub-questions, D-48)
  loop research loop (step cap, budget enforced in tools)
    G->>LLM: decide next action given remaining budget
    G->>WK: search or fetch (ledger-reserved)
    G->>DB: retrieve, snapshot evidence, events
  end
  G->>LLM: write claims with evidence labels, gaps, summary, topics
  G->>G: validate citations (code), retry writer once if more than 30 percent invalid
  G->>LLM: runtime judge (judge model from preset, D-61)
  alt revise and loop unused and budget left (D-31)
    G->>G: back to research loop with missing aspects
    G->>LLM: write again
    G->>G: validate
    G->>LLM: judge, annotate only
  end
  G->>DB: finalize (completed or completed_with_gaps)
```

### 8.4 Clarification pause, resume after hours, and inactivity expiry (FR-7, FR-21, D-53)

```mermaid
sequenceDiagram
  autonumber
  participant G as graph (worker)
  participant W as runner
  participant DB as Postgres
  participant U as Browser user
  participant A as api
  participant M as maintenance leader
  G->>G: clarify node calls interrupt(options) as its first statement
  G-->>W: values part with interrupts
  W->>DB: tx: status awaiting_clarification, clarifications row (options, expires_at now+3h), lease cleared, event "Need your input"
  W->>W: drop in-memory state for R (checkpoint only)
  Note over W,DB: slot released, R no longer counts as running
  opt about 30 min before expiry (D-66)
    M->>DB: signal clarification.reminder on user stream (browser notification only, never email)
  end
  alt user replies within CLARIFICATION_TTL
    U->>A: POST /v1/runs/R/clarification {option_id o2}
    A->>DB: tx: lock run, check awaiting_clarification and option valid, store answer, status queued (resume_clarification), event, notify wk_queue
    A-->>U: 202
    W->>DB: admission picks R (original queue_ts)
    W->>G: astream(Command(resume={option_id o2}), thread_id=R)
    G->>G: clarify node re-runs from top, interrupt returns the answer, run continues
  else no reply for 3h
    M->>DB: tx: status cancelled, end_reason inactivity_timeout, clarification expired, notification row, event "Ended due to inactivity"
    M->>DB: delete checkpoint thread R (D-53)
    U->>A: late reply
    A-->>U: 409 run_expired (UI offers Ask again)
  end
```

If a deploy changed the graph while R was paused and the checkpoint cannot resume (`pitfalls.md` 6.1), the runner restarts R from its stored input with the clarification answer injected. In detailed mode this loses nothing billable because clarification precedes any search or fetch (D-35). If evals place fast-mode clarification after the first search (D-65), the spent search stays counted in the ledger and the restarted run simply has one fewer search (`persistence-and-recovery.md` 5.3).

### 8.5 Notification: browser ACK vs email fallback (FR-6, FR-9, FR-10, REL-4)

```mermaid
sequenceDiagram
  autonumber
  participant F as finalize (worker)
  participant DB as Postgres
  participant H as api hub + SSE
  participant B as Browser tab
  participant N as notifier (worker)
  participant SM as SMTP
  F->>DB: tx: terminal status + answer + notifications row (pending_browser, deadline now+30s) + event run.finished {notification_id}
  DB-->>H: notify
  H-->>B: run.finished on run stream and notification.due on user stream
  alt a tab is open
    B->>B: toast + OS Notification (if permitted), dedupe by notification_id
    B->>H: POST /v1/notifications/{id}/ack
    H->>DB: UPDATE delivered_browser WHERE status pending_browser
  else no ACK by deadline
    N->>DB: claim due rows FOR UPDATE SKIP LOCKED, create outbound_emails row to verified email, status pending_email
    N->>DB: claim email row, status sending, lease
    N->>SM: send (Message-ID from notification id)
    alt accepted
      N->>DB: email sent, notification delivered_email
    else error
      N->>DB: pending_retry, attempts+1, next_attempt_at 1m, 5m, 30m, 2h, 6h
      Note over N,DB: after 5 failed attempts the notification is failed, the result stays available
    end
  end
```

A late browser ACK after email was sent sets `acked_at` but keeps `delivered_email`. Delivery is at-least-once; the browser deduplicates by `notification_id` (REL-4).

### 8.6 Crash and resume (REL-2)

```mermaid
sequenceDiagram
  autonumber
  participant W1 as worker 1 (dies)
  participant DB as Postgres
  participant M as maintenance leader (worker 2)
  participant W2 as worker 2 runner
  participant WK as Wikipedia
  W1->>DB: ledger: fetch unit page 856 reserved (committed)
  W1->>WK: GET revision html
  Note over W1: process killed
  M->>DB: every 10 s: running runs with lease_expires_at before now
  M->>DB: tx: status queued, queued_reason resume_crash, keep queue_ts, event "Resuming after an interruption"
  W2->>DB: admission picks R first (oldest queue_ts)
  W2->>W2: astream(None, thread_id=R) resumes from last checkpoint
  W2->>DB: fetch node re-runs, reserve returns the existing unit (reserved, no result)
  W2->>DB: ingestion claim lease expired, re-claim
  W2->>WK: GET revision html (same unit, no new budget)
  W2->>DB: events re-written with same event_key, ON CONFLICT DO NOTHING
```

If no checkpoint exists yet (crash before the first super-step, `pitfalls.md` 6.9), the runner starts from the stored input in `runs`; the ledger keeps budget exact.

### 8.7 Cancel (FR-14)

```mermaid
sequenceDiagram
  autonumber
  participant U as User
  participant A as api
  participant DB as Postgres
  participant W as runner holding R
  U->>A: POST /v1/runs/R/cancel
  A->>DB: tx: SELECT run FOR UPDATE
  alt queued or awaiting_clarification
    A->>DB: status cancelled, end_reason user_cancelled, event, notification skipped
    A-->>U: 200 cancelled
  else running
    A->>DB: cancel_requested_at now, pg_notify(wk_cancel, R)
    A-->>U: 202 cancelling
    DB-->>W: wk_cancel R (also seen on next heartbeat)
    W->>W: cancel asyncio task, graph stops at an await point
    W->>DB: tx: status cancelled WHERE status running, clear lease, event
  else terminal
    A-->>U: 409 already_finished
  end
```

Cancel and completion race on the same conditional `UPDATE ... WHERE status = 'running'`; whichever commits first wins. The heartbeat (every 15 s) also reads `cancel_requested_at`, so a lost notification delays cancel by at most one heartbeat.

### 8.8 Deploy drain (REL-2, OPS-1)

On SIGTERM a worker stops admitting, calls `RunControl.request_drain()` on each active run, waits up to 30 s, then hard-cancels the rest. Those runs are re-queued with `queued_reason = resume_drain` and their original `queue_ts`, so they are first in line. Their in-flight node re-runs on resume; the ledger prevents double spend. Docker Compose `stop_grace_period` must be at least 45 s (`07-deployment/`).

## 9. Configuration (architecture-level)

| Key | Default | Purpose |
|---|---|---|
| `GLOBAL_MAX_ACTIVE_RUNS` | 10 at launch (target 50 after M6 load test) | Global cap (D-40, D-74) |
| `PER_USER_MAX_ACTIVE_RUNS` | 2 | NFR-1, D-07 |
| `WORKER_MAX_RUNS` | 25 | Per-process capacity |
| `RUN_LEASE_SECONDS` / heartbeat | 60 / 15 | Crash detection |
| `RUN_MAX_ACTIVE_SECONDS_FAST` / `_DETAILED` | 300 / 900 | REL-5 (proposal) |
| `CLARIFICATION_TTL` | 3h | D-53 |
| `INDEX_TTL` | 7d | D-51 |
| `CHECKPOINT_RETENTION_DAYS` | 30 | D-49 |
| `BROWSER_ACK_SECONDS` | 30 | FR-9 window before email |
| `RUN_COST_CAP_USD` | 0.50 | D-41 |
| `USER_DAILY_RUN_QUOTA` | 20 | D-55 |
| `GLOBAL_DAILY_SPEND_CAP_USD` | operator-set (no default; startup refuses without it) | D-55 |
| `WIKIMEDIA_MAX_CONCURRENCY` / `WIKIMEDIA_RATE_PER_MIN` | 3 / 150 | D-40 |
| `TAVILY_FALLBACK_WAIT_SECONDS` | 5 | Limiter wait after which a search goes to Tavily (D-63) |
| `MODEL_PRESETS` | operator file, one preset per mode | Provider + model per stage, with fallback chain per stage (D-61, D-68) |
| `EMBEDDING_MODEL` | one model for the collection | D-62 |
| `CLARIFICATION_REMINDER_BEFORE` | 30 min | Browser-only reminder (D-66) |

## Open questions

1. How many api replicas will run at launch? One handles hundreds of SSE viewers; two give zero-downtime api deploys.
2. Which reverse proxy does the existing site use (nginx, Caddy, Traefik, Apache)? SSE buffering and HTTP/2 settings differ (section 7.5).
3. Should the UI show which provider and model answered each stage (from the frozen preset, D-61), or hide it from users? Useful for trust and support, but users no longer choose providers.
4. Should agent "internal thoughts" stream token by token inside the collapsible drop-downs, or step by step? This design persists step-level events (replayable). Token-level reasoning would need an extra ephemeral channel, not replayable, and providers expose reasoning text differently (D-39).
5. ~~Does Langfuse share the app's Postgres server or get its own Postgres container?~~ Void under D-72 (Langfuse Cloud free tier; no local Langfuse database).

## Decisions needed

No open decisions in this doc. Remaining open architecture decision: `concurrency-and-budgets.md` Decisions needed 1 (Tavily candidate resolution; fallback-chain duration was resolved by D-78).

### Resolved at checkpoint 2

| # | Question | Resolution |
|---|---|---|
| 1 | Where does clarification sit in fast mode? | Decided by evals (D-65). Detailed mode stays before any search (D-35). |
| 2 | Which browser tabs count for browser delivery? | Any tab of the same user holding the user stream or the run's stream (D-70). |
| 3 | Is the code citation validator mandatory in fast mode? | Decided by evals (D-65); fast mode must prove FR-4 in evals. Design note: even with the validator off, `finalize` still resolves evidence labels to `citations` snapshots (D-52); only the rejection rules are eval-gated. |
| 4 | Notify on user-initiated cancel? | No; notification `skipped` (D-70). |
| 5 | SSE through the user's existing reverse proxy | Config snippets for nginx, Caddy, Traefik plus a startup self-test that warns (D-64). |
