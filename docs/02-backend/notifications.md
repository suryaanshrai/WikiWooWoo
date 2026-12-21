# Notifications and outbound email

Status: draft v0.1 (2026-12-21). Owner: backend (`docs/02-backend/`).

Requirements: FR-6, FR-9, FR-10, FR-21, REL-3, REL-4, SEC-1, SEC-4, MU-1, OBS-1, OBS-2, OPS-3. Decisions: D-04, D-12, D-53, D-54, D-66, D-67, D-70.

Architecture inputs: `../01-architecture/overview.md` 7.4 & 8.5, `state-machine.md` 4 & 5, `persistence-and-recovery.md` 3.8 & 6, `multi-user-and-security.md` 2 & 10, `adr/ADR-007-notification-outbox.md`, `../03-frontend/stack.md` 6.

## 1. Design overview

WikiWooWoo uses a **two-table transactional outbox** in Postgres (ADR-007, REL-4):

1. `notifications`: one row per terminal run (`UNIQUE (run_id)`), created in the **exact same database transaction** that commits the run's terminal status (`completed`, `completed_with_gaps`, `failed`, or `cancelled / inactivity_timeout`, `operator_cancelled`). Guarantees that a finished run never loses its notification and a notification failure never hides or rolls back the research result (FR-6).
2. `outbound_emails`: a shared SMTP outbox used by **all** transactional email—run-completion fallbacks (FR-10), email verification and password reset (D-54), password-reset token notices (D-70), and operator alerts (D-67, OPS-3).

```mermaid
flowchart TD
  TERM["Run reaches terminal state<br/>(same tx: runs + answers + notifications)"] -->|"user_cancelled (D-70)"| SKIP["notifications.status = skipped"]
  TERM -->|"answered / gaps / failed /<br/>inactivity_timeout / op cancel"| PB["notifications.status = pending_browser<br/>browser_deadline_at = now() + 30s"]
  PB -->|"SSE run.finished + user stream notification.due"| TAB{"Any open tab ACKs<br/>POST /v1/notifications/{id}/ack?"}
  TAB -->|"Yes, before email claimed"| DB["delivered_browser"]
  TAB -->|"No ACK by deadline (30 s)"| PE["Leader creates outbound_emails row<br/>status = pending_email"]
  PE --> DISP["Worker email dispatcher<br/>FOR UPDATE SKIP LOCKED (60 s lease)"]
  DISP --> SMTP["SMTP relay (aiosmtplib, STARTTLS)"]
  SMTP -->|"250 OK"| DE["outbound_emails = sent<br/>notifications = delivered_email"]
  SMTP -->|"transient/network error,<br/>attempts < 5"| PR["retry_wait / pending_retry<br/>backoff: 1m, 5m, 30m, 2h, 6h"]
  PR --> DISP
  SMTP -->|"attempts == 5 or<br/>hard 5xx permanent reject"| FAIL["outbound_emails = failed<br/>notifications = failed<br/>(answer stays intact, FR-6)"]
```

## 2. Which run outcomes notify

| Run terminal status | `end_reason` | Creates `notifications` row? | Initial `notifications.status` |
|---|---|---|---|
| `completed` | `answered` | Yes | `pending_browser` |
| `completed_with_gaps` | `gaps_reported`, `budget_exhausted`, `cost_cap`, `no_evidence` | Yes | `pending_browser` |
| `failed` | `timeout`, `provider_unavailable`, `invalid_model_output`, `crash_loop`, `internal_error`, `collection_reset` | Yes | `pending_browser` |
| `cancelled` | `inactivity_timeout` (D-53, FR-21) | Yes | `pending_browser` |
| `cancelled` | `operator_cancelled` | Yes | `pending_browser` |
| `cancelled` | `user_cancelled` (D-70) | Yes (invariant I6) | `skipped` (no toast, no email) |

## 3. Browser delivery, multi-tab coordination, and ACK (FR-9, D-70)

### 3.1 Delivery to any open tab (D-70)

When `finalize` (or the leader for `inactivity_timeout` / `timeout`) commits a terminal run:
1. It inserts the `notifications` row with `id = uuid7()`, `status = 'pending_browser'`, `browser_deadline_at = now() + BROWSER_ACK_SECONDS` (default **30 s**).
2. In the same transaction it writes the terminal `run_events` row (`run.finished` or `run.expired`) carrying `notification_id`, and calls `pg_notify('wk_events', ...)` plus `pg_notify('wk_user', ...)`.
3. Every `api` process's Event Hub pushes:
   - `run.finished` / `run.expired` on `GET /v1/runs/{run_id}/events` (if the user is watching that run), **and**
   - `notification.due` on `GET /v1/stream` to **every open tab** of that `user_id` (D-70).
4. If a tab reconnects within the 30 s window, `GET /v1/stream`'s initial `hello` frame lists all `pending_browser` notifications for that user so a brief network drop does not trigger an unnecessary email.

### 3.2 Client ACK and race handling

The SPA deduplicates across tabs by `notification_id` using `navigator.locks` + `localStorage` ring buffer (`../03-frontend/stack.md` 6.1) and sends `POST /v1/notifications/{id}/ack`.

Server SQL (single atomic statement, MU-1 scoped to `user_id`):

```sql
UPDATE notifications
SET
  acked_at = coalesce(acked_at, now()),
  delivered_at = CASE
    WHEN status IN ('pending_browser', 'pending_email') THEN now()
    ELSE delivered_at
  END,
  status = CASE
    WHEN status IN ('pending_browser', 'pending_email') THEN 'delivered_browser'
    ELSE status
  END
WHERE id = $notification_id
  AND user_id = $user_id
RETURNING id, run_id, status, acked_at, delivered_at;
```

If an ACK beats the email dispatcher while `status = 'pending_email'` (row already created in `outbound_emails` with `status = 'queued'`), the handler also cancels the unsent email row (`UPDATE outbound_emails SET status = 'sent', last_error = 'superseded_by_browser_ack' WHERE id = $email_id AND status = 'queued'`). If SMTP already started (`sending` or `delivered_email`), the ACK records `acked_at` and leaves `status = 'delivered_email'` intact (at-least-once semantics, REL-4).

### 3.3 OS Notification payload contract (FR-9)

The server sends pre-formatted plain-text `title` and `body` fields inside `notification.due` (never raw HTML, never untrusted article prose, SEC-3) so the browser passes them straight to `new Notification(title, options)`:

```json
{
  "notification_id": "019b41b2-...",
  "run_id": "019b41a8-...",
  "chat_id": "019b4190-...",
  "status": "completed",
  "end_reason": "answered",
  "title": "Research finished",
  "body": "Compare the founding dates and headquarters of Apple Inc. and...",
  "tag": "wk-notif-019b41b2-...",
  "target_path": "/chats/019b4190-...?run=019b41a8-..."
}
```

| Run outcome | `title` | `body` (truncated to 120 chars, plain text) |
|---|---|---|
| `completed` | `"Research finished"` | `<question preview>` |
| `completed_with_gaps` | `"Research finished with gaps"` | `<question preview>` |
| `failed` | `"Research run failed"` | `<plain reason> — <question preview>` |
| `cancelled / inactivity_timeout` | `"Research ended due to inactivity"` | `Clarification timed out — <question preview>` |

Using `tag = "wk-notif-<notification_id>"` causes the OS notification center to collapse any accidental duplicate fire across tabs into a single banner (REL-4).

## 4. Clarification expiry reminder (D-66, FR-21)

- Runs paused in `awaiting_clarification` have a fixed 3-hour deadline (`CLARIFICATION_TTL`, D-53, D-70).
- Every 60 s the maintenance leader queries open clarifications where `expires_at <= now() + CLARIFICATION_REMINDER_BEFORE` (default **30 min**) AND `reminder_sent_at IS NULL` (column added to `clarifications`).
- For each match it atomically sets `reminder_sent_at = now()` and emits `clarification.reminder` on the user's SSE stream (`pg_notify('wk_user', ...)`).
- **Browser only, never email (D-66):** no `notifications` row and no `outbound_emails` row are created for the reminder. If the user has no tab open, no reminder is delivered; when the 3 hours elapse, the terminal `inactivity_timeout` transition creates a standard `notifications` row that follows the normal browser -> email fallback path.

## 5. SMTP fallback and outbound email dispatcher (FR-10, D-54, REL-3, REL-4)

### 5.1 Browser-deadline escalator (maintenance leader, every 5 s)

```sql
-- Runs on maintenance leader in batches of 50
WITH due AS (
  SELECT n.id, n.run_id, n.user_id, u.email, u.status AS user_status,
         r.chat_id, r.question, r.status AS run_status, r.end_reason
  FROM notifications n
  JOIN users u ON u.id = n.user_id
  JOIN runs r  ON r.id = n.run_id
  WHERE n.status = 'pending_browser'
    AND n.browser_deadline_at <= now()
  ORDER BY n.browser_deadline_at
  LIMIT 50
  FOR UPDATE OF n SKIP LOCKED
)
-- For each due row where user_status = 'active' and email_verified_at IS NOT NULL:
--   1. INSERT INTO outbound_emails (id, user_id, kind='run_finished', to_address, subject, body_text, body_html, status='queued')
--   2. UPDATE notifications SET status='pending_email', email_id=$eid WHERE id=due.id
-- If user was disabled after run finished: mark notifications.status = 'skipped'.
```

### 5.2 Email worker loop (all workers, every 5 s)

Every worker runs an `EmailDispatcher` coroutine using `FOR UPDATE SKIP LOCKED` (no global constraint, so parallel claiming is safe) with a **60 s lease** (`lease_owner`, `lease_expires_at`):

1. **Reclaim stale leases:** Any `outbound_emails` row with `status = 'sending' AND lease_expires_at < now()` is treated as an interrupted send and moved to `retry_wait` (or `failed` if `attempts >= 5`).
2. **Claim batch (up to 10 rows):**
   ```sql
   UPDATE outbound_emails
   SET status = 'sending',
       lease_owner = $worker_id,
       lease_expires_at = now() + interval '60 seconds',
       attempts = attempts + 1
   WHERE id IN (
     SELECT id FROM outbound_emails
     WHERE status IN ('queued', 'retry_wait')
       AND next_attempt_at <= now()
     ORDER BY
       CASE kind WHEN 'verify_email' THEN 0 WHEN 'password_reset' THEN 0 WHEN 'operator_alert' THEN 1 ELSE 2 END,
       next_attempt_at
     LIMIT 10
     FOR UPDATE SKIP LOCKED
   )
   RETURNING *;
   ```
   Priority ordering ensures auth emails (verification, password reset) and operator alerts jump ahead of any backlog of run-completion emails.
3. **Send via `aiosmtplib`:**
   - Connect timeout **10 s**, total operation timeout **30 s** (REL-3, `concurrency-and-budgets.md` 10).
   - TLS: `STARTTLS` on port 587 (or implicit TLS on 465 via `SMTP_TLS_MODE=starttls|smtps|none`; `none` permitted only when `SMTP_HOST` is localhost/Mailpit in dev/test).
   - Deterministic `Message-ID`: `<email-{outbound_emails.id}@{SMTP_MESSAGE_ID_DOMAIN}>` so mail servers can deduplicate rare post-SMTP-accept crashes (`persistence-and-recovery.md` 5.1).
   - Headers: `Auto-Submitted: auto-generated`, `List-Unsubscribe` omitted (transactional, not marketing).
4. **Settle:**
   - **Success (2xx):** set `outbound_emails.status = 'sent'`, `sent_at = now()`, clear lease; if `kind IN ('verify_email', 'password_reset')`, overwrite `body_text = '[scrubbed]'`, `body_html = NULL` so live tokens are never retained in Postgres (`persistence-and-recovery.md` 3.8). If `kind = 'run_finished'`, update linked `notifications` row to `delivered_email`, `delivered_at = now()`, `attempts = outbound_emails.attempts`.
   - **Retryable failure** (connection error, timeout, SMTP 4xx, or transient auth/DNS error) and `attempts < 5`: set `status = 'retry_wait'`, `next_attempt_at = now() + BACKOFF[attempts - 1]`, store truncated `last_error` (max 500 chars, no credentials); update linked `notifications` row to `pending_retry`, `attempts`, `last_error`.
   - **Permanent failure** (SMTP 5xx recipient rejected, e.g. `550 5.1.1 User unknown`, or `attempts == 5`): set `outbound_emails.status = 'failed'`; update linked `notifications` row to `failed`, `last_error`.

### 5.3 Retry backoff schedule

| Attempt | Wait before attempt | Cumulative elapsed | `notifications.status` shown in UI |
|---|---|---|---|
| 1 | Immediate (at 30 s browser deadline) | ~30 s | `pending_email` / `sending` |
| 2 | +1 min | ~1.5 min | `pending_retry` ("Email retrying, attempt 2 of 5") |
| 3 | +5 min | ~6.5 min | `pending_retry` ("Email retrying, attempt 3 of 5") |
| 4 | +30 min | ~36.5 min | `pending_retry` ("Email retrying, attempt 4 of 5") |
| 5 | +2 h | ~2 h 36 m | `pending_retry` ("Email retrying, attempt 5 of 5") |
| (after 5th fail) | +6 h note: if 5th fails -> `failed` | — | `failed` ("Email delivery failed — your answer is saved here") |

*Note on backoff alignment:* `state-machine.md` 5 lists five intervals (`1m, 5m, 30m, 2h, 6h`) and `attempts = 5` as failed. With attempt 1 immediate and 4 retries after it (`1m, 5m, 30m, 2h`), 5 total attempts complete in ~2.6 hours; adding a 6th attempt at `+6h` would stretch to ~8.6 hours. Recommendation: keep **5 total attempts** (initial + 4 retries at `1m, 5m, 30m, 6h`) so transient multi-hour relay outages still recover while keeping the "attempt n of 5" UI copy exact (see Decisions needed 1).

## 6. Email catalogue and security rules (D-54, D-70, T13)

All emails are rendered from checked-in Jinja2 templates (autoescape enabled for HTML, plus plain-text twin) and link to `PUBLIC_BASE_URL` (HTTPS).

| `outbound_emails.kind` | Trigger | Contains user-supplied text? | Scrubbed after send? | Subject template |
|---|---|---|---|---|
| `verify_email` | `POST /v1/auth/register` (new email) or `POST /v1/auth/verify/resend` | **No** (T13 anti-spam) | Yes (`body_text`/`body_html`) | `"Verify your WikiWooWoo email address"` |
| `verify_email` (already registered notice) | `POST /v1/auth/register` (existing email, T12) | **No** | No (no token) | `"Someone tried to register with your WikiWooWoo email"` |
| `password_reset` | `POST /v1/auth/password-reset/request` | **No** (T13) | Yes | `"Reset your WikiWooWoo password"` |
| `password_reset` (post-confirm token notice, D-70) | `POST /v1/auth/password-reset/confirm` when user has active personal tokens | Token names only (owner's own) | No | `"Your WikiWooWoo password was changed — active API tokens"` |
| `run_finished` | Browser ACK deadline elapsed | Short plain-text question preview (max 140 chars) + 2-sentence answer summary (for `completed`/`completed_with_gaps`, max 500 chars) + deep link to `/chats/{chat_id}?run={run_id}` | No (or optional privacy mode; see Decisions needed 2) | `"[WikiWooWoo] Research finished: {question_short}"` (or `"...with gaps"`, `"...failed"`, `"...ended due to inactivity"`) |
| `operator_alert` | Global daily spend cap tripped (D-67), Wikimedia 403 block, invariant violation, email outbox stalled | None (metrics/IDs only) | No | `"[WikiWooWoo ALERT] {alert_name}"` |

**Direct-SMTP bypass for `EmailOutboxStalled`:** When the maintenance leader detects that `outbound_emails` itself is failing or backed up (`../07-deployment/observability-and-alerts.md` 6.1), it posts to `OPS_WEBHOOK_URL` first and attempts a single direct `aiosmtplib` send to `OPS_ALERT_EMAIL` without queueing behind the stalled outbox.

## 7. Local development and test delivery (D-12, D-05)

- Local `compose.dev.yaml` and Playwright E2E tests run **Mailpit** (`axllent/mailpit`) on SMTP port `1025` and HTTP UI/API port `8025` (`SMTP_TLS_MODE=none`).
- Backend integration tests and Playwright E2E tests assert email delivery by querying Mailpit's REST API (`GET http://mailpit:8025/api/v1/messages`), extracting verification/reset links, verifying `Message-ID`, and testing SMTP failure backoff by stopping Mailpit or pointing a test worker at a fault-injecting local SMTP stub (`../06-evals-tests/test-strategy.md`).

## 8. Metrics and observability (OBS-1, OBS-2, OPS-3)

- Structured logs on every send attempt carry `email_id`, `notification_id`, `run_id`, `user_id`, `kind`, `attempt`, `smtp_code`, `latency_ms` — never email bodies, tokens, or SMTP passwords (SEC-4).
- Prometheus counters/histograms (aligned with `../05-performance/load-and-observability.md` 3.4):
  - `wk_notifications_total{status="delivered_browser|delivered_email|failed|skipped"}`
  - `wk_emails_sent_total{kind, outcome="sent|retry|failed"}`
  - `wk_email_outbox_depth` (gauge of `queued` + `retry_wait`)
  - `wk_email_delivery_seconds` (histogram from `created_at` to `sent_at`)

---

## Open questions

1. Should `notifications.browser_deadline_at` (currently 30 s) be configurable per user or remain a single global operator setting (`BROWSER_ACK_SECONDS=30`)?
2. Should `outbound_emails` metadata rows (`status='sent'`, no body for auth emails) be pruned after e.g. 90 days, or kept indefinitely with run history?
3. When SMTP returns a hard permanent bounce (`550 User unknown`) for a user's verified email, should we flag the user's email in the UI so they notice delivery is broken?

## Decisions needed

1. **Exact SMTP retry schedule for 5 total attempts (reconciling `state-machine.md` 5's five backoff numbers `1m, 5m, 30m, 2h, 6h` with `attempts = 5`):**
   - (a) 5 total attempts: attempt 1 immediate (at 30 s deadline), then 4 retries at `+1m`, `+5m`, `+30m`, `+6h` (covers brief blips and a 6-hour relay outage; matches UI "attempt n of 5").
   - (b) 6 total attempts: attempt 1 immediate, then all 5 retries (`+1m`, `+5m`, `+30m`, `+2h`, `+6h`).
   - (c) 5 total attempts: attempt 1 immediate, then 4 retries at `+1m`, `+5m`, `+30m`, `+2h` (drops `+6h`).
   - **Recommendation: (a).** Keeps the 5-attempt cap and UI copy consistent while still surviving a multi-hour SMTP outage via the 6-hour final retry.

2. **Should `run_finished` fallback emails include the 2-sentence answer summary in the email body, or only the question preview + link back to the web app?**
   - (a) Question preview (<=140 chars) + 2-sentence answer summary + deep link (most useful to a user reading on mobile).
   - (b) Question preview + status + deep link only (minimizes research content sent over third-party SMTP / unencrypted email at rest).
   - **Recommendation: (a)** for standard usability, with an operator flag `EMAIL_INCLUDE_ANSWER_SUMMARY=true|false` (default `true`) so privacy-strict deployments can switch to (b) without code changes.

3. **Python SMTP client library:**
   - (a) `aiosmtplib` (pure asyncio, TLS/STARTTLS, clean timeouts, actively maintained).
   - (b) stdlib `smtplib` wrapped in `asyncio.to_thread`.
   - **Recommendation: (a).** Native async timeouts and connection handling without tying up worker threads during slow SMTP handshakes (`re-check at implementation` for latest `aiosmtplib` 3.x/4.x version).
