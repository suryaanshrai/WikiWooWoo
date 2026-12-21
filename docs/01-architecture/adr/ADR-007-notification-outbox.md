# ADR-007: Notification and email outbox

Status: Accepted (D-12, D-53, D-54). Date: 2026-12-21. Requirements: FR-6, FR-9, FR-10, FR-21, REL-4.

## Context

When a run ends, a browser tab should show a toast and OS notification and ACK it; otherwise email goes to the user's verified address with retries. Notification failure must never hide the result. Auth emails (verification, reset) need the same reliable SMTP path.

## Decision

- `finalize` (and the expiry and failure paths) create a `notifications` row in the same transaction as the terminal status: `pending_browser` with a 30 s deadline. The `run.finished` event and a user-stream signal carry the notification id. A tab ACK sets `delivered_browser`.
- After the deadline the notifier creates an `outbound_emails` row and the mailer sends it with `FOR UPDATE SKIP LOCKED`, a lease, and retries at 1 min, 5 min, 30 min, 2 h, 6 h; then `failed`.
- `outbound_emails` is the single SMTP outbox for run notifications, verification, password reset and operator alerts.
- User-initiated cancels get status `skipped` (proposal).

## Consequences

- The result is committed before any delivery attempt; delivery status is visible (FR-6).
- At-least-once: a crash between SMTP accept and commit can send a duplicate; `Message-ID` and the client-side id dedupe help.
- Mailpit replaces SMTP in tests (D-12).

## Alternatives

| Option | Why not |
|---|---|
| Send email synchronously in `finalize` | Couples run completion to SMTP; loses retries on crash |
| Third-party email API with webhooks | Extra vendor; SMTP decided (D-12) |
| Web Push | Needs subscriptions and VAPID keys; possible later |

## Open questions

1. Is 30 seconds the right browser ACK window before email?

## Decisions needed

None open. Resolved: no notification on user cancel (D-70); clarification expiry reminder is browser-only and creates no email (D-66).
