# Spec: Auth, security, notifications

Part of the implementation spec; start at `README.md`. Decisions log wins on conflict.

## 12. Auth & Security
(`01-architecture/multi-user-and-security.md:7-227`)
- **Flows (D-54/75/76):** `REGISTRATION_MODE=open`; Turnstile server-verified on register & reset (`CAPTCHA_ENABLED=true`, kill switch `false`); anti-enum 202; 24h verify/1h reset (`sha256`, single-use); password 10–128c, breached check, argon2id (>=19 MiB/2/1); reset revokes sessions, keeps personal tokens+emails list (D-70).
- **Tokens/CSRF (D-69):** 10m JWT (`EdDSA`/`HS256`, `kid`, JS memory); `wk_refresh` (`HttpOnly; Secure; SameSite=Strict; Path=/v1/auth`, 7d/30d, rotating; reuse revokes family); `X-WK-CSRF: 1`+`Origin`; personal `wwt_<8>_<32b>` (`HMAC-SHA256(pepper)`, <=10, `runs:write|runs:read|stream`); 30s revoc cache (60s SSE).
- **Limits & caps:** Reg 5/h IP, 100/h global(alert 50); Login 10/15m email, 30/15m IP; Resend 3/h; Reset 3/h email, 10/h IP; Submit 10/m, **20/day**; Clarify/cancel 30/m; Reads 120/m/replica; **6** SSE/user; Global cap->503("paused until 00:00 UTC"). Real IP via `FORWARDED_ALLOW_IPS`, hashed.
- **MU-1/SEC-3/CSP/Secrets:** `UserContext` in private repos (CI lint); foreign->404; allowlisted tools, `en.wikipedia.org` lock, code budgets, tool-less `write`/`judge`, `E#` citations, escaped `<passage>` XML+untrusted clause, template headlines, React text rendering (no `dangerouslySetInnerHTML`/`<img>`, links `https://en.wikipedia.org/`). CSP: `'self'` + `https://challenges.cloudflare.com` (`script`/`connect`/`frame-src`), `frame-ancestors 'none'`. Secrets in `WK_SECRETS_DIR`(0400, uid 10001).


## 13. Notifications
(`02-backend/notifications.md:9-215`) Outbox (`notifications`+`outbound_emails`, ADR-007).
- Terminal runs -> `pending_browser`(+30s); `user_cancelled`->`skipped` (D-70). `notification.due` to any open tab on `/v1/stream`, `tag="wk-notif-<id>"`, plain `title`/`body`(<=120c); client dedupes (`navigator.locks`+`localStorage`) -> 1 tab ACKs `/v1/notifications/{id}/ack`. Clarify reminder: 30m pre-expiry, browser-only (D-66).
- SMTP (`aiosmtplib`, STARTTLS/SMTPS, 10/30s, `Message-ID`): leader escalates at 30s -> workers `SKIP LOCKED`(60s lease; auth>alert>run). **5 attempts:** immediate+`1m,5m,30m,6h` (D-78; 5xx->`failed`; answer intact). Scrub verify/reset post-send; direct-SMTP+webhook bypass for `EmailOutboxStalled`; Mailpit dev/test.
