# Backend API contracts

Status: draft v0.1 (2026-12-21). Owner: backend (`docs/02-backend/`).

Requirements: FR-1, FR-4, FR-5, FR-6, FR-7, FR-8, FR-9, FR-11, FR-14, FR-16, FR-17, FR-18, FR-19, FR-21, NFR-1, NFR-2, NFR-3, NFR-4, REL-2, REL-4, SEC-1, SEC-2, SEC-5, MU-1, MU-2, OPS-3. Decisions: D-02, D-07, D-11, D-12, D-27, D-29, D-34, D-39, D-40, D-41, D-45, D-52, D-53, D-54, D-55, D-61, D-63, D-64, D-66, D-67, D-69, D-70.

Architecture inputs: `../01-architecture/overview.md`, `state-machine.md`, `persistence-and-recovery.md`, `multi-user-and-security.md`, `concurrency-and-budgets.md`, `adr/ADR-006-sse-run-events.md`, `adr/ADR-012-bearer-auth-and-fetch-sse.md`, `../11-research-map/data-and-pipeline.md` section 8, `../07-deployment/observability-and-alerts.md` section 5.1.

## 1. General conventions

### 1.1 Base URL, versioning, content types, and OpenAPI

- All public API endpoints live under `/v1/` on the same origin as the SPA (D-56). Health probes live at `/healthz` and `/readyz`.
- Request and response bodies use `application/json; charset=utf-8`, except SSE endpoints which return `text/event-stream; charset=utf-8`.
- Every Pydantic request model sets `ConfigDict(extra="forbid")` (SEC-2). Passing removed/disallowed fields such as `provider` or `model` (D-61) fails with `422 validation_error`.
- Every SSE event payload model is explicitly registered in FastAPI's OpenAPI `components.schemas` (via a schema registration hook on `app.openapi`) so `openapi-typescript` generates both REST and SSE types from `/openapi.json` (`../03-frontend/skills-and-tooling.md` section 2).
- IDs are UUIDv7 strings (`persistence-and-recovery.md` section 2); timestamps are UTC RFC 3339 strings (`2026-12-21T14:05:12.340Z`); money is formatted as decimal strings or floats with 6-decimal precision (`"0.042150"` in internal audits, float USD in UI display).
- **Ownership isolation (MU-1):** Accessing a chat, run, notification, token, or research map owned by another user always returns `404 not_found`—never `403`—to prevent ID existence oracles (`multi-user-and-security.md` section 5).

### 1.2 Authentication and scopes (SEC-1, D-54, D-69)

Every `/v1/*` endpoint except public auth routes (`/v1/auth/register`, `/v1/auth/verify`, `/v1/auth/login`, `/v1/auth/refresh`, `/v1/auth/password-reset/*`) and `/v1/_selftest/stream` requires `Authorization: Bearer <token>`.

| Credential | Format | Accepted on | Notes |
|---|---|---|---|
| Session access JWT | `eyJ...` (EdDSA or HS256, 10 min TTL, D-69) | All authenticated endpoints | Claims: `sub`, `sid`, `scp`, `iat`, `exp`, `jti`; verified against 30 s revocation cache (`multi-user-and-security.md` 3.2) |
| Personal API token | `wwt_<8-char prefix>_<32-byte base64url>` | Only endpoints matching its scopes (`runs:write`, `runs:read`, `stream`) | Rejected (`403 insufficient_scope`) on account/auth/token/settings endpoints |
| Refresh cookie | `wk_refresh` (`HttpOnly; Secure; SameSite=Strict; Path=/v1/auth`) | `POST /v1/auth/refresh`, `POST /v1/auth/logout` only | Must also include header `X-WK-CSRF: 1` and same-origin `Origin` |

`unverified` accounts (`users.status = 'unverified'`) may call `/v1/auth/*` and `GET /v1/me`, `GET /v1/chats`, `GET /v1/runs`, `GET /v1/stream`, but receive `403 email_unverified` on `POST /v1/runs`, `POST /v1/tokens`, and `POST /v1/research-map/insights` (D-55).

### 1.3 Standard error envelope and status codes

Every non-2xx response returns one consistent JSON envelope (`error_id` correlates with structured server logs, OBS-1; stack traces never appear, SEC-4):

```json
{
  "error": {
    "code": "daily_quota_exceeded",
    "message": "Daily research run limit (20) reached. Resets at 00:00 UTC.",
    "error_id": "err_019b41a2c3d4",
    "retry_after_seconds": 14320,
    "details": {}
  }
}
```

| HTTP | Error `code` values | When returned |
|---|---|---|
| `400` | `invalid_cursor`, `invalid_request`, `invalid_token` | Malformed pagination cursor, bad query param, invalid/expired verification or reset token |
| `401` | `unauthenticated`, `token_expired`, `token_revoked`, `invalid_credentials`, `session_reuse_detected` | Missing/invalid/expired JWT or personal token, failed login, rotated refresh cookie reuse |
| `403` | `email_unverified`, `account_disabled`, `insufficient_scope`, `csrf_check_failed` | Unverified user submitting a run, disabled account, personal token missing scope, missing `X-WK-CSRF: 1` |
| `404` | `not_found` | Missing resource or resource owned by another user (MU-1) |
| `409` | `request_id_conflict`, `chat_archived`, `already_finished`, `already_answered`, `run_expired`, `invalid_state`, `token_limit_reached` | Idempotency fingerprint mismatch, submit to archived chat (D-70), cancel on terminal run, conflicting clarification reply, expired clarification, >10 active personal tokens |
| `422` | `validation_error` | Pydantic validation failure (`details.fields: [{loc, msg, type}]`), including forbidden extra fields (`provider`, `model`) |
| `429` | `rate_limited`, `daily_quota_exceeded`, `too_many_streams` | Per-IP/per-user rate limit (SEC-5), daily run quota (D-55), >6 concurrent SSE streams per user |
| `503` | `service_capacity_reached`, `service_unavailable` | Global daily LLM spend cap hit (D-67; message includes `"paused until 00:00 UTC"`), or Postgres unavailable |

### 1.4 Rate-limit and caching headers (SEC-5)

Every rate-limited endpoint returns standard draft-style headers on both 2xx and 429 responses:

| Header | Meaning |
|---|---|
| `X-RateLimit-Limit` | Maximum requests allowed in the active window (e.g. `10` for submit/min) |
| `X-RateLimit-Remaining` | Remaining requests in the current window |
| `X-RateLimit-Reset` | Unix epoch seconds when the window resets |
| `Retry-After` | Integer seconds until retry is permitted (required on `429` and `503 service_capacity_reached`) |

### 1.5 Pagination

All list endpoints use opaque base64url cursor pagination (`?limit=20&cursor=...`, `limit` 1..100, default 20):

```json
{
  "items": [ ... ],
  "next_cursor": "eyJ0cyI6IjIwMjYtMTItMjFUMTA6MDA6MDBaIiwiaWQiOiIwMTliLi4uIn0",
  "has_more": true
}
```

---

## 2. Endpoint summary

```mermaid
flowchart LR
  subgraph Public["Public / Auth"]
    A1["/v1/auth/register, verify, resend"]
    A2["/v1/auth/login, refresh, logout"]
    A3["/v1/auth/password-reset/*"]
  end
  subgraph Account["Account & Tokens"]
    U1["GET/PATCH /v1/me"]
    U2["POST /v1/me/password"]
    U3["GET/POST/DELETE /v1/tokens"]
  end
  subgraph Research["Chats, Runs & Streams"]
    C1["GET/POST/PATCH /v1/chats"]
    R1["POST/GET /v1/runs"]
    R2["POST /v1/runs/{id}/clarification"]
    R3["POST /v1/runs/{id}/cancel"]
    S1["GET /v1/runs/{id}/events (SSE)"]
    S2["GET /v1/stream (SSE)"]
    N1["POST /v1/notifications/{id}/ack"]
  end
  subgraph Map["Research Map (FR-16)"]
    M1["GET /v1/research-map/graph"]
    M2["POST/GET /v1/research-map/insights"]
    M3["GET /v1/me/articles/{page_id}/citations"]
  end
  subgraph Ops["Health & Self-test"]
    H1["GET /healthz, /readyz"]
    H2["GET /v1/_selftest/stream"]
  end
```

---

## 3. Auth, profile, and personal tokens (D-54, SEC-1)

### 3.1 Auth routes

| Method & path | Auth | Request body | Success | Key errors |
|---|---|---|---|---|
| `POST /v1/auth/register` | Public | `{email, password, display_name?}` | `202 {"message": "If this email is eligible, a verification link has been sent."}` (identical for new & existing emails; anti-enumeration T12) | `422` (bad email, password <10 or >128 chars or breached), `429` (5/h per IP, 100/h global) |
| `POST /v1/auth/verify` | Public | `{token}` | `200 {access_token, expires_in: 600, user}` + `Set-Cookie: wk_refresh` | `400 invalid_token` (expired, unknown, or already used) |
| `POST /v1/auth/verify/resend` | Session | `{}` | `202 {"message": "Verification email sent."}` (no-op `200` if already verified) | `429` (3/h per user) |
| `POST /v1/auth/login` | Public | `{email, password}` | `200 {access_token, expires_in: 600, user}` + `Set-Cookie: wk_refresh` | `401 invalid_credentials` (constant-time dummy argon2id check for unknown email), `403 account_disabled`, `429` (10/15m per email, 30/15m per IP) |
| `POST /v1/auth/refresh` | Cookie + `X-WK-CSRF: 1` | empty | `200 {access_token, expires_in: 600, user}` + rotated `Set-Cookie: wk_refresh` | `401 token_expired` / `session_reuse_detected` (revokes whole family), `403 csrf_check_failed` |
| `POST /v1/auth/logout` | Cookie + `X-WK-CSRF: 1` | `{all_sessions?: false}` | `204` + cleared `wk_refresh` cookie | `403 csrf_check_failed` |
| `POST /v1/auth/password-reset/request` | Public | `{email}` | `202 {"message": "If an account exists, a reset link has been sent."}` (silently dropped above 3/h email, 10/h IP) | `422` |
| `POST /v1/auth/password-reset/confirm` | Public | `{token, new_password}` | `200 {"message": "Password updated. Please sign in."}` (revokes all sessions; keeps personal tokens and emails a list of them, D-70) | `400 invalid_token`, `422` |

### 3.2 User profile and settings

- **`GET /v1/me`** (Session): returns user profile, settings, daily run quota usage, and active service state.

```json
{
  "id": "019b4190-...",
  "email": "ada@example.com",
  "status": "active",
  "email_verified": true,
  "display_name": "Ada",
  "settings": {
    "default_mode": "detailed",
    "interactive_clarification": true,
    "desktop_notifications": "background_only",
    "theme": "system"
  },
  "quota": {
    "daily_runs_used": 6,
    "daily_runs_limit": 20,
    "resets_at": "2026-12-22T00:00:00Z"
  },
  "service": {
    "spend_capped": false,
    "resumes_at": null
  }
}
```

- **`PATCH /v1/me`** (Session): updates `display_name` (1..60 chars) and/or `settings` (`default_mode: "fast"|"detailed"`, `interactive_clarification: bool`, `desktop_notifications: "off"|"background_only"|"always"`, `theme: "system"|"light"|"dark"`). Returns `200` updated user object.
- **`POST /v1/me/password`** (Session): `{current_password, new_password}`. Verifies current password, updates hash, revokes all *other* sessions in `auth_sessions`, keeps current session and personal tokens. Returns `204`.

### 3.3 Personal API tokens (FR-1, D-54)

All require a **Session** JWT (personal tokens cannot manage tokens) and `email_verified = true` (`403 email_unverified` otherwise).

| Method & path | Request | Response | Notes |
|---|---|---|---|
| `GET /v1/tokens` | — | `200 {items: [{id, name, prefix, scopes, created_at, last_used_at, expires_at}]}` | Active (non-revoked, non-expired) tokens; secret never returned |
| `POST /v1/tokens` | `{name, scopes: ["runs:write"|"runs:read"|"stream"], expires_in_days: 30\|90\|365\|null}` (default 90) | `201 {id, name, prefix, scopes, created_at, expires_at, token: "wwt_3f9a1c2b_..."}` | Full `token` shown **once**. Max 10 active tokens (`409 token_limit_reached`) |
| `DELETE /v1/tokens/{token_id}` | — | `204` (or `404`) | Sets `revoked_at = now()`; takes effect within 30 s (`multi-user-and-security.md` 3.2) |

---

## 4. Chats (FR-17, D-29, D-70)

| Method & path | Scope / Auth | Request | Response | Notes |
|---|---|---|---|---|
| `POST /v1/chats` | Session or `runs:write` | `{title?: string}` (1..120 chars; default `"New research"`) | `201 ChatSummary` | Explicit chat creation; chats are also auto-created by `POST /v1/runs` when `chat_id` is omitted |
| `GET /v1/chats` | Session or `runs:read` | `?status=active\|archived\|all&limit=20&cursor=...` | `200 Paginated<ChatSummary>` | Ordered by `last_run_at DESC NULLS LAST, created_at DESC` |
| `GET /v1/chats/{chat_id}` | Session or `runs:read` | — | `200 ChatDetail` (metadata + ordered `runs: RunSummary[]`) | `404` if foreign or missing |
| `PATCH /v1/chats/{chat_id}` | Session or `runs:write` | `{title?: string, status?: "active"\|"archived"}` | `200 ChatSummary` | Archiving hides from default list and blocks new runs (`409 chat_archived`, D-70); existing runs finish normally |

`ChatSummary`: `{id, title, status, run_count, active_run_count, last_run_at, created_at, updated_at}`.

---

## 5. Runs (FR-1, FR-7, FR-8, FR-11, FR-14, FR-18, NFR-1..4)

### 5.1 Submit a run: `POST /v1/runs`

Requires Session or `runs:write` scope, and verified email (`403 email_unverified`).

**Request body:**

```json
{
  "request_id": "req-20261221-001",
  "question": "Compare the founding dates and headquarters of Apple Inc. and Microsoft.",
  "mode": "detailed",
  "interactive": true,
  "chat_id": "019b4190-..."
}
```

| Field | Required | Validation (SEC-2) |
|---|---|---|
| `request_id` | Yes | 1..128 chars matching `^[A-Za-z0-9._:-]+$` |
| `question` | Yes | 3..2,000 chars after trim; Unicode NFC; control chars and `\x00` stripped |
| `mode` | No (default: user's `settings.default_mode` or `"fast"`) | `"fast"` \| `"detailed"` (FR-18, D-27). Never changeable after submit. |
| `interactive` | No (default: `true` for session, `false` for personal token unless specified) | boolean (FR-7 vs FR-8) |
| `chat_id` | No | UUID of an `active` chat owned by caller; if omitted, a new chat is created atomically in the same transaction with title = first 80 chars of `question` |

Note: `provider` and `model` are **not** accepted (D-61). The server resolves and freezes `preset_id`, `models`, and `embedding_model` from operator config at submit time.

**Idempotency and race behavior (FR-1, NFR-2, `overview.md` 8.1):**
- Request fingerprint = `sha256(normalized_question, mode, interactive, effective_chat_id)` (when `chat_id` is omitted, fingerprint uses `chat_id = null` so retries without `chat_id` match the auto-created run).
- **New `(user_id, request_id)`:** `201 Created`, consumes 1 unit of daily run quota (`USER_DAILY_RUN_QUOTA`), emits `run.queued`, sends `pg_notify('wk_queue', '')`.
- **Existing `(user_id, request_id)` with matching fingerprint:** `200 OK` returning the existing run's current state; does **not** consume daily quota.
- **Existing `(user_id, request_id)` with different fingerprint:** `409 request_id_conflict`.

**Other error conditions on submit:**
- `403 email_unverified` (D-55)
- `409 chat_archived` when `chat_id` refers to an archived chat (D-70)
- `404 not_found` when `chat_id` does not exist or belongs to another user (MU-1)
- `429 rate_limited` (> `SUBMIT_PER_MIN`, default 10/min) or `429 daily_quota_exceeded` (D-55, `Retry-After` until 00:00 UTC)
- `503 service_capacity_reached` when `service_flags.spend_capped` is active (D-67, message `"Paused until 00:00 UTC"`, `Retry-After` until 00:00 UTC)

**Response (`201` / `200`):**

```json
{
  "run_id": "019b41a8-...",
  "request_id": "req-20261221-001",
  "chat_id": "019b4190-...",
  "chat_ordinal": 1,
  "status": "queued",
  "phase": null,
  "queued_reason": "new",
  "queue_position": 2,
  "queue_wait_reason": "global_cap",
  "mode": "detailed",
  "interactive": true,
  "created_at": "2026-12-21T14:05:12Z",
  "stream_url": "/v1/runs/019b41a8-.../events"
}
```

`queue_wait_reason`: `"global_cap"` | `"user_cap"` (when user already has 2 running runs; `queue_position` is `null`, `concurrency-and-budgets.md` 2.4) | `"spend_capped"` | `null` (if admitted immediately or not queued).

### 5.2 List runs: `GET /v1/runs`

Requires Session or `runs:read`. Query params: `?chat_id=&status=&limit=20&cursor=`. Returns `200 Paginated<RunSummary>` ordered by `created_at DESC` (or `chat_ordinal ASC` when `chat_id` is supplied).

### 5.3 Get run detail: `GET /v1/runs/{run_id}`

Requires Session or `runs:read`. Returns `200 RunDetail` (or `404`). Designed to render a complete run (in-flight or historical, FR-11) in one round trip and seed `last_event_seq` for SSE reconnect (`../03-frontend/stack.md` 5.2).

```json
{
  "run_id": "019b41a8-...",
  "request_id": "req-20261221-001",
  "chat_id": "019b4190-...",
  "chat_ordinal": 1,
  "question": "Compare the founding dates and headquarters of Apple Inc. and Microsoft.",
  "mode": "detailed",
  "preset_id": "detailed-p6-v1",
  "interactive": true,
  "status": "completed",
  "phase": null,
  "queued_reason": null,
  "end_reason": "answered",
  "queue_position": null,
  "created_at": "2026-12-21T14:05:12Z",
  "started_at": "2026-12-21T14:05:13Z",
  "finished_at": "2026-12-21T14:05:54Z",
  "active_ms": 41200,
  "budget": {
    "searches_used": 2, "searches_max": 3,
    "fetches_used": 2, "fetches_max": 3,
    "fetch_failures": 0, "fetch_failures_max": 3,
    "lookups_used": 0, "lookups_max": 3,
    "cost_usd": 0.0524, "cost_cap_usd": 0.50
  },
  "clarification": null,
  "sub_questions": [
    {"sq_id": "sq1", "text": "When and where was Apple Inc. founded, and where is it headquartered?", "coverage": "covered"},
    {"sq_id": "sq2", "text": "When and where was Microsoft founded, and where is it headquartered?", "coverage": "covered"}
  ],
  "articles": [
    {"page_id": 856, "title": "Apple Inc.", "url": "https://en.wikipedia.org/wiki/Apple_Inc.", "rev_id": 1392411556, "relations": ["added", "cited"]},
    {"page_id": 19001, "title": "Microsoft", "url": "https://en.wikipedia.org/wiki/Microsoft", "rev_id": 1392400100, "relations": ["reused", "cited"]}
  ],
  "answer": {
    "interpretation": null,
    "assumptions": [],
    "other_interpretations": [],
    "sections": [
      {
        "heading": "Founding and headquarters",
        "claims": [
          {"claim_no": 1, "sub_question_id": "sq1", "text": "Apple Inc. was founded on April 1, 1976, and is headquartered in Cupertino, California.", "material": true, "is_key": true, "support": "supported", "citation_nos": [1, 2]}
        ]
      }
    ],
    "citations": [
      {
        "citation_no": 1,
        "page_id": 856,
        "rev_id": 1392411556,
        "title": "Apple Inc.",
        "url": "https://en.wikipedia.org/wiki/Apple_Inc.#History",
        "permalink": "https://en.wikipedia.org/w/index.php?oldid=1392411556",
        "section_path": ["Apple Inc.", "History"],
        "passage_text": "Apple Computer Company was founded on April 1, 1976...",
        "evidence_label": "E1"
      }
    ],
    "gaps": [],
    "summary": "Apple Inc. was founded in 1976 and is based in Cupertino; Microsoft was founded in 1975 and is based in Redmond."
  },
  "notification": {
    "id": "019b41b2-...",
    "status": "delivered_browser",
    "attempts": 0,
    "delivered_at": "2026-12-21T14:05:55Z",
    "last_error": null
  },
  "error": null,
  "last_event_seq": 24,
  "events": [ /* RunEvent[], optional via ?include_events=true (default true) */ ]
}
```

### 5.4 Reply to clarification: `POST /v1/runs/{run_id}/clarification` (FR-7, D-53, D-66)

Requires Session or `runs:write`. Rate limit: 30/min per user.

**Request body** (exactly one of `option_id` or `free_text`):

```json
{"option_id": "o1"}
```
or
```json
{"free_text": "Apple Corps, the 1968 multimedia company founded by the Beatles"}
```

Validation (SEC-2): `option_id` must be in the run's offered `clarifications.options[]`; `free_text` must be 1..200 chars after trim (only allowed when the clarification offered a free-text option) with control chars stripped.

| Outcome | HTTP | Body |
|---|---|---|
| Accepted (first valid reply) | `202 Accepted` | `{run_id, status: "queued", queued_reason: "resume_clarification", queue_position}` (keeps original `queue_ts`, D-66) |
| Idempotent replay (same `option_id` / `free_text` already accepted) | `200 OK` | Current `{run_id, status, queued_reason}` |
| Different reply after already answered | `409 already_answered` | Error envelope |
| Clarification expired (`CLARIFICATION_TTL`, 3 h) | `409 run_expired` | Error envelope (`details.expired_at`, UI offers "Ask again") |
| Run not in `awaiting_clarification` (e.g. cancelled) | `409 invalid_state` | Error envelope |

Note: accepted even when `spend_capped` is active (the run re-queues and waits for midnight UTC reset, `concurrency-and-budgets.md` 6.2).

### 5.5 Cancel a run: `POST /v1/runs/{run_id}/cancel` (FR-14, D-70)

Requires Session or `runs:write`. Rate limit: 30/min per user. No request body required.

| Current run status | HTTP | Behaviour |
|---|---|---|
| `queued` or `awaiting_clarification` | `200 OK` | Immediately transitions to `cancelled / user_cancelled`, deletes checkpoint if paused, sets notification `skipped` (D-70), emits `run.cancelled`. Returns `{run_id, status: "cancelled", end_reason: "user_cancelled"}`. |
| `running` | `202 Accepted` | Sets `cancel_requested_at = now()`, sends `pg_notify('wk_cancel', run_id)`. Worker cancels task and transitions to `cancelled / user_cancelled`. Returns `{run_id, status: "cancelling"}`. |
| Already `cancelled` (`user_cancelled`) | `200 OK` | Idempotent return of `{run_id, status: "cancelled", end_reason: "user_cancelled"}`. |
| Any other terminal status (`completed`, `completed_with_gaps`, `failed`, `inactivity_timeout`) | `409 already_finished` | Error envelope with current `status` and `end_reason`. |

### 5.6 Acknowledge a notification: `POST /v1/notifications/{notification_id}/ack` (FR-9, REL-4)

Requires **Session** JWT (browser tab ACK; personal tokens are not browser notification receivers). Owned by caller (`404` otherwise).

- If `status = 'pending_browser'` or `'pending_email'` (email not yet claimed/sent): transitions to `delivered_browser`, sets `acked_at = now()`, `delivered_at = now()`.
- If already `delivered_browser`, `delivered_email`, `sending`, `pending_retry`, or `failed`: records `acked_at = coalesce(acked_at, now())` without overwriting email status (`state-machine.md` section 5).
- Always returns `200 OK`: `{id, run_id, status, acked_at, delivered_at}`.

---

## 6. Streaming endpoints (SSE) (FR-5, FR-9, FR-19, ADR-006, ADR-012, D-39, D-69)

Both streams require `Authorization: Bearer <token>` (Session JWT or personal token with `stream` scope). Max **6** concurrent streams per user across both endpoints (`429 too_many_streams`).

**Mandatory response headers (`overview.md` 7.5, D-64):**
```http
Content-Type: text/event-stream; charset=utf-8
Cache-Control: no-cache, no-transform
Connection: keep-alive
X-Accel-Buffering: no
```

**Wire protocol rules:**
- First frame emitted on connect: `retry: 3000\n\n`.
- Keep-alive comment every **15 s** while idle: `: keepalive\n\n`.
- Every 60 s the handler re-checks the in-memory revocation cache (`multi-user-and-security.md` 3.2); revoked sessions close immediately with `event: reauth`.
- At access-token expiry (`exp - 15 s` grace so clients refresh cleanly before 401), the server emits `event: reauth\ndata: {"reason":"token_expiring"}\n\n` and closes the response cleanly. Personal tokens (which don't expire every 10 min) rotate streams every 60 min with `event: reauth` to recycle connections cleanly.

### 6.1 Run event stream: `GET /v1/runs/{run_id}/events`

- **Replay (D-45, REL-2):** Reads header `Last-Event-ID` (integer `seq`, default `0`; rejects non-integer with `400`). Replays all rows from `run_events WHERE run_id = $1 AND seq > $last ORDER BY seq` first, then subscribes to the api Event Hub (`LISTEN wk_events` + 5 s poll fallback).
- If the run is already terminal when the client connects (after replay finishes), the server closes the stream immediately after emitting the final event (`run.finished`, `run.expired`, or `run.cancelled`).
- Each persisted event is emitted as:
  ```text
  id: 14
  event: article.added
  data: {"seq":14,"event_key":"fetch:856:added","type":"article.added","visibility":"headline","phase":"reading","headline":"Read \"Apple Inc.\"","created_at":"2026-12-21T14:05:21Z","payload":{...}}

  ```

#### Complete run event catalogue (`run_events` payloads)

Every persisted event shares the outer envelope `{seq, event_key, type, visibility: "headline"|"detail", phase, headline, created_at, payload}`. Payload max size: **16 KB** (never full article text; snippets <= 300 chars).

| `type` | `visibility` | `phase` | `event_key` pattern | `payload` schema |
|---|---|---|---|---|
| `run.queued` | `headline` | `null` | `run:queued:{attempt}` | `{queued_reason, queue_position, queue_wait_reason}` |
| `run.started` | `headline` | `starting` | `run:started` | `{mode, preset_id, models_summary: {stage: model_label}, budget_max: {searches:3, fetches:3, fetch_failures:3}}` |
| `run.resumed` | `headline` | `starting` | `run:resumed:{attempt}` | `{queued_reason, restarted_after_deploy: bool}` |
| `run.interrupted` | `detail` | `null` | `run:interrupted:{attempt}` | `{reason: "lease_expired"\|"worker_drain", attempt}` |
| `stage.started` | `headline` | `<phase>` | `stage:{phase}:{step}` | `{phase, round?}` (phases: `analyzing`, `decomposing`, `searching`, `reading`, `retrieving`, `writing`, `validating`, `judging`, `revising`, `finalizing`) |
| `analysis.completed` | `detail` | `analyzing` | `analysis:done` | `{ambiguous: bool, interpretations: [{option_id, label, description, page_id?}], lookups_used}` |
| `clarification.requested` | `headline` | `null` | `clarify:requested` | `{prompt, options: [{option_id, label, description, page_id?}], allow_free_text: bool, expires_at}` |
| `clarification.answered` | `headline` | `null` | `clarify:answered` | `{option_id?, label?, free_text?}` |
| `decomposition.completed` | `detail` | `decomposing` | `decompose:done` | `{sub_questions: [{sq_id, text}]}` |
| `wikipedia.waiting` | `headline` | `waiting_wikipedia` | `wiki:wait:{unit_key}` | `{op: "search"\|"fetch"\|"lookup", wait_ms}` |
| `wikipedia.fallback_used` | `detail` | `searching` | `wiki:fallback:{unit_key}` | `{provider: "tavily", wait_ms, query}` (D-63) |
| `search.completed` | `headline` | `searching` | `search:{unit_key}:done` | `{query, route: "action"\|"rest_fallback"\|"tavily", total_hits?, candidate_count, candidates: [{page_id?, title, url, description, is_disambiguation, in_collection: bool}], searches_used, searches_left}` |
| `search.failed` | `headline` | `searching` | `search:{unit_key}:failed` | `{query, reason, message, searches_used, searches_left}` |
| `article.waiting` | `detail` | `reading` | `article:{page_id}:wait` | `{page_id, title}` ("Another research run is reading this article") |
| `article.added` | `headline` | `reading` | `article:{page_id}:added` | `{page_id, rev_id, title, url, section_count, chunk_count, extraction_source: "parsoid"\|"textextracts", truncated: bool}` |
| `article.reused` | `headline` | `reading` | `article:{page_id}:reused` | `{page_id, rev_id, title, url, ingested_at}` (FR-12) |
| `article.truncated` | `detail` | `reading` | `article:{page_id}:truncated` | `{page_id, title, kept_chars, max_chars, kept_chunks}` |
| `fetch.skipped` | `detail` | `reading` | `fetch:{page_id}:skipped` | `{page_id, title, reason: "disambiguation"\|"not_found"\|"too_large"\|"wrong_namespace", message}` |
| `fetch.failed` | `headline` | `reading` | `fetch:{page_id}:failed` | `{page_id, title, reason, message, attempts, fetches_used, fetch_failures}` (NFR-4) |
| `retrieval.completed` | `detail` | `retrieving` | `retrieve:{step}:done` | `{query, strategy, passage_count, passages: [{label, page_id, title, section_path, snippet, score, reused_from_collection: bool}]}` |
| `research.decision` | `detail` | `searching` | `decide:{turn}` | `{turn, action: "search"\|"fetch"\|"retrieve"\|"finish", reason_text}` (plain text, never HTML, SEC-3) |
| `budget.updated` | `detail` | `<phase>` | `budget:{seq_key}` | `{searches_used, fetches_used, fetch_failures, lookups_used, cost_usd, cost_cap_usd}` |
| `model.fallback` | `detail` | `<phase>` | `fallback:{stage}:{call_key}` | `{stage, from_model, to_model, reason}` (D-68) |
| `validation.completed` | `detail` | `validating` | `validate:{round}:done` | `{valid_claims, dropped_claims, drift_warnings, retry_triggered: bool}` |
| `judge.completed` | `detail` | `judging` | `judge:{round}:done` | `{verdict: "pass"\|"revise", coverage: [{sq_id, status}], unsupported_claims, will_revise: bool}` |
| `answer.ready` | `headline` | `finalizing` | `answer:ready` | Full validated `answer` object (same shape as `RunDetail.answer`: `interpretation`, `assumptions`, `other_interpretations`, `sections`, `citations`, `gaps`, `summary`). Emitted only **after** citation validation (D-39). |
| `run.finished` | `headline` | `null` | `run:finished` | `{status: "completed"\|"completed_with_gaps"\|"failed", end_reason, notification_id, error?}` |
| `run.expired` | `headline` | `null` | `run:expired` | `{status: "cancelled", end_reason: "inactivity_timeout", notification_id, requested_at, expired_at}` (D-53) |
| `run.cancelled` | `headline` | `null` | `run:cancelled` | `{status: "cancelled", end_reason: "user_cancelled"\|"operator_cancelled", notification_id?}` |
| `reauth` (ephemeral, no `id:`) | — | — | not persisted | `{reason: "token_expiring"\|"session_revoked"\|"stream_recycle"}` |

### 6.2 User signal stream: `GET /v1/stream`

Non-replayed signal stream scoped to the authenticated `user_id` (`overview.md` 7.4). On connect the server emits a `hello` event immediately so the client reconciles any missed state over REST:

| `event` | `data` payload | Purpose |
|---|---|---|
| `hello` | `{server_time, active_runs: [{run_id, chat_id, status, phase, queue_position}], pending_notifications: [{id, run_id, chat_id, status, end_reason, question_preview}], service: {spend_capped, resumes_at}}` | Reconcile state on connect / reconnect |
| `run.status_changed` | `{run_id, chat_id, status, phase, end_reason?, headline}` | Update sidebar badges and chat list |
| `queue.position` | `{run_id, queue_position, queue_wait_reason}` | Non-persisted updates every 5 s while queued |
| `notification.due` | `{notification_id, run_id, chat_id, status, end_reason, title, body}` | Trigger browser toast + OS Notification + ACK on any open tab (D-70) |
| `clarification.reminder` | `{run_id, chat_id, expires_at, minutes_left}` | Browser-only reminder ~30 min before expiry (D-66); no ACK |
| `chat.updated` | `{chat_id, title, status, last_run_at}` | Keep chat list synchronized across tabs |
| `service.paused` | `{spend_capped: true, resumes_at, message: "Paused until 00:00 UTC"}` | Global daily spend cap tripped (D-67) |
| `service.resumed` | `{spend_capped: false}` | Global daily spend cap cleared |
| `map.progress` | `{map_id, scope, chat_id?, step, progress}` | Research Map insight job progress (`11-research-map/` 8) |
| `map.ready` | `{map_id, scope, chat_id?}` | Research Map insights ready |
| `map.failed` | `{map_id, scope, chat_id?, reason}` | Research Map insights failed |
| `reauth` | `{reason}` | Prompt silent refresh and reconnect |

---

## 7. Research map endpoints (FR-16, D-25, D-57)

Implemented in the Research Map phases (`../11-research-map/implementation-plan.md`); contracts pinned here so frontend and backend stay aligned. All require Session or `runs:read` (`POST /insights` requires Session or `runs:write` + verified email) and return `404` for foreign `chat_id` / `map_id` (MU-1).

| Method & path | Query / Body | Response | Notes |
|---|---|---|---|
| `GET /v1/research-map/graph` | `?scope=chat&chat_id=<uuid>` OR `?scope=all&include_archived=false&from=<iso>&to=<iso>` | `200 {nodes, edges, clusters, stats, truncated, watermark}` | Deterministic live build (no LLM); supports `If-None-Match` / `ETag` -> `304 Not Modified`. Archived chats allowed for `scope=chat`. |
| `POST /v1/research-map/insights` | `{scope: "chat"\|"all", chat_id?, include_archived?: false, force?: false}` | `200 ResearchMapInsights` (fresh cache hit) OR `202 {map_id, status: "queued"}` | `429 daily_quota_exceeded` (10/day), `429 rate_limited` (1 active/user), `503 service_capacity_reached` (global spend cap, D-67) |
| `GET /v1/research-map/insights` | `?scope=chat\|all&chat_id=` | `200 ResearchMapInsights` or `404` | Latest insights for scope (`{map_id, status, step, progress, insights, cluster_names, stale, generated_at}`) |
| `GET /v1/research-map/insights/{map_id}` | — | `200 ResearchMapInsights` or `404` | Poll specific generation job |
| `GET /v1/me/articles/{page_id}/citations` | `?chat_id=` (optional) | `200 {page_id, title, url, items: [{run_id, chat_id, question, citation_no, section_path, passage_text, permalink, cited_at}]}` | Caller's own cited passages for an article across runs (reads snapshots, survives 7-day purge D-52) |

---

## 8. Health, readiness, and proxy self-test (OPS-3, D-64)

| Method & path | Auth | Response | Notes |
|---|---|---|---|
| `GET /healthz` | Public | `200 {"status": "ok"}` | Event-loop liveness only (<10 ms); no DB or external calls |
| `GET /readyz` | Public | `200 {"status":"ready","db":"ok","schema":"ok","listen":"ok","spend_capped":false}` or `503` | Verifies Postgres `SELECT 1` (1 s timeout), `alembic_version >= expected_head`, and active Event Hub `LISTEN` connection. `spend_capped: true` still returns `200` (`../07-deployment/observability-and-alerts.md` 5.1) |
| `GET /v1/_selftest/stream` | HMAC (`X-WK-Selftest: <ts>.<hmac>` using `selftest_key`; `404` if missing/invalid) | `text/event-stream` emitting 3 ticks 250 ms apart + observed `X-Forwarded-For` / protocol | Called by api startup against `PUBLIC_BASE_URL` to detect proxy SSE buffering (D-64, `../07-deployment/reverse-proxy.md` 8) |

---

## Open questions

1. Should `GET /v1/runs/{run_id}` support a `since_seq` query parameter so a client falling back to 5 s REST polling (after `429 too_many_streams`) fetches only incremental events instead of the whole `events[]` array?
2. Should `GET /v1/runs/{run_id}` expose the frozen `models` map (e.g. `{"write": "Claude Sonnet 5.5"}`) to regular users, or keep `preset_id` opaque and show exact model names only in operator logs/Langfuse? (`overview.md` open question 3.)
3. Should `POST /v1/runs` support an explicit `Idempotency-Key` HTTP header as an alias for body `request_id` for external senders? FR-1 specifies `request_id` in the body; an alias is optional.

## Decisions needed

1. **Should `GET /v1/runs/{run_id}` include the full `events[]` list by default, or require `?include_events=true`?**
   - (a) Include `events[]` by default (`include_events=true`), with optional `?include_events=false` for lightweight polling and `?since_seq=<n>` for incremental polling fallback.
   - (b) Omit `events[]` by default and require a separate `GET /v1/runs/{run_id}/events?format=json` call.
   - **Recommendation: (a).** One round trip opens any historical or in-flight run cleanly and seeds `last_event_seq` for SSE reconnect without extra latency, while `?since_seq=` handles the `429 too_many_streams` polling fallback cleanly.

2. **How should personal API token default `interactive` mode behave when omitted on `POST /v1/runs`?**
   - (a) Default `interactive = false` for personal API tokens (external non-interactive senders, FR-8) and `interactive = user.settings.interactive_clarification` (default `true`) for browser sessions.
   - (b) Always default to `user.settings.interactive_clarification` regardless of credential type.
   - **Recommendation: (a).** External scripts rarely implement a clarification callback loop; defaulting personal tokens to non-interactive (while still allowing explicit `"interactive": true`) prevents silent 3-hour pauses on automated callers.

3. **Should `GET /v1/runs/{run_id}` expose model names from the frozen preset to end users?**
   - (a) Expose only `mode` (`fast`/`detailed`) and opaque `preset_id` to end users; keep stage-to-model details in operator logs and Langfuse (consistent with D-61 hiding provider selection).
   - (b) Expose a read-only `models_used` summary on completed runs for user transparency.
   - **Recommendation: (a)** for v1 (keeps the UI focused on quality/speed modes per D-61 and avoids user confusion when cross-provider fallbacks fire); revisit if users ask for model transparency.
