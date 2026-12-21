# ADR-003: Open-source LangGraph inside FastAPI

Status: Accepted (D-02, D-03, D-36, D-45). Date: 2026-12-21.

## Context

LangGraph Agent Server would give queues, streaming and threads, but self-hosting needs an Enterprise plan and the cloud keeps runs and checkpoints outside the user's Postgres (`../../08-langgraph/features.md` section 8). Its concurrency and double-texting are per thread, not per user or per `request_id`.

## Decision

Use the MIT `langgraph` library inside our own worker process. Checkpoints via `AsyncPostgresSaver` on an `AsyncConnectionPool` created in the process lifespan, `durability="sync"`, `thread_id = run_id`, strict msgpack, primitive state. Streaming via `astream(version="v2")` only to detect interrupts and completion; durable events come from our own table (ADR-006). We build queue, slots, idempotency, cancel, timeouts, SSE replay and checkpoint pruning ourselves.

## Consequences

- Full control over NFR-1, NFR-2, NFR-3 and data location.
- We own the code Agent Server would provide (about: queue, SSE, cancel, prune).
- Library upgrades are pinned by major and gated weekly by smoke evals (D-45); graph changes must respect paused threads (`flow_version`, `NotRequired` fields).
- `checkpointer.setup()` runs in the migration step only.

## Alternatives

| Option | Why not |
|---|---|
| Agent Server on LangSmith Cloud | Data leaves the server (D-04), per-thread semantics |
| Self-hosted Agent Server | Enterprise licence |
| No framework (plain asyncio state machine) | Rebuilds checkpointing and interrupts; D-03 prefers built-ins |

## Open questions

1. How often will graph changes need a `flow_version` bump in practice?

## Decisions needed

None. This ADR records a decision already in the decisions log.
