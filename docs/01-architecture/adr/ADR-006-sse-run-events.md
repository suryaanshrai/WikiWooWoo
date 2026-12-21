# ADR-006: SSE from an idempotent run_events table, fanned out with LISTEN/NOTIFY

Status: Accepted (D-39, D-45). Date: 2026-12-21. Requirements: FR-5, FR-9, FR-11, FR-19, REL-2.

## Context

Everything streams (D-39): stage headlines plus collapsible details, the validated answer, errors. Runs execute in worker processes; browsers connect to any api replica, reconnect at will, and must not miss or duplicate events after crashes. LangGraph `custom` stream events are in-memory only.

## Decision

- Nodes write events to `run_events(run_id, seq, event_key, ...)`. `seq` is allocated by `UPDATE runs SET last_event_seq = last_event_seq + 1` in the same statement as the insert, so it is gap-free and commit-ordered per run; `event_key` makes re-runs no-ops.
- The same transaction calls `pg_notify('wk_events', 'run_id:seq:user_id')`.
- Each api process holds one `LISTEN` connection (event hub) and wakes subscribers, which re-read rows after their last `seq`. A 5 s poll covers lost notifications.
- SSE `id` = `seq`; reconnects send `Last-Event-ID`; keep-alive comment every 15 s; `X-Accel-Buffering: no`.
- A second per-user stream carries non-replayed signals (notifications due, status changes, queue positions); clients refetch state over REST on reconnect.

## Consequences

- Replay, history (FR-11) and live view come from one table.
- Per-run row lock serializes event writes of one run (low rate, fine).
- NOTIFY commits take a cluster-wide lock ([Recall.ai](https://recall.ai/blog/postgres-listen-notify-does-not-scale)); fine at about 50 events/s; batching or polling is the fallback.
- A global `bigserial` id is avoided because it is not commit-ordered.

## Alternatives

| Option | Why not |
|---|---|
| Stream graph output straight to HTTP | No replay, lost on crash or reconnect |
| `get_stream_writer` events persisted by the runner | Small loss window on crash |
| Redis pub/sub | New infra |
| Polling only | Latency and constant load per viewer |

## Open questions

1. Should agent reasoning stream token by token (ephemeral, not replayable) in addition to step events?

## Decisions needed

None open. Resolved: any open tab of the user counts for browser delivery (D-70).
