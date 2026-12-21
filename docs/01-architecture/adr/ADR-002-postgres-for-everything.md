# ADR-002: Postgres for all durable state

Status: Accepted (D-04, D-05, D-44). Date: 2026-12-21.

## Context

The service needs durable runs, events, budgets, checkpoints, a vector collection, an outbox, a queue, rate limiters and identity data. The user already runs Postgres on the VPS (D-04) and wants no PgBouncer (D-44).

## Decision

One Postgres database (16+, pgvector, citext) holds: identity and tokens, chats, runs, `run_events`, budget and cost ledgers, LangGraph checkpoints (`AsyncPostgresSaver`), articles, sections, chunks with `halfvec` (D-78) and `tsvector` columns, evidence and citation snapshots, research-map tables, notifications and the email outbox, the run queue, the Wikipedia limiter, rate counters and service flags. No Redis or broker for the app. Tracing goes to Langfuse Cloud with no local tracing stores on the VPS (ADR-008, D-72).

## Consequences

- State changes and their side records commit atomically (status + event + outbox in one transaction).
- One backup covers everything irreplaceable (`../persistence-and-recovery.md` 8).
- Postgres is a single point of failure and the main scaling limit; connection budget must be managed (`../concurrency-and-budgets.md` 9).
- LISTEN/NOTIFY commit serialization is a known ceiling, far above our volume (ADR-006).

## Alternatives

| Option | Why not |
|---|---|
| Postgres + Redis (queue, pub/sub, rate limits) | Second stateful service, split source of truth for run state |
| Separate vector database | Loses transactional ingestion and joins with run links; more infra |
| SQLite | Not multi-process, no pgvector-equivalent at this level of maturity |

## Open questions

1. Does the existing Postgres on the VPS allow pgvector 0.8+ and at least 150 connections?

## Decisions needed

None. This ADR records a decision already in the decisions log.
