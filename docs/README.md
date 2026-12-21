# WikiWooWoo docs

Documentation phase for the Live Research Agent. No code yet. Start with `00-frd/`.

## Reading order

| # | Folder | Owner (session agent) | Status |
|---|---|---|---|
| 00 | `00-frd/`: FRD, proposed design transcription, decisions log, consistency review | main session | draft |
| 04 | `04-design-review/`: audit of the proposed design, simplifications, expected performance | wave 1 | draft |
| 08 | `08-langgraph/`: LangChain / LangGraph features and adoption plan | wave 1 | draft |
| 09 | `09-sources/`: search and source providers (MediaWiki, Tavily, MCP) | wave 1 | draft |
| 01 | `01-architecture/`: components, state machine, persistence, concurrency, security, ADRs | wave 2 | draft |
| 02 | `02-backend/`: API contracts, agent and tools, indexing, providers, notifications, layout | wave 3 (agy Gemini) | draft |
| 03 | `03-frontend/`: prebuilt UI options, stack, screens, testing | wave 3 (agy Gemini) | draft |
| 10 | `10-ui-design/`: design direction, tokens, motion, components | wave 3 (agy Gemini) | draft |
| 05 | `05-performance/`: budgets, SLOs, embeddings benchmark, optimizations, load tests | wave 3 (agy Gemini) | draft |
| 06 | `06-evals-tests/`: test strategy, eval design, dataset, `/eval` skill spec | main session | draft (57 cases, YAML valid) |
| 07 | `07-deployment/`: hosting, compose, secrets, backups, monitoring, rollout | wave 3 (agy Gemini) | draft |
| 11 | `11-research-map/`: Obsidian-style research graph + exploration summary (FR-16) | wave 3 (agy Gemini) | draft |

## Conventions

- Cite requirement IDs from `00-frd/FRD.md` (FR-x, NFR-x, REL-x, SEC-x, MU-x, OBS-x, OPS-x, EVAL-x).
- One recommendation per decision; alternatives in a short table; sources linked.
- Each doc ends with **Open questions** and **Decisions needed**.
- Decisions, once made, go to `00-frd/decisions-log.md`.

## Next steps

1. User audit of the docs (start with `INDEX.md`; open decisions in `00-frd/checkpoint-3-questions.md`).
2. Consistency review + traceability matrix (`00-frd/consistency-review.md`) (done).
3. Implementation spec, split by area: `spec/README.md` (done).
