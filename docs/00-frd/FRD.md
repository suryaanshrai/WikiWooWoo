# FRD: Live Research Agent (WikiWooWoo)

Status: draft v0.1 (2026-12-21). Source: `problem_statement.md`, user's Excalidraw design (`proposed-design.md`), decisions in `decisions-log.md`.

Every other doc in `docs/` cites the requirement IDs below. IDs are stable: never renumber; deprecate instead.

## 1. Purpose

A hosted, multi-user assistant that takes a research question, decides which English Wikipedia articles to read, ingests them into a shared searchable collection, and answers with citations and explicit gaps. Users watch the research live in a browser and get notified when a run finishes.

## 2. Actors

| Actor | Description |
|---|---|
| External sender | Any HTTP client holding an API key. Submits questions with a unique `request_id`. May be non-interactive. |
| Browser user | Person using the web UI with an API key. Watches runs live, answers clarifications, receives notifications. |
| Notification receiver | The browser tab holding the run's live stream, or the user's email inbox as fallback. |
| Operator | Person running the service: deploys, resets collection, reads metrics, runs evals. |
| Wikipedia / search provider | External source of articles. Can be slow, rate-limited or failing. |
| LLM / embedding providers | Anthropic, Google Gemini, OpenAI. Can be slow, rate-limited or failing. |

## 3. Functional requirements

### From the problem statement

| ID | Requirement | Acceptance criteria |
|---|---|---|
| FR-1 | Accept research questions | `POST` with question + client-unique `request_id` creates a run or returns the existing run for that `(user, request_id)`. Response includes run id and status. Validation errors are explicit. |
| FR-2 | Discover and ingest articles | The agent chooses search queries and which articles to read. The app fetches them, extracts readable text, and stores searchable passages with article title and source URL (plus revision id). The collection starts empty. |
| FR-3 | Adapt the investigation | The agent can retrieve passages, judge whether evidence is sufficient, and search/fetch another article if not, within budget (NFR-3). |
| FR-4 | Answer with evidence | Every material claim links to a supporting article (title + URL, ideally section). The answer lists gaps: what could not be supported or found. Unresolvable citations are rejected before delivery. |
| FR-5 | Live research progress | Browser view shows run status, each search (query + results), each article added (or reused / failed), and the final answer or error, live without refresh. |
| FR-6 | Notify on finish | When a run reaches a terminal state, notify the receiver. UI shows delivered / awaiting retry / failed. Notification failure never hides or loses the result. |

### Added by user decisions

| ID | Requirement | Acceptance criteria |
|---|---|---|
| FR-7 | Clarification, interactive mode | For ambiguous questions (e.g. "Apple"), the run pauses in `awaiting_clarification` with choices; a reply via UI or API resumes it. The run slot is released while paused. Timeout policy defined. |
| FR-8 | Clarification, non-interactive mode | When interactive clarification is off (per request or per key), the run completes with an answer that names the interpretations and either answers the most likely one with a stated assumption or asks the sender to resubmit. |
| FR-9 | Browser notification | If a browser tab is subscribed to the run's stream at finish time, show an in-app toast and an OS notification (Notification API, if permitted). The client ACK marks it delivered. |
| FR-10 | Email fallback | If no browser ACK within a timeout, send email via SMTP to the key owner's address. Retries with backoff. Final status recorded. |
| FR-11 | Run history | A user can list and open their past runs with full event timeline, answer, citations, notification status. |
| FR-12 | Collection reuse | Articles already in the shared collection (same page, acceptable revision age) are reused without spending fetch budget; UI shows "reused". |
| FR-20 | Index freshness | Indexed content older than 7 days is never used for retrieval and is purged by a background job; cited passages survive as snapshots on citations (D-51, D-52). |
| FR-21 | Inactivity expiry | A run paused for clarification longer than `CLARIFICATION_TTL` (default 3h) ends with reason `inactivity_timeout` and notifies the user (D-53). |
| FR-13 | Collection reset | Operator command empties the collection (articles, chunks, embeddings) safely, without touching run history. |
| FR-14 | Cancel run | A user can cancel their queued, running or paused run; it ends in `cancelled` and frees its slot. |
| FR-16 | Research map | On request, build an Obsidian-style graph of the user's questions, sub-questions, articles, topics and answers, plus an LLM summary of what the user is exploring. Scope: one run/chat or all of the user's runs. Private to the user (MU-1). See `11-research-map/`. |
| FR-17 | Chats | A user has many chats; each chat holds many questions (runs) in order. Chats segregate research topics; list, rename, archive. |
| FR-18 | Answer modes | Per question, before submit, the user picks **fast** or **detailed** (tooltips explain trade-off). Indexing is identical; retrieval and answering differ. Mode recorded on the run. |
| FR-19 | Stage headlines | Each pipeline stage emits a plain-language headline; internal steps are collapsible. Final answer shown after citation validation. |
| FR-15 | Model selection | Model per pipeline stage is configurable (Claude / Gemini / OpenAI); defaults set by operator; recorded on each run for evals. |

## 4. Non-functional requirements

### From the problem statement

| ID | Requirement | Acceptance criteria |
|---|---|---|
| NFR-1 | Bounded active runs | At most 2 active runs per user, and at most `GLOBAL_MAX_ACTIVE_RUNS` (default 2) across the service. Extra runs queue in FIFO order with visible position. **Deviation:** the problem statement says 2 globally; per-user limit added for the live service, global default kept at 2. |
| NFR-2 | Concurrency and duplicates | Repeated submissions with the same `(user, request_id)` never create a second run (idempotent, also under races). Two runs needing the same article ingest it once; the other waits or reuses. |
| NFR-3 | Bounded research | Per run: at most 3 searches and at most 3 article fetches, across all stages, loops, retries and resumes. Reused articles do not count as fetches. Budget visible in UI. |
| NFR-4 | Source failures | A failed fetch is a visible event with a reason. The run continues with remaining evidence and reports the gap. Whether a failed fetch consumes budget is defined explicitly. |

### Added groups

| ID | Requirement |
|---|---|
| REL-1 | Run state, events, budget counters and agent checkpoints are durable in Postgres. |
| REL-2 | After a process crash or deploy, in-flight runs resume from their last checkpoint without re-spending budget or duplicating events. |
| REL-3 | Every external call (search, fetch, LLM, embedding, SMTP) has timeouts and bounded retries with backoff; retries never break NFR-3. |
| REL-4 | Notification delivery uses a durable outbox; at-least-once delivery, deduplicated on the client by notification id. |
| REL-5 | Runs stuck beyond a max wall-clock time end in `failed` with reason `timeout`, freeing the slot. |
| SEC-1 | Users self-register with email + password and must verify email. All API and stream endpoints require a bearer token (session access token or personal API token); tokens stored hashed, revocable (D-54). |
| SEC-2 | Inputs validated at the boundary (question length, `request_id` format, clarification payload). |
| SEC-3 | Article text is treated as untrusted data: instructions inside it never change agent behavior, tools, or budgets. |
| SEC-4 | Secrets (LLM keys, SMTP, DB) never in code, logs, or client bundles. |
| SEC-5 | Rate limits per key on submissions and API calls. |
| MU-1 | Runs, events, answers and notifications are private to the owning key's user. The article collection is shared. |
| MU-2 | Per-user quotas (runs per day, spend cap) configurable. |
| OBS-1 | Structured logs with run id and user id on every line. |
| OBS-2 | Per-run metrics: latency per stage, tokens and cost per model, searches/fetches used, outcome. |
| OBS-3 | Tracing of agent steps (LLM calls, tools) viewable by operator. |
| OPS-1 | One-command deploy to the user's server (containers), HTTPS, migrations. |
| OPS-2 | Postgres backups and restore procedure. |
| OPS-3 | Health and readiness endpoints; alerts on error rate, queue depth, notification failures. |
| EVAL-1 | An eval suite with tagged cases (regression, progressive, negative, ambiguity, hallucination-trap, etc.) runs via `/eval` and produces a report per model. |
| EVAL-2 | Quality bars (groundedness, citation precision, clarification precision, budget adherence) defined as thresholds; regressions block release. |
| EVAL-3 | LLM judging runs through Claude Code subagents (judge panel), not provider APIs. |

## 5. Run states (initial; architecture doc owns the final list)

`queued` -> `searching` / `ingesting` / `retrieving` / `answering` / `verifying` (sub-phases of `running`) -> `awaiting_clarification` (pause) -> `completed` | `completed_with_gaps` | `failed` | `cancelled`.

Notification sub-state per run: `not_due` -> `pending` -> `delivered_browser` | `delivered_email` | `pending_retry` -> `failed`.

## 6. Glossary

| Term | Meaning |
|---|---|
| Run | One research job for one question, identified by server `run_id` and client `request_id`. |
| Collection | Shared store of ingested articles, passages (chunks) and embeddings. |
| Passage / chunk | A searchable piece of an article with title, URL, section, revision id. |
| Search | One call to the search provider. Counts toward NFR-3. |
| Fetch | One download of an article not already usable from the collection. Counts toward NFR-3. |
| Citation | Inline marker in the answer that resolves to a chunk and its article URL. |
| Gap | A part of the question the evidence did not support. |
| Checkpoint | Persisted agent state allowing resume (LangGraph checkpointer). |
| Slot | Permission to be an active run under NFR-1. |

## 7. Out of scope (v1)

- Non-English Wikipedia and non-Wikipedia sources in answers (search engines may be used only to find Wikipedia articles, see `09-sources`).
- User sign-up flows, OAuth, billing. Keys issued by the operator.
- Mobile apps. Responsive web only.
- Fine-tuning models.

## Open questions

- Clarification timeout and what happens on expiry (auto-assume vs cancel).
- Does a failed fetch consume fetch budget? (NFR-4)
- Revision freshness for reuse (FR-12): any age, or re-fetch after N days?
- Who may run FR-13 reset on the live service, and does it need a maintenance window?

## Decisions needed

See `decisions-log.md` for decided items; the questions above are pending.
