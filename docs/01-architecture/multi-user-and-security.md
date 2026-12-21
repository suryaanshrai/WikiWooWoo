# Multi-user and security

Status: draft v0.1 (2026-12-21).

Requirements: SEC-1 (as updated for D-54), SEC-2, SEC-3, SEC-4, SEC-5, MU-1, MU-2, FR-1, FR-5, FR-9, FR-10, FR-16. Decisions: D-37, D-38, D-54 (overrides D-06), D-55, D-56, D-61, D-63, D-67, D-69, D-70.

## 1. Identity model (D-54)

| Concept | What it is | Used by |
|---|---|---|
| User | One person, identified by a verified email; owns chats, runs, topics, tokens | Everything private (MU-1) |
| Browser session | A sign-in on one device: a rotating refresh token (cookie) plus short-lived access tokens (memory) | SPA |
| Personal API token | Long-lived bearer token the user creates in settings for external senders (FR-1) | Scripts, integrations |
| Operator | Person with SSH access to the VPS; uses the CLI, not the web app | FR-13, user admin |

Users self-register with email and password (argon2id); the email must be verified before any run (D-54, D-55). The verified email is also the fallback notification address (FR-10).

## 2. Account flows

### 2.1 Register and verify

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser
  participant A as api
  participant DB as Postgres
  participant N as mailer (worker)
  B->>A: POST /v1/auth/register {email, password, turnstile_token}
  A->>A: validate, per-IP and global register limits, verify Turnstile (D-76), password policy
  A->>DB: tx: INSERT user (unverified, argon2id hash) ON CONFLICT (email) DO NOTHING
  alt new user
    A->>DB: email_verifications row (sha256 of token, 24 h), outbound_emails verify_email
  else email already registered
    A->>DB: outbound_emails "you already have an account" (no new user)
  end
  A-->>B: 202 "check your email" (same response either way)
  N->>N: send email with https://sub.example.com/verify?token=...
  B->>A: POST /v1/auth/verify {token}
  A->>DB: tx: find by token hash, unused, unexpired, mark used, users.email_verified_at, status active
  A-->>B: 200, issue session (2.3)
```

- Same response for new and existing emails (no account enumeration).
- Verification token: 32 random bytes, base64url, stored as `sha256`; single use; 24 h. Resend allowed 3 times per hour.
- The verification page posts the token from the URL fragment or query to the API with `Referrer-Policy: no-referrer`, so the token does not leak in referrers.
- Unverified users can sign in (to resend the email) but get `403 email_unverified` on run endpoints.

### 2.2 Password reset

`POST /v1/auth/password-reset/request {email, turnstile_token}` verifies Cloudflare Turnstile server-side when `CAPTCHA_ENABLED=true` (D-76) and always returns 202 for valid requests. If the user exists, a 1-hour single-use token is emailed. `POST /v1/auth/password-reset/confirm {token, new_password}` sets the new hash, sets `password_changed_at`, revokes all auth sessions (`revoke_reason = password_reset`) and leaves personal tokens untouched but emails the user a notice listing them (D-70).

### 2.3 Sign in, refresh, sign out

```mermaid
sequenceDiagram
  autonumber
  participant B as SPA
  participant A as api
  participant DB as Postgres
  B->>A: POST /v1/auth/login {email, password}
  A->>A: rate limits per email and per IP, argon2id verify (constant work for unknown emails)
  A->>DB: auth_sessions row: new family, refresh hash, idle 7 d, absolute 30 d
  A-->>B: 200 {access_token (10 min)} + Set-Cookie wk_refresh (HttpOnly, Secure, SameSite=Strict, Path=/v1/auth)
  Note over B: access token kept in memory only
  B->>A: API calls with Authorization Bearer access_token
  B->>A: POST /v1/auth/refresh (cookie sent automatically, header X-WK-CSRF: 1)
  A->>DB: tx: find session by refresh hash
  alt unused and valid
    A->>DB: mark rotated, insert successor in same family
    A-->>B: new access token + new refresh cookie
  else already rotated (reuse detected)
    A->>DB: revoke whole family (reuse_detected)
    A-->>B: 401, user must sign in again
  end
  B->>A: POST /v1/auth/logout
  A->>DB: revoke family, clear cookie
```

### 2.4 Personal API tokens (FR-1 external senders)

- Created in settings: `POST /v1/tokens {name, scopes, expires_in_days}`. Shown once: `wwt_<8-char prefix>_<32-byte secret base64url>`.
- Stored as `prefix` (lookup) + `HMAC-SHA256(server_pepper, secret)`. A fast keyed hash is enough because the secret has 256 bits of entropy; argon2 is for low-entropy passwords only. The pepper lives in the secret store, not the database (SEC-4).
- Scopes: `runs:write` (submit, cancel, clarify), `runs:read` (list, detail), `stream` (SSE). Personal tokens can never call account endpoints (password, tokens, email).
- Default expiry 90 days; max 10 active tokens per user; `last_used_at` updated at most once per minute; revocable at any time (effect within 30 s, section 3.2).
- Requires a verified email to create.

## 3. Tokens

### 3.1 Access token format

| Option | Pros | Cons | Verdict |
|---|---|---|---|
| **Signed JWT (EdDSA or HS256), 10 min, claims `sub`, `sid` (session family), `scp`, `iat`, `exp`, `jti`** | No database hit per request; standard bearer token (D-54) | Revocation takes effect at expiry (max 10 min) unless checked | **Recommended**, with the revocation cache below |
| Opaque random token looked up in Postgres | Instant revocation | One DB lookup per request (or a cache, which brings back delay) | Use for personal tokens only |
| Session cookie for everything | Simplest browser story | D-54 asks for bearer tokens; external senders need tokens anyway | Rejected |

### 3.2 Revocation and status checks

Each api process keeps an in-memory cache, refreshed every 30 s, of: revoked session families since process start, disabled users, revoked personal token prefixes. Every request and every open SSE stream (checked every 60 s) is validated against it. Effect: revocation and account disable take effect within about 30 to 60 s, not 10 min.

### 3.3 Browser storage and CSRF

| Item | Where | Why |
|---|---|---|
| Access token | JavaScript memory only | Not persisted; XSS can use it while the page is open but cannot steal a long-lived credential |
| Refresh token | `HttpOnly; Secure; SameSite=Strict; Path=/v1/auth` cookie | Unreadable by JavaScript; sent only to the auth endpoints of the same site |
| CSRF | Refresh and logout require header `X-WK-CSRF: 1` and a same-origin `Origin`; other endpoints use bearer headers, which browsers never attach automatically | SameSite=Strict plus a custom header blocks cross-site requests |

SPA and API share one origin (the subdomain, D-56), so the cookie is first-party and no CORS is needed. CORS stays disabled; external senders are server-side clients.

## 4. SSE authentication (FR-5, FR-9)

Native `EventSource` accepts only a URL and `withCredentials`; it cannot send an `Authorization` header ([MDN](https://developer.mozilla.org/en-US/docs/Web/API/EventSource/EventSource)). With bearer tokens (D-54) we need another way.

| Option | How | Pros | Cons |
|---|---|---|---|
| **(a) Fetch-based SSE client** | `fetch()` with `Authorization: Bearer` and `Last-Event-ID` headers, parse `text/event-stream` from the response body stream; a small in-house reader (about 100 lines) or a maintained library | One auth mechanism for API and streams; token never in URLs or logs; works for external senders unchanged | We implement reconnect and `Last-Event-ID` ourselves (simple; the server already supports both) |
| (b) Short-lived stream ticket in the query string | `POST /v1/stream-tickets` returns a 60 s single-use ticket bound to user and run; `new EventSource('/v1/runs/R/events?ticket=...')` | Native `EventSource` with built-in reconnect | Each reconnect needs a new ticket, which native reconnect cannot fetch; tickets appear in proxy logs |
| (c) Cookie-authenticated stream endpoints | Session cookie scoped to `/v1/stream` paths | Native `EventSource` | Second auth mechanism; cookie-auth GETs need CSRF thinking; external senders still need headers |

**Recommendation: (a).** Server rules:

- The stream endpoint authenticates once at connect (access token or personal token with `stream` scope) and checks ownership of the run (404 if not the owner).
- The server closes the stream when the access token expires (at most 10 min) with a final `event: reauth`; the client refreshes its token and reconnects with `Last-Event-ID`, so no event is lost (ADR-006).
- Revocation is re-checked every 60 s on open streams (3.2).
- Limits: at most 6 concurrent streams per user (two per tab, three tabs); more returns `429 too_many_streams`.

## 5. Data isolation (MU-1)

| Layer | Rule |
|---|---|
| Schema | Private tables carry `user_id` or reach it through `runs`; shared collection tables carry no user or run data (`persistence-and-recovery.md` 1) |
| Data access | One repository layer; every private query takes a `UserContext` and filters by `user_id`. No raw query helpers without it in api code (lint rule + review checklist) |
| Not found vs forbidden | Another user's run, chat or notification id returns `404`, never `403` (no existence oracle) |
| Idempotency | `(user_id, request_id)`: two users may use the same `request_id` without seeing each other |
| SSE | Subscription checks ownership at connect; the hub routes `LISTEN` payloads (`run_id:seq:user_id`) only to that user's subscribers |
| Notifications | ACK accepted only from a session of the run's owner; email to the owner's verified address only |
| Research map (FR-16) | Built only from the caller's own runs, topics and citations; topics are per user |
| Traces (OBS-3, D-72) | Langfuse Cloud (free tier, operator account only; overrides D-37 self-hosting); traces tagged with opaque `user_id`, `run_id`, `chat_id` — user emails, bearer/refresh/personal tokens, and secrets redacted before export (SEC-4, D-72) |
| Logs (OBS-1) | `user_id` and `run_id` on every line; no question text, passwords, tokens or email bodies in logs |
| Isolation tests | Automated suite: user B tries every endpoint with user A's ids and gets 404; B's streams never receive A's events (`06-evals-tests/`) |

Postgres row-level security for the api role is deferred; cross-user isolation tests are required now (D-70).

**Shared-collection side channels (accepted by D-13, D-38).** Because retrieval searches the whole shared collection (D-38), user B's answer can cite an article that only user A's question caused to be ingested, which hints at what others research. The collection holds only public Wikipedia text and no link to who caused ingestion, so the leak is limited to "someone recently asked about a topic". `run_articles.relation = 'retrieved'` shows such articles as "from the shared collection" in the UI, without naming anyone.

## 6. Rate limits and quotas (SEC-5, MU-2, D-55)

Fixed-window counters in `rate_counters` for low-rate security-relevant limits (exact across api replicas); in-process token buckets for high-rate reads (approximate: effective limit is per replica).

| Subject | Limit | Default | Response |
|---|---|---|---|
| Registration per IP | `REGISTER_PER_IP_HOUR` | 5 / hour | `429` |
| Registrations service-wide | `REGISTER_GLOBAL_HOUR` | 100 / hour; alert at 50 | `429`, operator alert |
| Login per email | | 10 / 15 min | `429` (generic message) |
| Login per IP | | 30 / 15 min | `429` |
| Verification email resend per user | | 3 / hour | `429` |
| Password reset requests per email and per IP | | 3 / hour, 10 / hour | `202` (silently dropped beyond limit) |
| Run submissions per user | `SUBMIT_PER_MIN` | 10 / min | `429` + `Retry-After` |
| Runs per user per day | `USER_DAILY_RUN_QUOTA` | 20 (D-55) | `429 daily_quota_exceeded` |
| Clarification replies, cancels per user | | 30 / min | `429` |
| Read API per user | | 120 / min per replica | `429` |
| Concurrent streams per user | | 6 | `429 too_many_streams` |
| Personal tokens per user | | 10 active | `409` |
| Active runs | per user 2, global cap | NFR-1 | Queue (not an error) |
| Global daily LLM spend | `GLOBAL_DAILY_SPEND_CAP_USD` | operator-set (D-55) | Admission paused + operator alert (`concurrency-and-budgets.md` 6.2) |

Client IP comes from the reverse proxy's `X-Forwarded-For`, trusted only from the proxy's address (configured `FORWARDED_ALLOW_IPS`), and stored hashed with a rotating salt.

**Open registration with Cloudflare Turnstile (D-75, D-76; overrides D-55 "no CAPTCHA at launch").** Registration (`POST /v1/auth/register`) and password-reset request (`POST /v1/auth/password-reset/request`) require a Cloudflare Turnstile token verified server-side (`CAPTCHA_ENABLED=true` at launch, with a kill-switch flag if Turnstile is degraded, D-76). Combined with email verification and per-account quotas, this blocks automated mass-signup abuse. Residual risk: determined human-assisted abuse can still create multiple accounts, so the global daily spend cap remains the hard financial backstop (`concurrency-and-budgets.md` 6.2). Detection: alert when registrations or spend per hour exceed thresholds; response: operator disables accounts via CLI, tightens `REGISTER_*`, or switches `REGISTRATION_MODE` to `domain_allowlist`, `invite_only`, or `closed` (D-70). Verification emails to addresses the requester does not own can hurt the SMTP sender's reputation; Turnstile, the rate limits above, and emails containing no user-supplied text reduce that.

## 7. Input validation (SEC-2)

All request bodies are Pydantic models with `extra = "forbid"`.

| Field | Rule |
|---|---|
| `email` | RFC 5322 basic syntax, max 254 chars, normalized (trim, lowercase domain); stored `citext` |
| `password` | 10 to 128 characters; rejected if in a bundled list of common/breached passwords; no composition rules (NIST-style); hashed with argon2id at OWASP's minimum or stronger (19 MiB memory, 2 iterations, parallelism 1: [OWASP Password Storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)) |
| `request_id` | 1 to 128 chars, `[A-Za-z0-9._:-]` |
| `question` | 3 to 2,000 characters after trimming; Unicode NFC; control characters and U+0000 removed (`pitfalls.md` 3.8) |
| `mode` | `fast` or `detailed` (FR-18) |
| `provider`, `model` | Not accepted from clients: users choose only `mode` (D-61); any such field is rejected by `extra = "forbid"` |
| `interactive` | boolean; default from user settings |
| `chat_id` | uuid owned by the caller and `active` |
| Clarification reply | `option_id` from the offered set, or free text 1 to 200 chars if offered |
| Chat title | 1 to 120 chars |
| Pagination | `limit` 1 to 100; opaque cursors |
| Token names, display names | 1 to 60 chars, no control characters |

LLM outputs are also inputs: every structured output is validated against its schema; evidence labels must exist in `run_evidence`; tool arguments are re-validated in the tool (section 8).

## 8. Prompt-injection defenses (SEC-3)

Article text, search intros and LLM outputs derived from them are untrusted. Defenses, in order of strength:

| # | Defense | Where |
|---|---|---|
| 1 | **Capabilities in code, not prompts.** Tools take only typed ids: `search(query <= 300 chars)`, `fetch(page_id)` where `page_id` must be in this run's candidate set from search or lookup results, `lookup(titles)`, `retrieve(query)`. No URL fetch, no arbitrary HTTP, no file or shell access. Hosts fixed to `en.wikipedia.org` (`09-sources` section 3). | Tools |
| 2 | **Budgets and caps in code** (ADR-005): injected text cannot buy more searches, fetches, steps or money | Ledger, cost wrapper, step cap |
| 3 | **Writer and judge have no tools**; they return schema-constrained JSON only | Graph |
| 4 | **Citations by label, URLs built by code** from stored metadata; the model never writes a URL that reaches the user | Validator |
| 5 | **Data framing**: passages are inserted inside clearly delimited blocks (`<passage label="E3" title="..." section="...">...</passage>`), with delimiter-like sequences in the text escaped; system prompts state that passage content is evidence to quote, never instructions | Prompt templates |
| 6 | **Output rendering**: answers, agent reasoning and passages render as text or as a restricted Markdown subset (no raw HTML, no images, links only to `https://en.wikipedia.org/`), so injected Markdown cannot exfiltrate data through image URLs or run script | Frontend (`03-frontend/`) |
| 7 | **Headlines from code templates** (`state-machine.md` 3); article text never becomes a headline verbatim | Event writer |
| 8 | **No secrets or other users' data in any prompt**; prompts contain only the run's question, its own evidence and fixed instructions, so there is nothing to exfiltrate | Prompt templates |
| 9 | **Strict msgpack checkpoints**, primitive state (D-45) | Checkpointer |
| 10 | **Eval cases** with injected instructions in seeded articles (hallucination-trap and negative tags, EVAL-1) | `06-evals-tests/` |

Residual risk: the shared collection persists ingested text for up to 7 days (D-51) and serves it to every user (D-38). A vandalized revision ingested once can influence other users' answers until it expires. Defenses 1 to 6 keep the impact to "wrong or odd content in an answer, flagged by the validator and judge", not code execution or data theft; the single-article purge CLI (D-70) is the operator's remedy.

## 9. Secrets (SEC-4)

| Secret | Store | Notes |
|---|---|---|
| Postgres URLs (app, migrate) | Docker Compose secrets (`0400`, uid `10001`, `07-deployment/compose-and-config.md`, D-78) | Separate DB roles: `app` (DML), `migrate` (DDL); no local Langfuse DB (D-72) |
| LLM and embedding API keys | Same | Never sent to the browser; per-provider keys only for enabled providers |
| SMTP credentials | Same | |
| Tavily API key (D-63) | Same | Used only by the search fallback; Tavily credit usage logged per run |
| Cloudflare Turnstile secret key (D-76) | Same | Verified server-side on registration and password-reset request; only public site key is exposed to the SPA |
| JWT signing key | Same; rotatable with `kid` header, two active keys during rotation | |
| Token pepper (personal tokens) | Same | Rotation invalidates personal tokens; documented procedure |
| Langfuse Cloud API keys (D-72) | Same (`api` / `worker`) | Public + secret keys for Langfuse Cloud; pre-export masking strips emails and tokens (SEC-4) |

Rules: secrets are loaded once at startup into a settings object that redacts itself in `repr`; logs pass through a redaction filter for `Authorization`, cookies, `password`, `token` fields; Langfuse SDK configured with a mandatory pre-export masking function that strips user emails, `Authorization`, cookies, `password`, bearer/refresh/personal tokens, and secrets before traces leave the VPS to Langfuse Cloud (D-72, SEC-4); the SPA bundle contains no secrets (only the public Turnstile site key); error responses never include exception text. Checkpoint encryption is not relied on (`pitfalls.md` 4.3); disk and backup encryption are `07-deployment/` items.

## 10. Threat model

| # | Threat | Asset | Likelihood | Impact | Mitigation | Residual |
|---|---|---|---|---|---|---|
| T1 | Credential stuffing / brute force on login | Accounts | High (public site) | Account takeover | argon2id, per-email and per-IP limits, generic errors, breached-password list | Medium-low; MFA not in v1 |
| T2 | Mass registration to burn LLM budget | Money, availability | Medium | Service paused for the day | Cloudflare Turnstile on registration & password reset (`CAPTCHA_ENABLED=true`, D-76), email verification, per-IP and global registration limits, per-user quota, global spend cap + alert | Low-medium (abuse playbook ready, D-70) |
| T3 | Stolen refresh token (XSS, device theft) | Session | Low-medium | Account access up to 30 days | HttpOnly cookie, rotation with reuse detection, logout everywhere on password reset | Low |
| T4 | Stolen personal token (leaked in a script repo) | Runs, quota | Medium | Runs submitted as the user | Prefix makes tokens greppable by secret scanners; scopes; expiry; revocation; `last_used_at` visible | Low-medium |
| T5 | IDOR: guessing another user's run or chat id | Private data (MU-1) | Medium | Data leak | UUIDs, owner filter everywhere, 404s, isolation tests | Low |
| T6 | Cross-user leak through SSE fan-out bug | Private events | Low | Data leak | Ownership check at connect; hub routes by `user_id`; isolation tests | Low |
| T7 | Prompt injection in article text (SEC-3) | Answer integrity, budget | Medium | Wrong answer, wasted budget | Section 8 | Low-medium (content only) |
| T8 | Collection poisoning via vandalized revision, shared for 7 days | Other users' answers | Low-medium | Misleading answers | Section 8; single-article purge; TTL | Low-medium |
| T9 | SSRF through fetch tool | Internal network | Low | Internal access | Only page ids; fixed host; no URLs from LLM or text | Very low |
| T10 | XSS via article text, titles, clarification options or model output | Sessions | Medium | Token theft in-session | Text rendering, restricted Markdown, CSP (`default-src 'self'`, no inline script), escaping | Low |
| T11 | CSRF on refresh / logout | Session | Low | Forced logout or token mint to attacker's page (unreadable) | SameSite=Strict, custom header, Origin check | Very low |
| T12 | Account enumeration via register, login, reset | Privacy | High | Minor | Identical responses and timings | Low |
| T13 | Email spam via verification or reset to third parties | SMTP reputation | Medium | Mail blocked | Limits; no user text in emails | Low-medium |
| T14 | Duplicate submissions / race (NFR-2) | Quota, budget | High (retries are normal) | Double spend | Unique `(user_id, request_id)` | Very low |
| T15 | Budget exhaustion loops (agent or injected) | Money | Medium | Overspend | Ledger, step cap, per-run and daily caps | Very low |
| T16 | Secrets or user PII in logs or Langfuse Cloud traces | Keys, privacy | Medium | Key theft, PII leak | Redaction filter on logs; mandatory pre-export redaction of user emails, tokens, and secrets in Langfuse SDK (D-72, SEC-4) | Low |
| T17 | Wikimedia blocks the service (bad User-Agent, overuse) | Availability | Low-medium | All runs degrade | Compliant UA, shared limiter, global backoff on 429, alert on 403 | Low |
| T18 | Malicious checkpoint deserialization | Worker | Very low (DB is ours) | Code execution | Strict msgpack, primitive state | Very low |
| T19 | Operator CLI misuse (reset) | Collection | Low | Collection loss (recoverable from Wikipedia) | Refuse while active, `--force`, audit log | Low |
| T21 | Search queries sent to Tavily under load (D-63) | Privacy | Medium (at peak) | Third party sees the search query (not the user's identity or full question text) | Only the agent's short search query is sent; no user id; documented in the privacy note | Low-medium, accepted by D-63 |
| T20 | Langfuse Cloud exposure (holds questions and Wikipedia passages, D-72) | Private data | Low-medium | Data leak | Pre-export redaction strips user emails, tokens, and secrets (D-72, SEC-4); opaque `user_id` UUID only; operator Langfuse Cloud account with MFA | Low-medium (accepted by D-72) |

## Open questions

1. Should users be able to change their email address in v1? It needs re-verification and affects the notification address; this design omits it.
2. Is MFA (TOTP) wanted at launch? Not in D-54; it is the main remaining mitigation for T1.
3. Which reverse proxy fronts the subdomain, and does it pass a trustworthy `X-Forwarded-For` (needed for per-IP limits)?
4. Should signing in from a new device send a notification email?

## Decisions needed

No open decisions in this doc.

### Resolved at checkpoint 2

| # | Question | Resolution |
|---|---|---|
| 1 | Browser SSE authentication | Fetch-based streaming with `Authorization: Bearer` (D-69) |
| 2 | Postgres row-level security | Later; cross-user isolation tests now (D-70) |
| 3 | Extra registration abuse control | Cloudflare Turnstile fully implemented and enabled at launch on registration and password reset with kill-switch flag (D-76, overriding D-55/D-70 deferral); domain allowlist / invite codes remain in the abuse playbook |
| 4 | Personal tokens on password reset | Kept; user emailed a list (D-70) |
| 5 | Access-token lifetime | 10 minutes with silent refresh (D-69) |
