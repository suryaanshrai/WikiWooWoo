# ADR-008: Self-hosted Langfuse tracing

Status: Accepted (D-37). Date: 2026-12-21. Requirements: OBS-2, OBS-3, MU-1.

## Context

Traces contain user questions and article passages. The user wants them to stay on their own infrastructure (D-37).

## Decision

Run Langfuse (web, worker, ClickHouse, Redis/Valkey, MinIO, its own Postgres database) in the same Docker Compose project. Workers attach the Langfuse LangChain `CallbackHandler` with `trace id = run_id`, `session id = chat_id`, `user id = user_id`, tags for mode, preset id, answering model (after fallback, D-68) and `flow_version`. Langfuse is reachable only by the operator (not on the public subdomain). Token counts and costs for budgets come from our own `llm_usage` table, not from Langfuse.

## Consequences

- No user content leaves the VPS for tracing.
- Five more containers and roughly 2 to 4 GB RAM (sized in `07-deployment/`).
- Tracing failures must never fail runs: the SDK batches asynchronously and drops on error.
- Masking function strips tokens and secrets from traces (SEC-4).

## Alternatives

| Option | Why not |
|---|---|
| LangSmith Cloud | Questions and passages leave the server |
| OpenTelemetry to an existing collector | No LLM-specific views |
| Logs only | Weak OBS-3 |

## Open questions

1. Does Langfuse share the app's Postgres server or run its own Postgres container?

## Decisions needed

None. This ADR records a decision already in the decisions log.
