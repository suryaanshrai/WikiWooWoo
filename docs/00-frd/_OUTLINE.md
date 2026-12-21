# Outline of 00-frd/ (generated; do not edit)

Read slices with offset = L-number.

## `checkpoint-3-questions.md` (517 lines)
- L5 03-frontend
- L54 06-evals-tests (written by main session)
- L67 10-ui-design
- L146 05-performance
- L240 07-deployment
- L339 11-research-map
- L426 02-backend

## `consistency-review.md` (217 lines)
- L9 1. Fixes made
- L66 2. Unresolved conflicts needing the user
  - L70 C-1. Wikimedia rate-limiter default: `150/min` vs `120/min`
  - L77 C-2. Wikimedia User-Agent environment variable name: `WIKIMEDIA_USER_AGENT_CONTACT` vs `WIKIMEDIA_USER_AGENT`
  - L84 C-3. Proxy streaming self-test tick interval: `0 s, 2 s, 4 s` vs `250 ms`
  - L91 C-4. Worker internal metrics port: `9091` vs `9090`
  - L98 C-5. Email outbox Prometheus gauge name: `wk_email_outbox_backlog` vs `wk_email_outbox_depth`
  - L105 C-6. Operator CLI command surface and naming (`02-backend/project-layout.md` 5 vs `07-deployment/*`)
  - L112 C-7. Tavily candidate resolution (`01-architecture/concurrency-and-budgets.md` Decisions needed 1, ADR-014)
  - L120 C-8. Out-of-scope doc staleness (outside edited files; informational)
- L126 3. Traceability matrix
  - L186 Summary of flagged traceability gaps
- L194 4. Open questions and Decisions needed
  - L196 Open questions (environment / operator inputs needed before deploy)
  - L206 Decisions needed

## `decisions-log.md` (117 lines)
- L5 2026-12-21: planning session
- L30 2026-12-21: FRD open questions
- L41 2026-12-21: checkpoint 1 (wave 1: design review, LangGraph, sources)
- L70 2026-12-21: index freshness and inactivity (user, mid-wave 2)
- L78 2026-12-21: auth, deployment, research map (pre wave 3)
- L90 2026-12-21: checkpoint 2 (architecture)
- L105 2026-12-21: checkpoint 3 (wave 3: backend, frontend, UI, performance, evals, deployment, research map)

## `FRD.md` (128 lines)
- L7 1. Purpose
- L11 2. Actors
- L22 3. Functional requirements
  - L24 From the problem statement
  - L35 Added by user decisions
- L55 4. Non-functional requirements
  - L57 From the problem statement
  - L66 Added groups
- L92 5. Run states (initial; architecture doc owns the final list)
- L98 6. Glossary
- L112 7. Out of scope (v1)
- L119 Open questions
- L126 Decisions needed

## `proposed-design.md` (107 lines)
- L5 Flow
- L29 Components (verbatim text)
- L84 Initial audit (main session; expanded in `../04-design-review/`)

