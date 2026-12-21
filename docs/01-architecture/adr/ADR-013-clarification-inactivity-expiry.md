# ADR-013: Clarification inactivity expiry after 3 hours

Status: Accepted (D-53, D-66, D-70; overrides D-21). Date: 2026-12-21. Requirements: FR-7, FR-21, FR-6.

## Context

Interactive clarification pauses a run with `interrupt()`; LangGraph waits indefinitely. D-21 originally said paused runs never expire; D-53 changed this to expiry after `CLARIFICATION_TTL` (3 h) with reason `inactivity_timeout`, checkpoint released and a notification sent.

## Decision

- On pause, a `clarifications` row stores options and `expires_at = requested_at + 3h`. The slot and memory are released; only the checkpoint remains.
- The maintenance leader checks every 60 s. Expiry and a user reply race on a conditional update of the `open` clarification; one wins.
- On expiry: run `cancelled` with `end_reason = inactivity_timeout`, clarification `expired`, checkpoint thread deleted, notification row created, event "Ended due to inactivity". A late reply gets `409 run_expired` and the UI offers "Ask again" in the same chat.
- The chat stays usable (D-66).
- About 30 minutes before expiry the leader sends a `clarification.reminder` signal on the user stream. Open tabs show a browser notification. No email is sent for the reminder (D-66).
- A reply re-queues the run with its original `queue_ts` (D-66). The 3 h limit is not extended by other activity (D-70).

## Consequences

- Paused checkpoints no longer accumulate; graph changes affect paused runs for at most 3 h plus the deploy window.
- In detailed mode clarification precedes any search or fetch, so an expired run wasted no budget, and a paused run can be restarted from its input if a deploy makes its checkpoint unreadable.

## Alternatives

| Option | Why not |
|---|---|
| Never expire (D-21) | Overridden by D-53 |
| Auto-assume the best meaning on expiry | Spends money on an answer nobody may read; D-53 chose ending |
| A separate `expired` status | Larger status set; reason field carries the meaning |

## Open questions

1. If evals move fast-mode clarification after the first search (D-65), an expired fast run has spent one search. Is that acceptable without a refund to the user's quota? (Proposal: yes, quota counts runs, not cost.)

## Decisions needed

None open. Resolved: `cancelled` + `inactivity_timeout` and fixed TTL (D-70); chat stays usable and browser-only reminder (D-66).
