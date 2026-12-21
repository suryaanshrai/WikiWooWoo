# Rollout checklist, abuse playbook, and rollback plan

Status: draft v0.1 (2026-12-21). Owner: wave 3, deployment and operations.

Requirements: OPS-1, OPS-2, OPS-3, SEC-1..5, REL-1..5, MU-1, MU-2, FR-1..21, NFR-1..4, EVAL-1..3. Decisions: D-04, D-05, D-26, D-37, D-40, D-41, D-44, D-45, D-51..D-78.

Inputs: `topology.md`, `compose-and-config.md`, `reverse-proxy.md`, `database-ops.md`, `observability-and-alerts.md`, `../01-architecture/multi-user-and-security.md` 6 & 10, `../05-performance/cost-guardrails.md`, `../05-performance/load-and-observability.md`, `../06-evals-tests/improvement-loop.md` 6.

## 1. Launch phases

```mermaid
flowchart LR
  P0["Phase 0: Infra prep<br/>Postgres, DNS, TLS,<br/>SMTP, Turnstile, secrets,<br/>Langfuse Cloud"] --> P1["Phase 1: Operator smoke<br/>REGISTRATION_MODE=closed;<br/>smoke evals, stream self-test,<br/>Turnstile verify, restore drill"]
  P1 --> P2["Phase 2: Public launch (D-75)<br/>cap 10 (D-74), REGISTRATION_MODE=open,<br/>CAPTCHA_ENABLED=true (D-76),<br/>CSP enforcing, 72h watch"]
  P2 --> P3["Phase 3: Cap 50 gate (D-74)<br/>M6 load test on real box,<br/>provider tiers, PG max_connections >= 200,<br/>VPS upgrade if M6 saturates"]
```

Rollout goes directly from Phase 1 operator smoke to Phase 2 `REGISTRATION_MODE=open` with no invite-only beta (D-75). Do not open public self-registration until **every** gate in section 2 passes in Phase 1.

## 2. Day-one pre-launch checklist

### 2.1 DNS, reverse proxy, and TLS (D-56, D-64, SEC-1)

- [ ] **DNS records:** `A` (and `AAAA` if IPv6 is enabled on the VPS) for `research.example.com` point to the VPS IP; verified from outside (`dig +short research.example.com`).
- [ ] **TLS certificate:** Public Let's Encrypt (or parent wildcard) certificate issued for `research.example.com`; HTTP `:80` redirects `301` to HTTPS `:443`; automated renewal timer verified (`systemctl list-timers` / Caddy / Traefik).
- [ ] **HTTP/2 enabled:** `curl -sI --http2 https://research.example.com/healthz` negotiates `HTTP/2 200` (`reverse-proxy.md` P2).
- [ ] **SSE streaming proxy config applied:** Matching snippet from `reverse-proxy.md` sections 2–4 deployed (`proxy_buffering off`, no gzip/zstd on `/v1/stream`, `/v1/runs/*/events`, `/v1/_selftest/stream`, read timeout `300s`, upstream keepalive `60s` < uvicorn `75s`, `client_max_body_size 256k`).
- [ ] **Real client IP forwarding:** Proxy overwrites `X-Forwarded-For` with `$remote_addr` (or trusted CDN header); `FORWARDED_ALLOW_IPS` in `config/app.env` matches `172.30.0.1` or the proxy Docker subnet (`reverse-proxy.md` 5).
- [ ] **No internal ports exposed publicly:** External port scan from an outside host confirms **only** `80`, `443`, and `22` are reachable. Confirm `5432` (Postgres), `8080` (`api`), and `9090`/`9091` (`/metrics`) are unreachable externally (`topology.md` 5; no local Langfuse port 3000 under D-72).
- [ ] **Security headers & CSP:** Inspect response headers on `/` and `/v1/runs`: `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `Referrer-Policy` (`no-referrer` on `/verify` and `/reset`), `Cross-Origin-Opener-Policy: same-origin`, `Cache-Control: no-store` on `/v1/*`. Run Phase 1 with `Content-Security-Policy-Report-Only`, confirm zero SPA violations in browser DevTools, then switch to enforcing `Content-Security-Policy` before Phase 2 (`reverse-proxy.md` 7).

### 2.2 Host Postgres and migrations (D-04, D-44, D-45, D-62)

- [ ] **Extensions installed:** PostgreSQL 15+ (16+ recommended), `pgvector` (0.8+ / 1.0) and `citext` enabled in database `wikiwoowoo` (`database-ops.md` 1).
- [ ] **Roles & connection limits:** `wk_migrate` (limit 4), `wk_app` (limit 48 at cap 10), `wk_backup` (limit 2) created with `scram-sha-256` passwords and `ALTER DEFAULT PRIVILEGES`; `pg_hba.conf` allows only `172.30.0.0/24` (`database-ops.md` 2).
- [ ] **Cluster tuning applied:** `max_connections >= max(150, 70 + existing_site_conns)`, `maintenance_work_mem >= 512MB`, `shared_buffers` tuned, Postgres restarted cleanly in a maintenance window, and **existing site verified healthy** (`database-ops.md` 3).
- [ ] **Migrations green:** `docker compose run --rm migrate` runs `alembic upgrade head` + `PostgresSaver.setup()` with exit 0; `wiki_limiter` (1 row) and `wiki_permits` (3 rows) present; `chunks.embedding` column type is `halfvec(1536)` matching `EMBEDDING_MODEL` (D-62, D-78).

### 2.3 Secrets and external provider accounts (SEC-4, D-55, D-61, D-63, D-68, D-72, D-76)

- [ ] **Secret files hardened:** `/opt/wikiwoowoo/secrets/` (`0700`) contains all required secret files (`0400`, owned by uid `10001`): `db_app_url`, `db_migrate_url`, `jwt_signing_key`, `token_pepper`, `anthropic_api_key`, `gemini_api_key`, `openai_api_key`, `tavily_api_key`, `smtp_password`, `langfuse_public_key`, `langfuse_secret_key`, `turnstile_secret_key` (D-76), `selftest_key`.
- [ ] **Offline copy:** All secrets and `RESTIC_PASSWORD` backed up in the operator's password manager—zero secrets in git, Docker image layers, or `config/app.env` (no local `/opt/langfuse/.env` under D-72).
- [ ] **Cloudflare Turnstile configured (D-76):** Turnstile widget created for `research.example.com`; `CAPTCHA_ENABLED=true` and `TURNSTILE_SITE_KEY` set in `config/app.env`; `secrets/turnstile_secret_key` mounted; server-side `siteverify` verified on registration and password-reset request (and kill switch `CAPTCHA_ENABLED=false` tested in Phase 1).
- [ ] **Provider-side hard spend limits:** Each LLM API key (Anthropic, Google, OpenAI) is scoped to a dedicated project/workspace with an account-level monthly spend cap configured in the provider console (`compose-and-config.md` 3.1, `cost-guardrails.md` 1).
- [ ] **Tavily cap set:** `TAVILY_DAILY_CREDIT_CAP` configured in `config/app.env` matching the chosen Tavily plan (`cost-guardrails.md` 4.2); `search_depth="basic"` enforced.
- [ ] **Wikimedia User-Agent compliant:** `WIKIMEDIA_USER_AGENT` set to `WikiWooWoo/<version> (https://research.example.com; <ops-email>)` per Wikimedia User-Agent policy (D-50, T17).
- [ ] **Presets & pricing validated:** `config/model-presets.yaml` (fast + detailed presets + cross-provider fallback chains, D-61, D-68) and `pricing.yaml` (`cost-guardrails.md` 5.3) pass startup check (`ANSWER_RESERVE_USD < 50%` of `RUN_COST_CAP_USD`).

### 2.4 Email deliverability: SPF, DKIM, DMARC, and SMTP (FR-10, D-54)

Use a dedicated transactional SMTP provider (e.g., Postmark, Resend, AWS SES, Mailgun, or Brevo) sending from a subdomain such as `noreply@mail.research.example.com` so bounces or spam reports cannot damage the parent domain's reputation.

- [ ] **SPF record (`TXT`) published** on the sending domain authorizing only the SMTP provider (e.g., `v=spf1 include:<provider-spf> ~all` or `-all`).
- [ ] **DKIM records (`CNAME`/`TXT`) published** (2048-bit key) and verified green in the SMTP provider console.
- [ ] **DMARC record (`TXT`) published** at `_dmarc.mail.research.example.com` (and parent if absent): `v=DMARC1; p=quarantine; rua=mailto:<dmarc-reports-email>` (or `p=none` for the first 7 days to inspect aggregate reports, then `p=quarantine`).
- [ ] **Inbox placement verified:** Send real verification, password-reset, and run-finished fallback emails via `wikiwoowoo` to test accounts on Gmail and Outlook/Fastmail; inspect raw message headers and confirm `SPF: PASS`, `DKIM: PASS`, `DMARC: PASS`, no spam-folder placement, and valid `https://research.example.com/...` links.
- [ ] **Email body scrubbing verified:** Confirm sent `verify_email` and `password_reset` rows in `outbound_emails` have their token-bearing `body_text` scrubbed after send (`persistence-and-recovery.md` 3.8).

### 2.5 Rate limits, quotas, and spend caps (SEC-5, MU-2, D-41, D-55, D-67)

- [ ] **Concurrency & run limits:** `GLOBAL_MAX_ACTIVE_RUNS=2` (D-84), `PER_USER_MAX_ACTIVE_RUNS=2`, `RUN_COST_CAP_USD=0.50`, `USER_DAILY_RUN_QUOTA=20`, `RUN_MAX_ACTIVE_SECONDS_FAST=300`, `RUN_MAX_ACTIVE_SECONDS_DETAILED=900`, `CLARIFICATION_TTL=3h`, `INDEX_TTL=7d`.
- [ ] **Global daily spend cap explicitly set:** `GLOBAL_DAILY_SPEND_CAP_USD` calculated with overshoot margin (`<= min(daily_budget, lowest_provider_monthly_cap / 31) - 10 * 0.50`, `cost-guardrails.md` 3.1). Verify app refuses to boot if unset.
- [ ] **Spend-cap 503 verified:** In Phase 1, temporarily trigger `spend_capped` (or run a staging test) and confirm `POST /v1/runs` returns `503 service_capacity_reached` with `"Paused until 00:00 UTC"` and `Retry-After` header, operator alert fires, and clearing via CLI restores admission (D-67).
- [ ] **Rate limits verified with real IP:** Trigger `REGISTER_PER_IP_HOUR` (5/h) or `SUBMIT_PER_MIN` (10/m) from a test client and verify `429` + `Retry-After` fires on the client's real IP (proving `X-Forwarded-For` is not collapsing all clients onto `172.30.0.1`).

### 2.6 Observability, self-test, and backups verified (OBS-1..3, OPS-2, OPS-3, D-64)

- [ ] **Langfuse Cloud connected & redaction verified (D-72, SEC-4):** `LANGFUSE_HOST` points to Langfuse Cloud (free tier); operator account has MFA; smoke trace arrives in Langfuse Cloud with opaque `user_id` UUID and verified redaction of user emails, bearer/refresh/personal tokens, and secrets (`observability-and-alerts.md` 2).
- [ ] **Streaming self-test green:** `docker compose run --rm cli selftest stream --long` passes **every** check (HTTPS cert, HTTP/2, no buffering, no gzip, real client IP, 11-minute keepalive survival; `reverse-proxy.md` 8).
- [ ] **Health & external monitors active:** External uptime checker polling `GET https://research.example.com/readyz` every 1 min with TLS expiry alert (< 14 d); dead-man heartbeats receiving pings from the maintenance leader (`HEARTBEAT_URL`) and nightly backup (`BACKUP_HEARTBEAT_URL`); host disk-check cron installed (`observability-and-alerts.md` 4–5).
- [ ] **Test alert received:** Fire a synthetic operator alert (`wikiwoowoo cli alert test`) and verify delivery on **both** `OPS_WEBHOOK_URL` and `OPS_ALERT_EMAIL`.
- [ ] **Backup & restore drill completed:** Run `/usr/local/sbin/wk-backup.sh`, verify encrypted snapshot in offsite S3 bucket, verify dump excludes `chunks`/`articles`/`checkpoints` data (D-70), and execute the full restore drill (`database-ops.md` 5.4) into an ephemeral `pgvector` container in < 45 min with `alembic check` and invariants `I1..I11` green.

### 2.7 Quality, security, load, and live smoke evals (`06-evals-tests/`, `05-performance/`)

- [ ] **CI & eval release gate passed:** Every item in `06-evals-tests/improvement-loop.md` section 6 is green (unit, integration, API/SSE contract, Playwright E2E, cross-user isolation MU-1 tests, prompt-injection tests, full `/eval` on both modes vs baseline, Trivy/Docker Scout image scan clean of fixable critical CVEs).
- [ ] **Load test M4 passed (cap 10):** Scenarios S1–S7 (`05-performance/load-and-observability.md` 2) passed against staging/local Compose with 0 invariant violations (`I1..I11`).
- [ ] **Live smoke evals on production (Phase 1, operator test account, before opening registration):**
  1. **Auth + Turnstile flow (D-76):** Self-register test account with valid Cloudflare Turnstile challenge (and verify invalid/missing Turnstile token is rejected server-side) -> verify email link -> sign in -> refresh token rotates -> test password-reset request Turnstile verification -> logout revokes session.
  2. **Fast mode (cold):** Submit factual question -> watch live headlines & collapsible steps stream -> answer appears after validation with clickable Wikipedia citations and valid passage popovers; trace appears in Langfuse Cloud with `trace_id = run_id` and no leaked user emails or tokens (D-72).
  3. **Detailed mode + interactive clarification:** Submit ambiguous question (e.g., `"Tell me about Mercury"`) -> pauses in `awaiting_clarification` -> reply with option -> resumes -> completes with cited claims and gaps block.
  4. **Collection reuse (FR-12):** Ask a follow-up touching the same article -> confirm UI shows `"Using saved article"` (`reused`) and 0 fetch budget spent.
  5. **Browser notification ACK (FR-9):** Leave tab open -> finish emits toast + OS notification -> notification status transitions to `delivered_browser` (no email sent).
  6. **Email fallback (FR-10):** Submit a run and close all browser tabs -> after 30 s ACK deadline, email arrives in inbox and status updates to `delivered_email`.
  7. **Cancel (FR-14):** Cancel a running job -> transitions to `cancelled`, frees slot, notification `skipped`.
  8. **Personal API token + non-interactive mode (FR-1, FR-8, D-46):** Create `wwt_...` token in Settings -> `POST /v1/runs` with `interactive: false` and an ambiguous question -> returns answer covering top 2 meanings with citations -> revoke token and confirm 401 within 30 s.
  9. **Reset/clean smoke state:** Archive or delete test runs if desired, confirm `wikiwoowoo db stats` and `I1..I11` clean, then switch `REGISTRATION_MODE=open` for Phase 2.

## 3. Abuse response playbook (D-55, D-70, D-75, D-76, T1, T2, T13)

v1 launches directly to `REGISTRATION_MODE=open` (D-75) with **Cloudflare Turnstile enabled at launch** on registration and password-reset request (`CAPTCHA_ENABLED=true`, D-76; overrides D-55 "no CAPTCHA at launch"). The operator still keeps fast, zero-deploy levers stored in `service_flags` and `config/app.env` for human-assisted abuse or Turnstile outages.

```mermaid
flowchart TD
  L0["Level 0: Normal (D-75, D-76)<br/>open registration, Turnstile enabled,<br/>5/IP/h, 100/h global,<br/>email verification, 20 runs/day, spend cap"] -->|"1-5 abusive accounts or 1 IP"| L1["Level 1: Targeted containment<br/>disable accounts via CLI,<br/>block CIDR at reverse proxy"]
  L1 -->|"wave continues / >50 reg/h /<br/>throwaway email domains"| L2["Level 2: Gate new sign-ups<br/>registration_mode = domain_allowlist<br/>or invite_only; lower new-user quota"]
  L2 -->|"sustained attack / SMTP bounce spike /<br/>spend cap threatened"| L3["Level 3: Hard shield<br/>registration_mode = closed,<br/>optional admission_paused"]
```

| Level | Trigger | Operator actions (zero code deploy) | Impact on legitimate existing users |
|---|---|---|---|
| **Level 1: Targeted** | Single abusive user or small bot cluster; normal registration rate | 1. `docker compose run --rm cli users disable <email>` (revokes sessions & personal tokens within 30 s, cancels active/queued runs).<br/>2. Add abusive IP/CIDR deny rule at reverse proxy.<br/>3. If an article was vandalized/poisoned (T8): `cli article purge <page_id> --yes`. | None |
| **Level 2: Gated sign-up** | `RegistrationSurge` alert (> 50 reg/h), disposable email domains, or spend velocity warning from new accounts | 1. Flip registration mode without restart: `cli flags set registration_mode invite_only` (operator mints invite codes via `cli invites create --uses 20`) **or** `cli flags set registration_mode domain_allowlist` (e.g. trusted domains / blocking disposable domains).<br/>2. Lower default quota for new sign-ups (`USER_DAILY_RUN_QUOTA=5`) and `REGISTER_PER_IP_HOUR=2`.<br/>3. Bulk-disable unverified or suspicious accounts created in the attack window. | Existing verified users are unaffected; new sign-ups require an invite code or allowed domain |
| **Level 3: Hard shield** | Sustained credential stuffing (T1), verification-email bombing harming SMTP reputation (T13), or global spend cap repeatedly drained (T2) | 1. Close registration immediately: `cli flags set registration_mode closed`.<br/>2. If active abuse is draining budget right now: `cli flags set admission_paused true` while purging abusive accounts, then unpause.<br/>3. Tighten Turnstile widget challenge mode in the Cloudflare dashboard or block offending ASNs/CIDRs at the proxy before re-opening public sign-ups. | New sign-ups paused; existing verified users keep working (unless `admission_paused` is briefly held) |

## 4. Rollback plan (OPS-1, REL-2)

Every deploy writes the previous tag to `/opt/wikiwoowoo/.last_version` (`compose-and-config.md` 1 & 6). Choose the rollback path matching what changed:

### 4.1 Code-only rollback (standard expand-only release — ~2 min)

Because migrations are expand-then-contract (`compose-and-config.md` 5) and code restarts checkpoints with an unknown `flow_version` from stored input (`compose-and-config.md` 7.3), rolling back a standard release requires **no database restore**:

1. Read previous tag: `PREV=$(cat /opt/wikiwoowoo/.last_version)`.
2. Run `./deploy.sh "$PREV"` (pulls previous tag, skips `migrate` if schema is ahead, restarts `api`, drains and restarts `worker`).
3. Verify `GET /readyz` returns `200`, `cli selftest stream` passes, and run one fast smoke question.
4. Record reason in `operator_audit` (`cli audit note "rolled back <bad> to <prev>: <reason>"`).

### 4.2 Config or model-preset rollback (~45 s)

If a bad preset, model regression, or prompt/pricing change causes cost spikes or high failure rates:

1. Revert `config/model-presets.yaml`, `pricing.yaml`, or `config/app.env` to the previous known-good commit.
2. Recreate containers: `docker compose up -d --force-recreate api worker` (worker drains active runs cleanly for 30 s).
3. New runs immediately freeze the reverted preset (D-61).

### 4.3 Schema / destructive rollback (only if a `contract` migration broke production — ~15–45 min)

Contract migrations always take a pre-deploy dump first (`compose-and-config.md` 6):

1. Pause admission and stop app containers: `cli flags set admission_paused true && docker compose stop api worker`.
2. Drop and recreate `wikiwoowoo` (or restore into `wikiwoowoo_restore` and swap names) from `/var/backups/wikiwoowoo/wk-predeploy-<ts>.dump` (`database-ops.md` 5.4).
3. Deploy previous image tag: `WK_VERSION=$(cat .last_version) docker compose up -d --wait api worker`.
4. Verify `/readyz`, invariants `I1..I11`, and one smoke run; clear `admission_paused`.
5. Note: data written between the pre-deploy dump and the rollback is lost; communicate to affected users if any.

### 4.4 Emergency kill switches (under 10 s)

| Goal | Command | Effect |
|---|---|---|
| Stop all new LLM & Wikimedia spend immediately (keep history & UI up) | `docker compose run --rm cli flags set admission_paused true` | Queued runs stay queued; running runs finish; no new runs start |
| Hard-stop all background LLM / Wikimedia / SMTP traffic | `docker compose stop worker` | Immediate zero outbound calls; in-flight runs re-queue on restart (REL-2) |
| Stop new registrations only | `docker compose run --rm cli flags set registration_mode closed` | Existing users unaffected |
| Bypass Turnstile during a Cloudflare outage (D-76) | `docker compose run --rm cli flags set captcha_enabled false` (or `CAPTCHA_ENABLED=false` in `app.env`) | Disables Turnstile check while rate limits and email verification stay active |

## 5. Post-launch 72-hour watch and cap-50 scaling gate

### 5.1 First 72 hours (daily checks)

- [ ] **Spend reconciliation:** Compare `cli report spend --today` against Anthropic/Google/OpenAI/Tavily console usage (target <= 3% drift, `cost-guardrails.md` 5.4).
- [ ] **First automated maintenance cycle:** Verify 00:00 UTC `daily_spend` rollover, 03:00 UTC index purge, 03:30 UTC checkpoint prune, and 04:00 UTC encrypted offsite backup + heartbeat ping all succeeded cleanly.
- [ ] **Memory & Postgres headroom:** Check `free -h`, `docker stats --no-stream`, `cli db stats` (HNSW cache hit ratio > 99%, total Postgres connections well below `max_connections`).
- [ ] **Wikimedia & email health:** Check limiter wait p95, Tavily fallback share, and SMTP provider bounce/complaint rate (< 0.1% complaints, < 2% bounces).

### 5.2 Gate before raising `GLOBAL_MAX_ACTIVE_RUNS` from 10 toward 50 (D-40, D-74, M6)

Do not raise `GLOBAL_MAX_ACTIVE_RUNS` above 10 until every item below is verified (`05-performance/budgets-and-slos.md` 5.3 & 6, D-74):

- [ ] Load test milestone **M6** (scenarios S1–S6) passed on the real production box (2 vCPU / 8 GB RAM, D-71) with 0 invariant violations; upgrade the VPS (e.g. 4–8 vCPU / 16 GB RAM, `topology.md` 7.3) if M6 saturates CPU or Postgres cache before reaching the target concurrency.
- [ ] Host Postgres `max_connections >= max(200, 150 + existing_site_conns)`, `wk_app` connection limit raised to `125`, `maintenance_work_mem = 1GB`, `shared_buffers` scaled to match VPS RAM (`database-ops.md` 3).
- [ ] Scaled to 2 `api` replicas (behind health-checked proxy upstream, `reverse-proxy.md` 6) and 2–3 `worker` replicas (when upgrading beyond launch box).
- [ ] Provider RPM/TPM tiers and monthly billing caps verified for target peak load on both primary and fallback providers (`cost-guardrails.md` 3.1, D-74).
- [ ] Wikimedia access reviewed (authenticated / higher-limit request if 150/min causes excessive `waiting_wikipedia` or Tavily spend, D-40, D-63).

## Sources

Vendor docs (`re-check at install`):

- Wikimedia User-Agent policy: <https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy>
- RFC 7208 (SPF), RFC 6376 (DKIM), RFC 7489 (DMARC): <https://www.rfc-editor.org/rfc/rfc7489>
- Cloudflare Turnstile docs (Level 3 abuse escalation option): <https://developers.cloudflare.com/turnstile/>

Internal references: `topology.md`, `compose-and-config.md`, `reverse-proxy.md`, `database-ops.md`, `observability-and-alerts.md`, `../05-performance/cost-guardrails.md`, `../05-performance/load-and-observability.md`, `../06-evals-tests/improvement-loop.md` 6.

## Open questions

1. Which transactional SMTP provider (Postmark, Resend, AWS SES, Mailgun, Brevo, or an existing server relay) will send verification, reset, and fallback notification emails?
2. What is the operator's day-one `GLOBAL_DAILY_SPEND_CAP_USD` budget?

## Decisions needed

1. **Launch rollout sequence: short invite-only beta first or direct to open registration?**
   - **Resolved: (b), D-75.** Operator private smoke test (`REGISTRATION_MODE=closed`), then `REGISTRATION_MODE=open` directly (no invite-only beta).

2. **Pre-wire the Level 3 CAPTCHA hook behind a feature flag at launch, or implement only if attacked?**
   - **Resolved: D-76 (overrides both options and D-55).** Cloudflare Turnstile is fully implemented in v1 and **enabled at launch** (`CAPTCHA_ENABLED=true`) on registration and password-reset request, verified server-side, with a kill-switch flag (`captcha_enabled=false`).

3. **Transactional email sending domain strategy?**
   - **Resolved: (a), D-78.** Dedicated subdomain (`noreply@mail.research.example.com`) with its own SPF, DKIM, and DMARC (`p=quarantine`) via a transactional SMTP provider.
