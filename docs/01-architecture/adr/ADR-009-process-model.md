# ADR-009: api and worker processes with an elected maintenance leader

Status: Accepted (D-70). Date: 2026-12-21. Requirements: FR-5, REL-2, REL-5, OPS-1, D-56.

## Context

HTML parsing and LangGraph steps would stall SSE streams if they shared an event loop with the API. Several background jobs (sweeper, purge, prune, expiry) must not run twice at once (`pitfalls.md` 3.10). Deployment is Docker Compose on one VPS (D-56).

## Decision

One image, two long-running commands: `api` (FastAPI, REST, SSE, event hub) and `worker` (admission, LangGraph runner, ingestion, notifier). One worker holds a session-level `pg_try_advisory_lock(LEADER)` and runs the maintenance jobs; if its connection drops, another worker takes over. `migrate` and `cli` are one-shot commands. Launch: 1 api, 1 worker; target: 2 api, 2 to 3 workers.

## Consequences

- api deploys never interrupt runs; worker deploys drain runs and re-queue them.
- CPU-heavy work runs in `asyncio.to_thread` inside workers.
- Leader election needs no extra infrastructure; failover takes one poll interval.

## Alternatives

| Option | Why not |
|---|---|
| Single process doing everything | SSE latency spikes; every deploy interrupts runs |
| Separate scheduler container | One more service to run; leader election gives the same with failover |
| One process per run | Heavy; startup cost per run |

## Open questions

1. One or two api replicas at launch?

## Decisions needed

None. Confirmed by D-70 (option (a), api and worker processes with an elected maintenance leader).
