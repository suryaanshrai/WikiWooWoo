# ADR-012: Bearer tokens with rotating refresh, fetch-based SSE

Status: Accepted (D-54, D-69, D-70). Date: 2026-12-21. Requirements: SEC-1, SEC-5, FR-1, FR-5.

## Context

D-54 replaced operator-issued API keys with open registration (email + password, verification, reset), bearer tokens for client-server calls, and personal API tokens for external senders. Browsers' native `EventSource` cannot send an `Authorization` header ([MDN](https://developer.mozilla.org/en-US/docs/Web/API/EventSource/EventSource)).

## Decision

- Passwords: argon2id at or above OWASP minimums.
- Access token: signed JWT, 10 minutes, kept in browser memory, silently refreshed before expiry (D-69).
- Refresh token: opaque, rotated on every use with reuse detection (revoke the family), in an `HttpOnly; Secure; SameSite=Strict; Path=/v1/auth` cookie; 7-day idle and 30-day absolute expiry.
- Personal tokens: `wwt_<prefix>_<secret>`, HMAC-SHA256 with a server pepper, scopes, 90-day default expiry, revocable.
- Revocation cache refreshed every 30 s in each api process.
- SSE: fetch-based client sends `Authorization` and `Last-Event-ID`; the server closes streams at token expiry and the client reconnects with a fresh token.

## Consequences

- One auth mechanism for REST and streams, browsers and external senders.
- The SPA implements a small SSE reader with reconnect.
- Revocation takes effect within about a minute, not instantly.

## Alternatives

| Option | Why not |
|---|---|
| Stream tickets in query strings | Tokens in logs; native reconnect cannot refresh tickets |
| Cookie sessions for everything | D-54 asks for bearer tokens; external senders need tokens anyway |
| Opaque access tokens with DB lookup | Per-request DB hit; the cache brings back the delay |

## Open questions

1. Is MFA wanted at launch?

## Decisions needed

None. Resolved: fetch-based streaming with bearer and 10-minute access tokens (D-69); ADR confirmed (D-70).
