# WikiWooWoo: Live Research Agent

Multi-user web service: user asks a question, agent searches English Wikipedia (max 3 searches + 3 article fetches per run), indexes articles, answers with claim-level citations and gaps, streams progress live, notifies on finish. Origin spec: `problem_statement.md`.

**Phase:** docs done, implementation next. Implementation agents start at `docs/spec/README.md` (split build spec), not the full docs.

## Navigating docs/ (1 MB; reading it whole is forbidden)

1. Read `docs/INDEX.md` (task scopes + one line per file).
2. Read the `_OUTLINE.md` of the one folder you need (headings with line numbers).
3. Read only the sections you need: `Read` with `offset`/`limit` from the outline.
4. Look up an ID's definition in `docs/ID-MAP.md`; find mentions with Grep (`D-61`, `FR-4`).

- `docs/00-frd/decisions-log.md` is the source of truth. Later D-xx entries override earlier ones and any older doc text.
- After adding or editing docs, run `python docs/tools/build_index.py`.

## Usage budget rules

- Do not re-read a file already in context. Prefer Grep or a section read over a whole file.
- Subagents: one at a time, each with an explicit reading list (paths + line ranges) and one output folder. Never fan out many in parallel.
- Bulk reading or writing goes to the `agy` CLI on Gemini (separate quota):
  `agy -p "<prompt>" --model <id> --dangerously-skip-permissions --sandbox`
  No Claude models inside agy (small shared quota). Check quota with `agy usage` before and after a run.
- Main session does planning, review and cheap checks (file lists, parse checks, test runs, `git diff --stat`). It never writes bulk code.

## Model routing for agy (cheapest model that fits; escalate on failure)

| Model | Use for |
|---|---|
| `gemini-4-hydrogen-high` | Mechanical work from the spec: scaffolding, config, Dockerfiles, migrations from the DDL, Pydantic schemas, repos/CRUD, design tokens, unit tests for a given contract, lint/type fixes, doc reindex |
| `gemini-helium-high` | Normal feature modules with a clear spec: API endpoints, Wikipedia client, extraction/chunking, retrieval, notifications, frontend screens and components, eval harness |
| `gemini-4-neon-high` | Hard or cross-cutting work: LangGraph graph with checkpoint/resume/interrupts, queue admission + advisory locks + budget ledger, event replay hub, auth/security, milestone code review, debugging after a cheaper model failed |

- Escalate one tier after 2 failed attempts on the same task (tests still red). Never start at Neon for mechanical work.
- Always `-high` effort: small models gain most from extra effort, and it is cheaper than moving up a tier. Avoid `xhigh`. Carbon and Orchestrator are unused.
- One milestone (or smaller) per run. Prompt = `docs/spec/README.md` milestone row + its spec files + its "Read:" pointers + "tests must pass" + "write only in <dirs>". Main session commits after checking the diff and tests.
- Tier order (Hydrogen < Helium < Neon) is assumed from naming, not measured; confirm with `agy usage` deltas on the first milestones and fix this table if wrong.

## Decided stack

Python 3.12 · FastAPI · open-source LangGraph · Postgres + pgvector for everything (checkpoints, queue, events, outbox) · React + Vite SPA · Docker Compose on a Linux VPS · self-hosted Langfuse · providers Claude / Gemini / OpenAI via operator presets (users pick only fast or detailed mode).

## Writing docs

Cite FRD IDs (FR-, NFR-, REL-, SEC-, MU-, OBS-, OPS-, EVAL-) and decisions (D-xx). One recommendation per decision. End each doc with "Open questions" and "Decisions needed". Record new decisions in the decisions log.
