# State machines

Status: draft v0.1 (2026-12-21). This doc owns the final run state list that FRD section 5 deferred to architecture.

Requirements: FR-5, FR-6, FR-7, FR-8, FR-9, FR-10, FR-14, FR-17, FR-19, FR-20, FR-21, NFR-1, REL-2, REL-4, REL-5. Decisions: D-11, D-12, D-27, D-31, D-35, D-39, D-41, D-46, D-51, D-53, D-54.

## 1. Model: coarse status, phase, reasons

A run has three fields that together describe where it is:

| Field | Values | Who reads it |
|---|---|---|
| `status` (coarse, drives slots and the scheduler) | `queued`, `running`, `awaiting_clarification`, `completed`, `completed_with_gaps`, `failed`, `cancelled` | Scheduler, API, UI badges |
| `phase` (only while `running`; drives headlines) | `starting`, `analyzing`, `decomposing`, `searching`, `waiting_wikipedia`, `reading`, `retrieving`, `writing`, `validating`, `judging`, `revising`, `finalizing` | UI headline (FR-19), metrics (OBS-2) |
| `queued_reason` (only while `queued`) | `new`, `resume_clarification`, `resume_crash`, `resume_drain` | UI ("Resuming..."), metrics |
| `end_reason` (only when terminal) | see section 2.3 | UI, notifications, evals |

FRD section 5 listed `searching`, `ingesting`, `retrieving`, `answering`, `verifying` as sub-phases of running. They map to `phase` values (`ingesting` is `reading`, `answering` is `writing`, `verifying` is `validating` + `judging`). Only `status` participates in slot accounting, which keeps the scheduler query simple: **a slot is held exactly when `status = 'running'`** (NFR-1).

## 2. Run state machine

### 2.1 Diagram

```mermaid
stateDiagram-v2
  [*] --> queued: T1 submit (api)
  queued --> running: T2 admit (worker)
  running --> awaiting_clarification: T3 interrupt (runner)
  awaiting_clarification --> queued: T4 reply (api)
  running --> queued: T5 lease expired (leader) or drain (worker)
  running --> completed: T6 finalize
  running --> completed_with_gaps: T6 finalize
  running --> failed: T7 error or REL-5 timeout or crash loop
  queued --> cancelled: T8 cancel (api, operator)
  running --> cancelled: T9 cancel honoured (runner)
  awaiting_clarification --> cancelled: T10 cancel (api) or inactivity (leader, D-53)
  completed --> [*]
  completed_with_gaps --> [*]
  failed --> [*]
  cancelled --> [*]
```

### 2.2 Allowed transitions

Every transition is one conditional `UPDATE runs SET ... WHERE id = $1 AND status = <from>` (plus extra guards listed) in a transaction that also writes the matching event (ADR-006). Zero rows updated means another actor already moved the run; the caller re-reads and reports the current state.

| # | From | To | Trigger | Actor | Guards | Side effects in the same transaction |
|---|---|---|---|---|---|---|
| T1 | (none) | `queued` | `POST /v1/runs` | api | Verified email (D-54); valid input (SEC-2); rate limit (SEC-5); daily quota (D-55); unique `(user_id, request_id)` | Chat created if absent (FR-17); `queue_ts = now()`; event `run.queued`; `pg_notify('wk_queue')` |
| T2 | `queued` | `running` | Admission loop | worker | Under admission lock: global running < cap; user running < 2; global daily spend cap not hit (D-55); `cancel_requested_at IS NULL` | `lease_owner`, `lease_expires_at`, `segment_started_at`, `attempts += 1`, `started_at` if first; event `run.started` or `run.resumed` |
| T3 | `running` | `awaiting_clarification` | Graph returns with an interrupt | worker (runner) | `interactive = true`; at most one clarification per run | Clarification row `open`, `expires_at = now() + CLARIFICATION_TTL` (D-53); `active_ms += now() - segment_started_at`; lease cleared; event `clarification.requested` |
| T4 | `awaiting_clarification` | `queued` | `POST /v1/runs/{id}/clarification` | api | Clarification `open` and not expired; option id in offered set or free text within limits | Clarification `answered`; `queued_reason = resume_clarification`; `queue_ts` unchanged (D-66); event `clarification.answered`; `pg_notify('wk_queue')` |
| T5a | `running` | `queued` | Lease expired | leader (sweeper) | `lease_expires_at < now()`; `attempts < MAX_RUN_ATTEMPTS` (3) | `queued_reason = resume_crash`; `active_ms` updated; lease cleared; event `run.interrupted` |
| T5b | `running` | `queued` | Worker shutdown drain | worker | Owning worker only | `queued_reason = resume_drain`; event `run.interrupted` |
| T6 | `running` | `completed` or `completed_with_gaps` | `finalize` node | worker | Validated answer exists; `completed_with_gaps` when any gap, budget or cost-cap stop, or dropped claim | `answers`, `answer_claims`, `citations` (snapshots, D-52), `run_topics`; notification row `pending_browser`; `finished_at`; event `run.finished` |
| T7 | `running` | `failed` | Unrecoverable error; REL-5 active-time limit; crash loop | worker or leader | For timeout: `active_ms + (now() - segment_started_at) > limit`; for crash loop: `attempts >= MAX_RUN_ATTEMPTS` | Error JSON (code, message, stage); notification row; event `run.finished` |
| T8 | `queued` | `cancelled` | `POST /v1/runs/{id}/cancel`; operator CLI | api, cli | Row locked `FOR UPDATE` | `end_reason = user_cancelled` or `operator_cancelled`; notification `skipped` for user cancel; event |
| T9 | `running` | `cancelled` | Runner observes `cancel_requested_at` | worker | Owning worker; or leader if the lease expired while a cancel was pending | Same as T8; lease cleared |
| T10a | `awaiting_clarification` | `cancelled` | `POST /v1/runs/{id}/cancel` | api | Clarification `open` | Clarification `cancelled`; checkpoint thread deleted; `end_reason = user_cancelled` |
| T10b | `awaiting_clarification` | `cancelled` | `CLARIFICATION_TTL` elapsed | leader | `clarifications.expires_at < now()` and still `open` | Clarification `expired`; `end_reason = inactivity_timeout`; checkpoint deleted (D-53); notification row (FR-21); event `run.expired`; chat signal "ended due to inactivity" |

Not allowed (examples): any transition out of a terminal status; `awaiting_clarification -> running` directly (resume always goes through the queue so caps hold); `queued -> awaiting_clarification`.

### 2.3 Terminal reasons

| Status | `end_reason` | Meaning | Notifies? |
|---|---|---|---|
| `completed` | `answered` | All sub-questions covered, no gaps | Yes |
| `completed_with_gaps` | `gaps_reported` | Writer or judge listed gaps | Yes |
| | `budget_exhausted` | 3 searches or 3 fetches used, or 3 failed fetches (D-34), before full coverage | Yes |
| | `cost_cap` | Per-run USD 0.50 reached (D-41); answer from evidence so far | Yes |
| | `no_evidence` | Nothing usable found; the answer explains what was tried | Yes |
| `failed` | `timeout` | REL-5 active-time limit | Yes |
| | `provider_unavailable` | Every model in the stage's cross-provider fallback chain failed after retries (D-68) | Yes |
| | `invalid_model_output` | Structured output failed validation twice in a required node | Yes |
| | `crash_loop` | `MAX_RUN_ATTEMPTS` (3) resumes all crashed | Yes |
| | `internal_error` | Bug; error id logged | Yes |
| | `collection_reset` | Operator ran `reset --force` while the run was active (D-26) | Yes |
| `cancelled` | `user_cancelled` | User cancelled | No (D-70) |
| | `inactivity_timeout` | No clarification reply within 3 h (D-53, FR-21) | Yes |
| | `operator_cancelled` | Operator CLI | Yes |

Status choice for inactivity: `cancelled` with `end_reason = inactivity_timeout` rather than a new `expired` status, so the status set stays as small as the FRD's (D-70).

### 2.4 Invariants

Checked by constraints where possible, otherwise by a periodic `invariants` job that logs and alerts (OPS-3).

| # | Invariant | Enforced by |
|---|---|---|
| I1 | `count(status='running') <= GLOBAL_MAX_ACTIVE_RUNS`, and per user `<= 2` | Admission lock (`concurrency-and-budgets.md` 2); periodic check |
| I2 | Terminal statuses are absorbing | `WHERE status = <from>` on every update; trigger rejects updates of `status` on terminal rows |
| I3 | `status = 'running'` implies `lease_owner` and `lease_expires_at` are not null | CHECK constraint |
| I4 | `status = 'awaiting_clarification'` implies exactly one `open` clarification row and no lease | CHECK (no lease) + partial unique index on open clarifications |
| I5 | `status in (completed, completed_with_gaps)` implies exactly one `answers` row | Same transaction (T6); periodic check |
| I6 | Every terminal run has exactly one `notifications` row (status `skipped` allowed) | Unique `notifications(run_id)`; same transaction |
| I7 | `searches_used <= 3`, `fetches_used <= 3`, `fetch_failures <= 3`, `lookups_used <= 3` | CHECK constraints on `runs` mirrors; ledger reservation logic (ADR-005) |
| I8 | Per-run event `seq` is strictly increasing with no gaps | Allocated under the run row lock (ADR-006) |
| I9 | A run's `user_id` equals its chat's `user_id` | Composite FK `(chat_id, user_id) -> chats(id, user_id)` |
| I10 | `cost_usd` never exceeds `cost_cap_usd` by more than one call's settled overrun | Reservation before every LLM call (`concurrency-and-budgets.md` 6) |
| I11 | No article linked to a non-terminal run is purged | Purge query guard + row locks (`concurrency-and-budgets.md` 4.4) |

## 3. Stage headlines (FR-19, D-39)

Every status change and phase change writes an event with `visibility = 'headline'` and a plain-language `headline` string. Internal steps write `visibility = 'detail'` events that the UI shows inside collapsible drop-downs. The final answer appears only after validation (D-39), in the `answer.ready` event.

| Status / phase | Headline (template) | Typical detail events underneath (collapsed) |
|---|---|---|
| `queued` / `new` | "Waiting in line (position {n})" or "Waiting: you already have 2 research runs going" or "Paused: daily service capacity reached, resumes at {time}" (only runs queued before the cap tripped; new submits get 503, D-67) | `queue.position` |
| `queued` / `resume_clarification` | "Got your answer, picking up where we left off" | |
| `queued` / `resume_crash`, `resume_drain` | "Resuming after an interruption" | `run.interrupted` (reason) |
| `running` / `starting` | "Getting started" | models chosen, mode, budget |
| `analyzing` | "Understanding your question" | ambiguity verdict, interpretations, title lookups |
| `awaiting_clarification` | "Need your input: which {subject} did you mean?" | options with short descriptions |
| `decomposing` (detailed) | "Breaking your question into {k} parts" | sub-questions |
| `searching` | "Searching Wikipedia for \"{query}\"" | candidates with intros, disambiguation flags, "already saved" marks; budget left |
| `waiting_wikipedia` | "Waiting for Wikipedia (busy right now)" | wait time, limiter position (D-40); "searched via fallback" when a search went to Tavily (D-63) |
| `reading` | "Reading \"{title}\"" / "Using saved article \"{title}\"" / "Could not read \"{title}\": {reason}" | `article.added`, `article.reused`, `article.failed`, `article.skipped`, `article.truncated`, section count |
| `retrieving` | "Looking through saved passages" | queries, passages (title, section, short snippet, score) |
| research loop decisions (detailed) | "Deciding what to look up next" | the agent's stated reason (shown as text, never rendered as HTML) |
| `writing` | "Writing the answer" | evidence count, sub-questions covered |
| `validating` | "Checking every citation" | invalid or dropped citations |
| `judging` | "Double-checking the answer" | per-claim support, coverage |
| `revising` | "Looking for missing evidence" | judge's missing aspects, remaining budget |
| `finalizing` | "Finishing up" | |
| `completed` | "Done" | |
| `completed_with_gaps` | "Done, with gaps: {short reason}" | gap list |
| `failed` | "Something went wrong: {plain reason}" | error id (no stack traces) |
| `cancelled` / `user_cancelled` | "Cancelled" | |
| `cancelled` / `inactivity_timeout` | "Ended due to inactivity" | when the question was asked |

Headline strings are produced by code templates, not by the LLM, so they are stable, translatable, and free of injected article text (SEC-3). Values interpolated from Wikipedia (titles, queries) are escaped and length-limited.

## 4. Clarification sub-state

```mermaid
stateDiagram-v2
  [*] --> open: T3
  open --> answered: T4 reply
  open --> expired: T10b after CLARIFICATION_TTL (3h)
  open --> cancelled: T10a cancel
  answered --> [*]
  expired --> [*]
  cancelled --> [*]
```

Rules:

- One clarification per run at most (D-11, design review).
- Reply and expiry race on `UPDATE clarifications SET status = ... WHERE run_id = $1 AND status = 'open'` inside the same transaction as the run transition. Exactly one wins. A losing reply gets `409 run_expired`; the UI offers "Ask again", which creates a new run in the same chat with the question and the chosen option prefilled (new `request_id`).
- The same reply sent twice returns `200` with the current state (idempotent by `(run_id, option_id)`); a different reply after an accepted one returns `409 already_answered`.
- `expires_at` is fixed when the clarification opens. Activity elsewhere in the app does not extend it (D-70).
- Reminder: about 30 minutes before expiry the leader sends a `clarification.reminder` signal on the user stream; open tabs show a toast and OS notification. Browser only, never email (D-66). No reminder is recorded as a notification row.

## 5. Notification sub-state (FR-6, FR-9, FR-10, REL-4)

FRD names: `not_due -> pending -> delivered_browser | delivered_email | pending_retry -> failed`. This design splits `pending` into its two waiting stages and adds `sending` and `skipped`.

```mermaid
stateDiagram-v2
  [*] --> not_due: run created (no row yet)
  not_due --> pending_browser: run terminal (T6, T7, T10b, operator cancel)
  not_due --> skipped: user_cancelled
  pending_browser --> delivered_browser: ACK from a tab
  pending_browser --> pending_email: no ACK by deadline (30 s)
  pending_email --> sending: dispatcher claims
  pending_retry --> sending: next_attempt_at reached
  sending --> delivered_email: SMTP accepted
  sending --> pending_retry: SMTP error, attempts < 5
  sending --> failed: attempts = 5
  sending --> sending: lease expired, reclaimed
  delivered_browser --> [*]
  delivered_email --> [*]
  failed --> [*]
  skipped --> [*]
```

| From | To | Actor | Guard |
|---|---|---|---|
| (none) | `pending_browser` | finalize / leader / api cancel path | Same transaction as the terminal run status |
| `pending_browser` | `delivered_browser` | api (ACK) | ACK from a session of the same user; `WHERE status = 'pending_browser'` |
| `pending_browser` | `pending_email` | notifier | `browser_deadline_at < now()` |
| `pending_email`, `pending_retry` | `sending` | notifier | `FOR UPDATE SKIP LOCKED`, `next_attempt_at <= now()`, lease 60 s |
| `sending` | `delivered_email` / `pending_retry` / `failed` | notifier | 5 total attempts: attempt 1 immediate at 30 s deadline, then 4 retries at `+1 min, +5 min, +30 min, +6 h` (D-78 / `02-backend/notifications.md`) |

Late ACK after `pending_email` or later: record `acked_at`; if still `pending_email` (email not yet sent) the ACK wins and sets `delivered_browser`; otherwise status is unchanged. The UI shows "Delivered in browser", "Emailed", "Email retrying (attempt n of 5)" or "Email failed", and the run result is always available regardless (FR-6).

Outbound email rows (shared by run notifications, verification and password reset, D-54) have their own small machine: `queued -> sending -> sent | retry_wait -> failed`, with the same backoff.

## 6. Article (collection) state (FR-12, FR-20, NFR-2)

Shown here because runs wait on it. Full rules in `concurrency-and-budgets.md` section 4.

```mermaid
stateDiagram-v2
  [*] --> ingesting: first claim (run A)
  ingesting --> ready: chunks written in one transaction
  ingesting --> failed: download or extraction failed
  ingesting --> ingesting: claim lease expired, reclaimed
  failed --> ingesting: another run claims (its own budget)
  ready --> purged: purge job, expires_at passed, no non-terminal run linked (D-51)
  purged --> ingesting: re-fetch after expiry (costs a fetch)
  ready --> ingesting: re-fetch of an expired, not yet purged article
```

"Expired" is not a stored state: an article with `status = 'ready'` and `expires_at <= now()` is invisible to reuse and retrieval (FR-20) even before the purge job runs.

## 7. Chat lifecycle (FR-17)

```mermaid
stateDiagram-v2
  [*] --> active: create (explicit or with first question)
  active --> active: rename, new question, run ends
  active --> archived: archive
  archived --> active: unarchive
```

| Event | Rule |
|---|---|
| Create | `POST /v1/chats`, or implicitly by `POST /v1/runs` without `chat_id`; title defaults to the first 80 characters of the first question |
| New question | Appended with the next `chat_ordinal` (order of questions in the chat) |
| Run ends by inactivity (D-53) | The chat shows an "ended due to inactivity" marker on that question. The chat stays `active` and accepts new questions (D-66) |
| Archive | Hidden from the default list; read-only for new questions; existing runs keep running and notifying |
| Submit to an archived chat | `409 chat_archived` (D-70) |
| Delete | Not in v1 (FR-17 lists list, rename, archive only) |

## 8. User account state (D-54)

```mermaid
stateDiagram-v2
  [*] --> unverified: register
  unverified --> active: verify email link
  active --> active: password reset, token changes
  unverified --> disabled: operator
  active --> disabled: operator
  disabled --> active: operator
```

`unverified` users can sign in, read the UI, and resend the verification email, but `POST /v1/runs` returns `403 email_unverified` (D-55). `disabled` revokes all sessions and personal tokens immediately; queued and paused runs are cancelled with `operator_cancelled`.

## Open questions

1. Should a failed run offer a one-click "Retry" that creates a new run with the same question (new `request_id`)? It is purely UI, but it changes how `failed` reads.
2. Should `queue.position` events be written per position change (many rows when the queue is long) or only sent as user-stream signals? This design sends them as non-persisted signals plus one persisted event when the run starts.
3. Is 30 seconds the right browser ACK window before email? Shorter means more emails when the tab is slow to reconnect; longer delays email for users who left.

## Decisions needed

No open decisions in this doc.

### Resolved at checkpoint 2

| # | Question | Resolution |
|---|---|---|
| 1 | Queue priority of a run resumed after clarification | Keeps its original `queue_ts` (D-66) |
| 2 | Terminal status for inactivity expiry | `cancelled` with `end_reason = inactivity_timeout` (D-70) |
| 3 | Does activity extend the clarification TTL? | No, fixed 3 h (D-70); browser-only reminder before expiry (D-66) |
| 4 | Is the chat usable after inactivity expiry? | Yes, stays `active` (D-66) |
| 5 | Submit to an archived chat | `409 chat_archived` (D-70) |
