# Concurrency and budgets

Status: draft v0.1 (2026-12-21).

Requirements: NFR-1, NFR-2, NFR-3, NFR-4, FR-12, FR-20, REL-2, REL-3, REL-5, MU-2, SEC-5. Decisions: D-07, D-22, D-34, D-40, D-41, D-45, D-50, D-51, D-53, D-55.

## 1. Contended resources

| Resource | Limit | Shared by | Mechanism | Section |
|---|---|---|---|---|
| Run slots | 2 per user, `GLOBAL_MAX_ACTIVE_RUNS` (10 at launch, target 50 after M6 load test, D-74) | All users | Serialized admission in Postgres | 2 |
| Article ingestion | Once per `page_id` | All runs | Claim row with lease | 4 |
| Search / fetch / lookup budget | 3 / 3 (+3 failed fetches) / 3 per run | Nodes of one run, parallel branches, resumes | Budget ledger | 5 |
| LLM spend | USD 0.50 per run; global daily cap | Nodes of one run; all runs | `llm_usage` reservations, `daily_spend` | 6 |
| Daily runs | `USER_DAILY_RUN_QUOTA` (20) per user | One user's submissions | Count under user row lock | 6.3 |
| Wikipedia | 3 concurrent, about 150/min service-wide | All runs, all workers | Postgres permits + token bucket | 7 |
| LLM provider limits | Provider tier RPM/TPM | All runs on that provider | Per-process semaphores + 429 handling | 8 |
| Postgres connections | `max_connections` | All app processes (no local Langfuse DB, D-72) | Fixed pools, no PgBouncer (D-44) | 9 |

## 2. Slot scheduler (NFR-1, D-07, D-40)

### 2.1 Rule

A run holds a slot exactly while `status = 'running'`. Admission picks **the oldest eligible queued run**: ordered by `queue_ts`, skipping runs whose user already has 2 running runs. This is "next eligible FIFO": a user with many queued runs cannot block other users, and among eligible runs the order is strict FIFO.

### 2.2 Admission transaction

Each worker runs an admission loop. It wakes on `wk_queue` notifications, after any local slot release, and every 2 s. It admits while it has local capacity (`WORKER_MAX_RUNS`).

```sql
BEGIN;
SELECT pg_advisory_xact_lock(7001);              -- admission mutex, released at COMMIT
-- gates
SELECT value FROM service_flags WHERE key IN ('admission_paused','spend_capped');   -- abort if set
SELECT count(*) AS active FROM runs WHERE status = 'running';                          -- < GLOBAL cap?
-- pick
SELECT r.id
FROM runs r
WHERE r.status = 'queued'
  AND r.cancel_requested_at IS NULL
  AND (SELECT count(*) FROM runs x WHERE x.user_id = r.user_id AND x.status = 'running') < 2
ORDER BY r.queue_ts, r.id
LIMIT 1
FOR UPDATE OF r SKIP LOCKED;
UPDATE runs SET status = 'running', phase = 'starting', queued_reason = NULL,
       lease_owner = $worker, lease_expires_at = now() + interval '60 seconds',
       segment_started_at = now(), attempts = attempts + 1,
       started_at = coalesce(started_at, now())
WHERE id = $picked AND status = 'queued';
-- event run.started / run.resumed (ADR-006)
COMMIT;
```

Why the advisory mutex: the global and per-user counts must be read and acted on atomically. Without it, two workers can both count 49 running runs and both admit, or both admit a third run for the same user. `SKIP LOCKED` alone does not prevent that ([SELECT locking clause](https://www.postgresql.org/docs/current/sql-select.html)). The mutex is held for a few milliseconds per admission; at most a few admissions per second happen, so contention is negligible. `SKIP LOCKED` is kept so admission never waits on a run row locked by a concurrent cancel or clarification reply.

Correctness depends on every path into `running` going through this transaction (state-machine T2). Paused runs (`awaiting_clarification`) are not `running`, so their slot is free (D-11).

### 2.3 Fairness and starvation

| Case | Behaviour |
|---|---|
| User A submits 10 runs, user B submits 1 | A gets 2 slots; B's run is admitted as soon as any slot frees, ahead of A's third run if B's `queue_ts` is older, otherwise after A's older runs that are eligible. A never takes more than 2. |
| Global cap reached by many users | Strict FIFO among eligible runs. |
| Resumed runs (clarification, crash, drain) | Keep their original `queue_ts`, so they are admitted first (D-66). Each run resumes after clarification at most once; crash resumes are capped at 3. |
| Spend cap tripped (D-55) | Nobody is admitted until the next UTC day or until the operator raises the cap. |

### 2.4 Queue positions

Position is computed on read, never stored:

```sql
SELECT id, user_id, row_number() OVER (ORDER BY queue_ts, id) AS position
FROM runs WHERE status = 'queued';
```

The UI shows one of three texts (FR-19):

| Condition | Shown |
|---|---|
| The run's user has 2 running runs | "Waiting: you already have 2 research runs going" (no number, it would be misleading) |
| `spend_capped` flag set (only runs queued before the cap tripped; new submissions are rejected, D-67) | "Paused: daily service capacity reached, resumes at 00:00 UTC" |
| Otherwise | "Waiting in line (position n)", where n counts queued runs ahead of it whose users are under their cap, plus 1 |

The maintenance leader recomputes positions every 5 s and pushes `queue.position` signals on the user stream for runs whose position changed (non-persisted, `overview.md` 7.4). The run's own event log gets one persisted `run.queued` and one `run.started`.

### 2.5 Slot release paths

| Path | Who releases | When |
|---|---|---|
| Terminal (finalize, failed, cancelled) | Runner | Same transaction as the terminal status |
| Clarification pause | Runner | T3, same transaction as `awaiting_clarification` |
| Crash | Leader | After lease expiry (60 to 70 s) |
| REL-5 timeout | Leader | Marks `failed`, then the owner's cancel follows; slot counted free at commit |
| Drain | Worker | On SIGTERM, re-queued |

After every release the releaser sends `pg_notify('wk_queue')` so another worker can admit immediately.

## 3. Clarification pause and slots (FR-7, D-11, D-53)

| Moment | Slot | Memory | Checkpoint | Budget |
|---|---|---|---|---|
| Interrupt raised | Released in the same transaction | Runner drops everything for the run | Kept (`durability="sync"`) | Untouched |
| Waiting (up to `CLARIFICATION_TTL`, 3 h) | None | None | Kept | Untouched |
| Reply | Run re-queued with original `queue_ts`; waits for a slot like everyone else | | | |
| Resume | Admission takes a slot; graph resumes with `Command(resume=...)` | Rebuilt from checkpoint | | Same ledger; nothing re-spent |
| Expiry (D-53) | None held | None | Deleted | Final |

Because clarification comes before any search or fetch (D-35), a paused run has spent at most free title lookups (D-50).

## 4. Article ingestion: dedupe, waiting, purge races (NFR-2, FR-12, FR-20, D-51)

### 4.1 Claim protocol

Recommended over `pg_advisory_xact_lock(page_id)` (the design review's suggestion) because a transaction-level lock would have to stay open for the whole download, parse and embedding (2 to 10 s), pinning a pooled connection per ingestion and holding a transaction open while 50 runs compete for connections. A claim row with a lease holds nothing open (ADR-010).

```sql
-- 1. reusable now?
SELECT status, expires_at FROM articles WHERE page_id = $p;
--    status = 'ready' AND expires_at > now()  ->  reuse (no budget), go to 4.3

-- 2. try to claim
INSERT INTO articles (page_id, title, canonical_url, status, ingest_owner_run, ingest_lease_expires_at)
VALUES ($p, $title, $url, 'ingesting', $run, now() + interval '120 seconds')
ON CONFLICT (page_id) DO UPDATE
  SET status = 'ingesting', ingest_owner_run = $run,
      ingest_lease_expires_at = now() + interval '120 seconds', last_error = NULL
  WHERE articles.status IN ('failed','purged')
     OR (articles.status = 'ready' AND articles.expires_at <= now())
     OR (articles.status = 'ingesting' AND articles.ingest_lease_expires_at < now())
RETURNING page_id;
--    row returned -> we own ingestion; nothing returned -> someone else is ingesting (4.2)

-- 3. reserve the fetch unit (section 5) only after owning the claim, then download, extract, chunk, embed

-- 4. one write transaction
BEGIN;
SELECT 1 FROM articles WHERE page_id = $p AND ingest_owner_run = $run FOR UPDATE;   -- still ours?
DELETE FROM chunks WHERE page_id = $p; DELETE FROM sections WHERE page_id = $p;     -- replace any expired copy
INSERT INTO sections ...; INSERT INTO chunks ...; INSERT INTO article_sources ... ON CONFLICT (page_id) DO UPDATE ...;
UPDATE articles SET status = 'ready', rev_id = $rev, ingested_at = now(),
       expires_at = now() + $INDEX_TTL, ingest_owner_run = NULL, chunk_count = $n, ...
WHERE page_id = $p;
INSERT INTO run_articles (run_id, page_id, relation, ...) VALUES ($run, $p, 'added', ...);
-- event article.added; pg_notify('wk_article', $p)
COMMIT;
```

The lease (120 s) is refreshed every 30 s by the ingesting task. If the owner crashes, the lease lapses and the next claimant (or the resumed owner) re-claims.

### 4.2 Waiting for another run's ingestion

The second run does not spend budget while waiting (`09-sources/recommendation.md` section 5). It emits a detail event "Another research run is reading this article", then waits on `LISTEN wk_article` with a 2 s poll, up to 60 s:

| Outcome | Action | Budget |
|---|---|---|
| Article becomes `ready` | Link `reused`, continue | None |
| Article becomes `failed` | May claim and fetch with its own budget, unless the failure reason is definitive (404, disambiguation, too large: D-34), in which case it reports the same failure | 1 fetch if it fetches |
| Still `ingesting` after 60 s | Treat as a transient failure for this run (`fetch.failed`, reason `waiting_timeout`) | None (no download attempted) |

### 4.3 Reuse and the 7-day TTL (FR-12, D-51)

- Reusable means `status = 'ready' AND expires_at > now()`. D-51 overrides D-23: after 7 days the article must be fetched again (costs a fetch).
- `expires_at` is fixed at ingestion. Reuse does not extend it (D-70).
- Re-fetching an expired article replaces its chunks atomically in the write transaction above; old chunk ids disappear.

### 4.4 Purge vs in-flight work

The purge (`persistence-and-recovery.md` 6.1) deletes chunks of expired articles nightly. In-flight runs are protected in three layers:

| Race | Protection |
|---|---|
| Purge deletes an article that a running run is about to reuse | Reuse requires `expires_at > now()`; purge requires `expires_at < now()`. They never target the same state. |
| Purge deletes chunks a running run already retrieved | Retrieved passages are copied into `run_evidence` at retrieval time; writer, validator and citations use the snapshot only (ADR-011). Retrieval also inserts `run_articles (relation 'retrieved')`, which blocks the purge for that article until the run ends. |
| Purge runs between "check no links" and "delete" while a run links the article | The purge selects with `FOR UPDATE OF a SKIP LOCKED` and re-checks links in the same statement; linking takes `SELECT ... FROM articles WHERE page_id = $p AND status = 'ready' FOR SHARE` in the same transaction as the `run_articles` insert. Row locks serialize them; whichever commits first wins, and the loser sees the new state. |
| Re-ingestion replaces chunks a running run retrieved | Same as above: the run uses its `run_evidence` snapshot. |
| Purge and ingestion claim the same row | Purge only touches `status = 'ready'`; a claim flips it to `ingesting` under the row lock; `SKIP LOCKED` makes the purge skip rows being claimed. |
| Retrieval returns an expired chunk just before the purge | Allowed only if `expires_at > now()` at query time; an article cannot expire mid-run without the run having linked it first (link blocks purge). |

## 5. Budget ledger (NFR-3, NFR-4, D-34, D-45, ADR-005)

### 5.1 Semantics

Only the search, lookup and fetch tools spend. Prompts may mention remaining budget, but code enforces it.

| Unit | Key | Limit | Counts when | Notes |
|---|---|---|---|---|
| Search | `(run, 'search', unit_id)` where `unit_id` is minted by the deciding node and stored in graph state before the search node runs | 3 per run | Reserved before the HTTP call; failed searches still count (`09-sources` section 4) | Same `unit_id` on resume, so no double spend |
| Fetch | `(run, 'fetch', page_id)` | 3 successful (reserved or succeeded) and 3 failed per run (D-34) | See 5.2 | Reuse and waiting-then-reuse have no ledger row (FR-12) |
| Lookup | `(run, 'lookup', sha256(sorted titles))` | 3 per run, free (D-50) | Reserved before the call | |
| Retrieve | none | Capped at 8 calls per run in code (cost guard) | | Uses no Wikipedia budget |

### 5.2 Fetch reservation with failed-fetch cap (D-22, D-34)

```sql
BEGIN;
SELECT 1 FROM runs WHERE id = $run FOR UPDATE;                 -- serializes this run's reservations
SELECT state, result FROM budget_ledger
 WHERE run_id = $run AND kind = 'fetch' AND unit_key = $page;  -- existing unit? return it (resume, D-34 no retry)
SELECT count(*) FILTER (WHERE state IN ('reserved','succeeded')) AS live,
       count(*) FILTER (WHERE state IN ('reserved','failed'))    AS fail_room
  FROM budget_ledger WHERE run_id = $run AND kind = 'fetch';
-- allowed only if live < 3 AND fail_room < 3
INSERT INTO budget_ledger (run_id, kind, unit_key, state) VALUES ($run, 'fetch', $page, 'reserved');
UPDATE runs SET fetches_used = $live + 1 WHERE id = $run;
COMMIT;
-- after the download:
--   success -> state 'succeeded'
--   failure -> state 'failed', reason; runs.fetches_used -= 1, runs.fetch_failures += 1
```

Why both counts include `reserved`: an in-flight download might succeed (needs a success slot) or fail (needs a failure slot). Counting it against both keeps both caps true under parallel `Send` branches. Bounds: at most 3 successful fetches, at most 3 failed fetches, at most 6 download attempts per run. A definitive failure for a page is never retried in the same run because its unit already exists in state `failed` (D-34). Transient errors are retried inside the unit (REL-3), so they do not create new units.

Pre-download refusals (disambiguation, missing, too large by metadata: `fetch.skipped`) create no unit.

### 5.3 Resume safety

| Crash point | On resume |
|---|---|
| Before reservation committed | No unit; node reserves normally |
| After reservation, before HTTP call | Unit `reserved`, no result: attempt it (same unit) |
| After HTTP call, before settle | Same: the outcome is unknown, so re-attempt within the unit. Wikipedia sees one extra request; budget is unchanged |
| After settle | Cached `result` returned; no HTTP call |

`budget_ledger.result` is cleared by the nightly prune 30 days after the run ends (D-49); it is only needed for resume.

### 5.4 Visibility (NFR-3, FR-5)

Each reservation and settlement writes a detail event (`budget.updated {searches_used, fetches_used, fetch_failures, lookups_used, cost_usd}`). The UI budget chip reads the mirrors on `runs`.

## 6. Cost caps (D-41, D-55, MU-2)

### 6.1 Per-run cap: USD 0.50

Every LLM and embedding call goes through one model wrapper:

1. Estimate the call's maximum cost: `input_tokens_estimate x input_price + max_tokens x output_price` (prices from config per model, `05-performance/`).
2. Reserve: insert `llm_usage (state 'reserved', reserved_usd)` and increment `runs.cost_usd` by the reservation, in one transaction guarded by `cost_usd + reserved <= cost_cap_usd`; also increment `daily_spend.reserved_usd` (6.2).
3. Call the provider.
4. Settle: replace the reservation with actual cost from `usage_metadata`; adjust `runs.cost_usd` and `daily_spend`.

**Answer reserve.** The research and analysis stages may only spend up to `cost_cap_usd - ANSWER_RESERVE_USD` (default USD 0.10, computed from the preset's writer + judge models and their `max_tokens`, using the most expensive model in each fallback chain). When a research-stage reservation would cross that line, the research loop ends with gap reason `cost_cap` and the graph proceeds to writing. This guarantees a cost-capped run still produces an answer from the evidence it has (D-41: "on hit, run finishes with gaps"). If even the writer reservation cannot fit (only possible on a pricing misconfiguration), the run finalizes as `completed_with_gaps / cost_cap` with an evidence list and no prose.

Embedding cost for ingestion is charged to the ingesting run (tiny: about USD 0.001 per article at `text-embedding-3-small` prices, `expected-performance.md` section 3).

### 6.2 Global daily spend cap (D-55)

- `daily_spend(day)` accumulates `spent_usd` and in-flight `reserved_usd` across all runs.
- Admission (2.2) refuses to start runs when `spent_usd + reserved_usd >= GLOBAL_DAILY_SPEND_CAP_USD`. The first time it trips, the leader sets `service_flags.spend_capped`, queues an `operator_alert` email, logs at error level and pushes `service.paused` to user streams.
- Runs already running continue to their per-run cap, so the worst-case overshoot is `active_runs x 0.50` (USD 25 at 50 active runs). Set the cap with that margin in mind.
- At 00:00 UTC the leader opens a new day row, clears the flag and wakes admission. The operator can raise the cap with a CLI command that also clears the flag.
- New submissions while capped are rejected at submit with `503 service_capacity_reached`, message "paused until 00:00 UTC" and `Retry-After` until midnight UTC (D-67). Runs already queued when the cap trips stay queued and start after the reset. Clarification replies are still accepted (the run re-enters the queue and waits).

### 6.3 Per-user daily run quota (D-55, MU-2)

Checked at submit (T1) inside the submit transaction with `SELECT ... FROM users WHERE id = $u FOR UPDATE`, so concurrent submits cannot both pass at 19 of 20. Counted: runs created today (UTC) by the user, whatever their outcome; a duplicate `request_id` returns the existing run and does not count. Error: `429 daily_quota_exceeded` with `Retry-After` until midnight UTC. A per-user daily spend cap is also possible from `llm_usage`; this design does not add one at launch because the per-run cap times the run quota already bounds a user at USD 10 per day (D-70).

## 7. Wikipedia limiter (D-40, D-50, REL-3)

### 7.1 Design

One service-wide limiter shared by all workers, stored in Postgres (D-40):

- **Concurrency**: table `wiki_permits` with 3 rows. A request takes a free row (or one with an expired lease) with `FOR UPDATE SKIP LOCKED`, sets `holder`, `run_id` and a 60 s lease, and clears it after the response. Matches Wikimedia's "limit the number of concurrent requests to 3 or fewer" ([Rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits)).
- **Rate**: single-row token bucket `wiki_limiter` (capacity 10, refill 150/min = 2.5/s), debited with one conditional `UPDATE` that also checks `blocked_until`.
- **Backoff**: a `429` or `503` with `Retry-After` sets `blocked_until = now() + Retry-After` for the whole service, not just the calling run, because the limit is per client identity.
- **Waiting**: a waiter retries with jittered backoff (100 to 500 ms) and listens on `wk_wiki` (sent on every permit release). After 2 s of waiting the run emits phase `waiting_wikipedia` ("Waiting for Wikipedia (busy right now)", D-40).
- **Order**: not strict FIFO. Waiters that have waited over 10 s retry every 50 ms instead of every 500 ms, which approximates oldest-first without a ticket table.
- Every HTTP attempt, including retries inside one budget unit, takes a token.
- **Tavily discovery fallback (D-63)**: if a **search** has waited longer than `TAVILY_FALLBACK_WAIT_SECONDS` (default 5 s) for a permit or token, the run abandons the wait and calls Tavily search with `include_domains = ["en.wikipedia.org"]`. It still counts as one search budget unit (D-34). Result URLs are mapped to page titles; non-article URLs (`Special:`, `Talk:`, other languages) are dropped. Fetches, title lookups and revision checks never fall back: they always go through Wikimedia and the limiter. Each fallback is a persisted detail event ("Wikipedia is busy; searched via fallback") and a counter for the operator. If Tavily fails or is not configured, the search keeps waiting on the limiter.

Alternative considered: one "Wikipedia gateway" process that all workers call over HTTP (`09-sources` Decision 7a). Simpler in-process limiter, but it is a single point of failure and an extra hop; with more than one worker the Postgres limiter is needed anyway (ADR-014).

### 7.2 Capacity math (estimates)

| Quantity | Fast run | Detailed run |
|---|---|---|
| Wikimedia requests per run (1-3 searches, 0-3 fetches, 0-3 lookups, few retries) | 2 to 5 | 4 to 10 |
| Typical, with 30 percent reuse | about 3 | about 6 |

At 150 requests/min the service sustains roughly 50 fast or 25 detailed run starts per minute with no reuse. Fifty active runs that each last about 45 s need about 65 run starts per minute, so at the target cap of 50 the limiter becomes the bottleneck and runs show "waiting for Wikipedia", unless reuse is high or limits are raised (authenticated or exempted access, D-40). The 7-day TTL (D-51) lowers reuse compared with D-23. This is why the global cap starts at about 10. D-63 accepts the "waiting for Wikipedia" state at peak; the Tavily fallback removes searches (about a third of requests) from the limiter under load, but fetches still queue.

## 8. LLM provider rate limits (REL-3)

- Each worker holds an `asyncio.Semaphore` per `(provider, model)` sized `LLM_MAX_CONCURRENCY / worker_count` (config per provider, from the account's tier).
- Provider SDK `max_retries = 1` on non-writer stages and `max_retries = 2` on writer, set explicitly on every model (overrides Gemini's default of 6, `pitfalls.md` 5.4; LangGraph node `RetryPolicy` disabled on LLM nodes, D-78 / `05-performance/optimizations.md` 3.3); `429` honours `retry-after`.
- Models come from the operator preset for the run's mode, frozen on the run at submit (D-61, FR-15). Users never choose a provider.
- Fallbacks (D-68): each stage in the preset has an ordered fallback chain that may cross providers (for example writer: Claude mid, then OpenAI mid, then Gemini mid). `ModelGateway` executes an explicit async fallback loop (not bare `Runnable.with_fallbacks`, D-78 / `02-backend/llm-providers.md` 4), triggered by `429` after retries, `5xx`, timeouts, connection errors, and `ModelRefusalError` / Gemini safety blocks (once, logged for operator review, D-78), not by schema validation errors. Each call records the model that answered and `fallback_from` in `llm_usage`; the run's detail stream shows "Switched to backup model". Cost reservations use the price of the model being called. If every model in the chain fails, the stage fails visibly: research stages end with gaps; the writer failing makes the run `failed / provider_unavailable`.
- Structured output differs by provider (`json_schema` support, D-39); every model in a chain must pass the same structured-output smoke eval before the operator can enable it.
- Tokens per minute: a detailed run uses about 50k to 130k tokens over about a minute (`expected-performance.md` 3), so 50 concurrent runs on one provider need several million tokens per minute. Lower provider tiers may not allow this; the operator must check each provider's tier before raising the global cap (`05-performance/`).
- Embeddings use the single operator-chosen collection embedding model (D-62); it has no cross-provider fallback, because a second model would produce vectors in a different space. If it is down, ingestion of new articles fails and runs continue with reused articles and gaps with batches of up to 100 chunks.

## 9. Postgres connections (D-44)

No PgBouncer (D-44, `pitfalls.md` 3.4). Each process owns fixed pools created in its lifespan.

| Process | Pools | Max connections each | At launch (1 api, 1 worker) | At target (2 api, 2 workers) |
|---|---|---|---|---|
| api | app pool 10 + 1 `LISTEN` | 11 | 11 | 22 |
| worker | app pool 15 + checkpointer pool 15 + 1 `LISTEN` + 1 leader lock | 32 | 32 | 64 |
| migrate, cli | 1-2 each, short-lived | 4 | 4 | 4 |
| Headroom (psql, backups, monitoring) | | 10 | 10 | 10 |
| **Total** | | | **57** | **100** |

Langfuse Cloud (D-72) holds zero connections on the VPS Postgres cluster. Postgres defaults to `max_connections = 100`, which comfortably covers launch (57 + existing site's pools); raise `max_connections` to 150 before scaling to target (2 api, 2 workers) (`07-deployment/`). SSE streams hold no connection while idle (`overview.md` 7.3). Statement timeouts: `statement_timeout = 5s` for api queries, `30s` for ingestion writes and purge batches; `idle_in_transaction_session_timeout = 30s` everywhere.

## 10. Timeouts and retries (REL-3, REL-5)

| Call / process | Timeout | Retries | Budget effect | Source |
|---|---|---|---|---|
| Wikipedia search, lookup | connect 5 s, read 15 s, operation 45 s | 2, backoff 1 s, 3 s + jitter; `Retry-After` if at most 10 s | Same unit | `09-sources` section 3 |
| Wikipedia HTML fetch | connect 5 s, read 30 s, operation 45 s; body cap 10 MB | same, then TextExtracts fallback inside the unit | Same unit | same |
| Wikipedia limiter wait | up to 120 s per request, then fail the unit as `rate_limited` | | Unit consumed (search) / failed (fetch) | this doc 7 |
| LLM call | client timeout 60 s (writer 120 s); node timeout backstop 300 s | SDK 2; node `RetryPolicy` 2 on idempotent LLM nodes only | Counted in cost | `pitfalls.md` 5.3, 5.4 |
| Embedding call | 30 s | 2 | Counted in cost | |
| SMTP | connect 10 s, total 30 s | Outbox: 5 attempts at 1 min, 5 min, 30 min, 2 h, 6 h | n/a | FR-10 |
| Ingestion claim | lease 120 s, refreshed every 30 s; waiter max 60 s | | | 4.1 |
| Run lease | 60 s, heartbeat 15 s | | | `persistence-and-recovery.md` 5.2 |
| REL-5 active time | fast 300 s, detailed 900 s, counted only while `running` (queue and pause excluded, Wikipedia waits included) | | Run `failed / timeout` | D-66 |
| Clarification | 3 h (D-53) | | Run `cancelled / inactivity_timeout` | |
| Browser ACK | 30 s | | Then email | |
| SSE stream | keep-alive comment every 15 s; server closes at access-token expiry (max 15 min) | Client reconnects with `Last-Event-ID` | | `multi-user-and-security.md` 4 |
| Drain on deploy | 30 s grace, then hard cancel | | Re-queued | `overview.md` 8.8 |

The REL-5 timer is enforced twice: the runner wraps each run segment in `asyncio.timeout(remaining)`, and the leader's sweep catches runs whose runner is stuck in a way that still renews the lease (for example the checkpointer deadlock in `pitfalls.md` 2.2).

## Open questions

1. Is Wikimedia's 200/min limit counted per User-Agent or per IP for unauthenticated clients (`09-sources/comparison.md` open question 1)? If per IP, evals run from the same VPS share the budget with production.
2. What are the operator's actual provider tiers (RPM/TPM) for Anthropic, Google and OpenAI? They decide how far the global cap can rise, and fallback chains need headroom on the backup provider too.
5. What Tavily plan and monthly credit budget does the operator accept (D-63)? Fallback volume depends on peak load and is unknown until measured.
3. Should a run that has waited a long time in the queue (for example 30 minutes, under spend cap or overload) fail with `queue_timeout`, or wait indefinitely? This design waits indefinitely and shows why.
4. Does the eval runner (D-17) share the production limiter and spend cap, or run against a separate deployment?

## Decisions needed

1. **How are Tavily search results turned into candidates (D-63)?** Wikimedia search returns page ids, revision ids, intros and disambiguation flags; Tavily returns URLs, titles and snippets only.
   - (a) Map URLs to titles, use Tavily snippets as intros, and get page id, revision id and disambiguation status from the Wikimedia fetch itself (the parse response carries them), so the fallback adds no Wikimedia request.
   - (b) Run one batched Wikimedia `prop=info|pageprops` lookup for the candidate titles (one limiter token, which partly defeats the fallback).
   - (c) Use Tavily results as-is and skip disambiguation detection in fallback mode.
   - **Recommendation: (a).** No extra limiter load; disambiguation pages are caught at fetch time and the article is skipped with a gap note.

2. **How long does a cross-provider fallback stay in effect (D-68)?**
   - **Resolved: (b), D-78.** Per-process circuit breaker: after 3 failures of one model within 60 s, calls in that worker skip it for 60 s, then allow a half-open probe (`02-backend/llm-providers.md` 4, `05-performance/optimizations.md` 3.3).

### Resolved at checkpoint 2

| # | Question | Resolution |
|---|---|---|
| 1 | New submissions while the global spend cap is tripped | Rejected with 503 "paused until 00:00 UTC", operator alerted (D-67) |
| 2 | Does reuse extend article expiry? | No (D-70) |
| 3 | Fallback when a provider is down | Cross-provider fallback chain per stage, operator-configured (D-68; D-47 overridden by D-61) |
| 4 | Per-user daily spend cap | Not at launch (D-70) |
| 5 | REL-5 active-time limits | Fast 5 min, detailed 15 min (D-66) |
