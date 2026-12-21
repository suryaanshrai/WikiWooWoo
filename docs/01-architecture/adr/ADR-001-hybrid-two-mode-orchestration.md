# ADR-001: Hybrid orchestration with fast and detailed modes

Status: Accepted (D-19, D-27, D-28, D-30, D-31, D-35, D-46, D-48, D-61, D-65). Date: 2026-12-21.

## Context

The user's proposed pipeline (`../../00-frd/proposed-design.md`) had no path from the judge back to search and fetch (FR-3), many LLM hops, and no single owner of the NFR-3 budget. The design review compared it with a single tool-using agent loop and a hybrid (`../../04-design-review/simplifications.md`). The user then asked for two answer modes per question (D-27) with identical indexing (D-28).

## Decision

Two LangGraph `StateGraph`s sharing nodes and tools:

- **fast**: analyze (small LLM) -> optional clarify interrupt (position decided by evals, D-65) -> one search -> fetch or reuse (parallel `Send`) -> hybrid retrieval -> answer (mid LLM) -> code citation validator (on or off decided by evals, D-65) -> finalize. Extra steps (judge, decomposition) are switched on only if evals justify them (D-30).
- **detailed**: analyze -> clarify before any search (D-35) -> decompose into at most 3 sub-questions (D-48) -> research loop (decide, search, fetch, retrieve) -> collect evidence -> write -> validate -> runtime judge (model set in the operator preset, D-61) -> at most one loop back to research within remaining budget (D-31) -> finalize.

Users choose only the mode. Each stage's provider and model come from an operator preset per mode, derived from evals and possibly mixing providers (D-61, ADR-015).

Code owns intake, budgets, ingestion, validation, state and notifications. Only the search, lookup and fetch tools spend budget. Writer and judge have no tools.

## Consequences

- FR-3 is satisfied in detailed mode; fast mode adapts only within its single pass.
- Two graphs to test and version (`flow_version` per graph).
- Each node has typed output, so evals can score stages separately (EVAL-2).
- Detailed mode always runs the code citation validator. In fast mode it is eval-gated (D-65), so fast mode must prove FR-4 compliance in evals. Citation snapshots (D-52) are written at finalize either way.

## Alternatives

| Option | Why not |
|---|---|
| User's multi-stage pipeline | No FR-3 path, citation drift, budget hard to enforce |
| Single agent loop with an `ask_user` tool | Clarification hard to bound; weaker stage-level evals |
| One graph with a mode flag on every node | Branches everywhere; two small graphs are clearer |

## Open questions

1. Which optional steps does fast mode keep after the first eval run (D-30, D-65), including clarification position and the validator?

## Decisions needed

None open. Resolved: fast-mode clarification position and validator are decided by evals (D-65).
