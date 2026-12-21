# Architecture decision records

Format: context, decision, consequences, alternatives, status. Status values: Proposed (needs user confirmation), Accepted (built on a decision in `../../00-frd/decisions-log.md`), Superseded.

| ADR | Title | Status | Decisions / requirements |
|---|---|---|---|
| [ADR-001](ADR-001-hybrid-two-mode-orchestration.md) | Hybrid orchestration with fast and detailed modes | Accepted | D-19, D-27, D-28, D-30, D-31, D-35, D-48 |
| [ADR-002](ADR-002-postgres-for-everything.md) | Postgres for all durable state | Accepted | D-04, D-44 |
| [ADR-003](ADR-003-oss-langgraph-in-fastapi.md) | Open-source LangGraph inside FastAPI | Accepted | D-03, D-36, D-45 |
| [ADR-004](ADR-004-postgres-run-queue.md) | Postgres run queue with serialized admission | Accepted (D-70) | NFR-1, D-07, D-40 |
| [ADR-005](ADR-005-budget-and-cost-ledger.md) | Budget and cost ledger reserved before every external call | Accepted | NFR-3, D-34, D-41, D-45 |
| [ADR-006](ADR-006-sse-run-events.md) | SSE from an idempotent `run_events` table, fanned out with LISTEN/NOTIFY | Accepted | FR-5, D-39, D-45 |
| [ADR-007](ADR-007-notification-outbox.md) | Notification and email outbox | Accepted | FR-6, FR-9, FR-10, REL-4, D-12 |
| [ADR-008](ADR-008-langfuse-self-hosted.md) | Langfuse Cloud tracing (overrides self-hosted D-37) | Accepted (amended D-72) | OBS-3, D-37, D-72 |
| [ADR-009](ADR-009-process-model.md) | api and worker processes with an elected maintenance leader | Accepted (D-70) | REL-2, OPS-1 |
| [ADR-010](ADR-010-ingestion-claim-lease.md) | Ingestion dedupe with a claim row and lease | Accepted (D-70) | NFR-2 |
| [ADR-011](ADR-011-index-ttl-and-snapshots.md) | 7-day index TTL with evidence and citation snapshots | Accepted | FR-20, D-51, D-52 |
| [ADR-012](ADR-012-bearer-auth-and-fetch-sse.md) | Bearer tokens with rotating refresh, fetch-based SSE | Accepted (D-69, D-70) | SEC-1, D-54, D-69 |
| [ADR-013](ADR-013-clarification-inactivity-expiry.md) | Clarification inactivity expiry after 3 hours | Accepted | FR-21, D-53 |
| [ADR-014](ADR-014-postgres-wikipedia-limiter.md) | Postgres-backed shared Wikipedia limiter with Tavily search fallback | Accepted | D-40, D-50, D-63 |
| [ADR-015](ADR-015-operator-model-presets-and-fallback.md) | Operator model presets per mode with cross-provider fallback chains | Accepted | D-61, D-62, D-68 |

## Open questions

None.

## Decisions needed

None. ADR-004, 009, 010 and 012 were confirmed at checkpoint 2 (D-70); ADR-008 was amended by D-72; ADR-015 fallback duration was resolved by D-78 (`concurrency-and-budgets.md` Decisions needed 2). Remaining open item: `../concurrency-and-budgets.md` Decisions needed 1 (Tavily candidates, ADR-014).
