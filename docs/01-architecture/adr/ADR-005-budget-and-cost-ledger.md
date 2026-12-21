# ADR-005: Budget and cost ledger reserved before every external call

Status: Accepted (D-34, D-41, D-45, D-50, D-55). Date: 2026-12-21. Requirements: NFR-3, NFR-4, REL-2, MU-2.

## Context

NFR-3 bounds searches and fetches "across all stages, loops, retries and resumes". LangGraph re-runs an interrupted node from its start, so side effects are at-least-once (`../../08-langgraph/features.md` 1.3). Built-in limit middleware counts calls and resets on resume (`pitfalls.md` 5.9). Failed fetches are free but capped at 3 (D-34). Each run has a USD 0.50 cap (D-41) and the service a daily cap (D-55).

## Decision

- `budget_ledger(run_id, kind, unit_key, state)` with deterministic keys: searches by a unit id minted by the deciding node and checkpointed before the search node runs; fetches by `page_id`; lookups by a hash of titles. A reservation commits before the HTTP call; the outcome and a cached result are settled after.
- Fetch reservations are allowed only while `reserved + succeeded < 3` and `reserved + failed < 3`.
- `llm_usage` reserves the maximum cost of each LLM or embedding call against the run cap (keeping an answer reserve so a capped run still writes) and against `daily_spend`.
- Graph state only mirrors counts for prompts and routing.

## Consequences

- Budget is exact under parallel branches, crashes and resumes; a crash costs at most one repeated HTTP request inside the same unit.
- Every spend is auditable per run (OBS-2).
- LLM calls re-run after a crash cost real money and are counted honestly.

## Alternatives

| Option | Why not |
|---|---|
| Counters in graph state only | External calls can repeat after a crash |
| `ToolCallLimitMiddleware` | Counts calls not fetches; resets on interrupt resume |
| Counter columns without unit keys | Cannot tell a re-run from a new request |

## Open questions

None. (Earlier question on `ANSWER_RESERVE_USD` resolved: auto-computed at startup per preset from the most expensive model in each stage's fallback chain, D-78 / `05-performance/cost-guardrails.md`.)

## Decisions needed

None. This ADR records a decision already in the decisions log.
