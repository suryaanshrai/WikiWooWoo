# ADR-008: Langfuse tracing (Langfuse Cloud, overriding self-hosted D-37)

Status: Accepted, amended by D-72 (overrides D-37 self-hosting). Date: 2026-12-21. Requirements: OBS-2, OBS-3, MU-1, SEC-4.

## Context

The service needs LLM and tool-call tracing viewable by the operator (OBS-3). D-37 originally called for self-hosted Langfuse, but self-hosted Langfuse v3 (web, worker, ClickHouse, Redis/Valkey, MinIO, Postgres) needs ~4 vCPU / 16 GB RAM and does not fit the production 2 vCPU / 8 GB RAM VPS (D-71). D-72 therefore switches tracing to **Langfuse Cloud (free tier)** while keeping the same SDK and requiring pre-export redaction (SEC-4).

## Decision

Send traces asynchronously to **Langfuse Cloud (free tier)** using `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, and `LANGFUSE_SECRET_KEY` (D-72). Do not run Langfuse containers, ClickHouse, Redis/Valkey, MinIO, or a Langfuse Postgres database on the VPS. Workers attach the Langfuse LangChain `CallbackHandler` with `trace id = run_id`, `session id = chat_id`, `user id = user_id` (opaque UUID only — never email), tags for mode, preset id, answering model (after fallback, D-68) and `flow_version`. Token counts and costs for budgets come from our own `llm_usage` table, not from Langfuse.

## Consequences

- Zero extra containers or RAM on the 2 vCPU / 8 GB VPS (D-71, D-72).
- Questions and retrieved Wikipedia passages leave the VPS to Langfuse Cloud; a mandatory masking/redaction hook strips user emails, personal API tokens, bearer/refresh tokens, and secrets before export (SEC-4, D-72).
- Tracing failures must never fail runs: the SDK batches asynchronously and drops on error.
- Free-tier ingestion volume is watched; sampling or filtering can be enabled if needed without changing app code.

## Alternatives

| Option | Why not |
|---|---|
| Self-hosted Langfuse on the VPS (original D-37) | Needs ~4 vCPU / 16 GB RAM; does not fit the 2 vCPU / 8 GB VPS (D-71, D-72) |
| LangSmith Cloud | Langfuse keeps the open SDK and clean migration path back to self-hosted later |
| OpenTelemetry to an existing collector | No LLM-specific views |
| Logs only | Weak OBS-3 |

## Open questions

None. (The earlier question on Langfuse's own Postgres container is void under D-72.)

## Decisions needed

None. Amended and resolved by D-72.
