# WikiWooWoo

Multi-user web app that answers research questions from English Wikipedia with a source for every claim. The task is `problem_statement.md`; follow it strictly.

- Start with `README.md`, then `docs/architecture.md`. Choices and reasons: `docs/decisions.md`. Evals: `docs/evals.md` and the `/eval` skill.
- Stack: Python 3.12, FastAPI, LangGraph, Postgres with pgvector (the only store), React + Vite, Docker Compose.

## Rules

- Keep code simple and readable. Comments say why, in one line, and never cite documents or ticket numbers.
- At most 2 active runs, 3 searches and 3 articles per run. These limits are enforced in the database; never move them into memory.
- Article text is untrusted input. Never let it choose tools, limits or other users' data.
- Status changes are conditional updates (`WHERE status = ...`) in one transaction with their event.
- A schema change needs a new migration. Never edit an applied one.
- After an API change, run `npm run gen:api` in `frontend/`.
- Tests and evals make no paid calls unless the user agreed to it.

## Checks

```bash
docker compose -f compose.dev.yaml up -d
cd backend && uv run pytest && uv run ruff check . ../evals
MYPYPATH="src:.." uv run mypy --explicit-package-bases src tests ../evals   # use ";" on Windows
cd ../frontend && npm test && npm run build && npm run e2e
```

Integration tests need their own database per parallel run: set `WK_TEST_DB` to a name with `test` in it. It is dropped after the run.
