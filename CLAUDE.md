# WikiWooWoo: Live Research Agent

Multi-user web service: user asks a question, agent searches English Wikipedia (max 3 searches + 3 article fetches per run), indexes articles, answers with claim-level citations and gaps, streams progress live, notifies on finish. Origin spec: `problem_statement.md`.

**Phase:** docs done-ish, implementation next. No code yet.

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
  `agy -p "<prompt>" --model gemini-4-neon-high --dangerously-skip-permissions --sandbox`
  Do not use Claude models inside agy for big jobs (small shared quota).
- Main session does planning, review and cheap checks (file lists, parse checks, heading scans).

## Decided stack

Python 3.12 · FastAPI · open-source LangGraph · Postgres + pgvector for everything (checkpoints, queue, events, outbox) · React + Vite SPA · Docker Compose on a Linux VPS · self-hosted Langfuse · providers Claude / Gemini / OpenAI via operator presets (users pick only fast or detailed mode).

## Writing docs

Cite FRD IDs (FR-, NFR-, REL-, SEC-, MU-, OBS-, OPS-, EVAL-) and decisions (D-xx). One recommendation per decision. End each doc with "Open questions" and "Decisions needed". Record new decisions in the decisions log.
