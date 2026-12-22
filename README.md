# WikiWooWoo

Ask a research question. The app decides which English Wikipedia articles to read, reads them, and answers with a source for every claim. You watch it work, and it tells you when it is done.

The task is described in [problem_statement.md](problem_statement.md).

## Try it

You need Docker and one API key. An OpenAI key alone is enough. A Gemini key alone also works if you set `EMBEDDING_MODEL=google_genai:gemini-embedding-001` in `.env`. An Anthropic key needs one of the other two beside it, because Anthropic has no embedding model. With more keys, the models of one provider take over when another one fails.

```bash
cp .env.example .env        # fill in at least one key
docker compose -f compose.dev.yaml --profile app up --build
```

| Address | What |
|---|---|
| http://localhost:8080 | The app |
| http://localhost:8080/architecture | Interactive architecture diagrams |
| http://localhost:8080/v1/docs | API reference |
| http://localhost:8025 | All emails the app sends (nothing leaves your machine) |

Sign up with any address, open the confirmation email at port 8025, and ask something. The article collection starts empty.

To send a question from another program, create a token under Settings:

```bash
curl http://localhost:8080/v1/runs \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"request_id": "my-id-1", "question": "Why was the Berlin Wall built?", "interactive": false}'
```

Sending the same `request_id` again returns the same run.

## How the requirements are met

| Requirement | Where to look |
|---|---|
| FR1 Accept questions with a unique request id | `backend/src/wikiwoowoo/api/routes/runs.py` |
| FR2 Choose, fetch and store articles | `backend/src/wikiwoowoo/agent`, `sources`, `indexing` |
| FR3 Decide if there is enough evidence, look further | `agent/fast_graph.py`, `agent/detailed_graph.py` |
| FR4 Sources for claims, and gaps | `agent/validator.py` |
| FR5 Live progress in the browser | `api/routes/streams.py`, `frontend/src/features/runs` |
| FR6 Notification with visible delivery state | `worker/emails.py`, `db/repos/notifications.py` |
| NFR1 At most two active runs | `db/repos`, one limit for the whole service |
| NFR2 Repeated submissions, overlapping ingestion | Unique `(user, request_id)`; one fetch per article in `indexing/pipeline.py` |
| NFR3 At most 3 searches and 3 articles per run | `db/repos/ledger.py`, reserved before each call |
| NFR4 A failed fetch is visible and not fatal | `agent/tools.py`, shown in the run's steps |

## Read more

- [Architecture](docs/architecture.md): parts, life of a run, how research works, failure handling
- [Decisions](docs/decisions.md): the main choices and why
- [Evals](docs/evals.md): how answer quality is measured
- [Deployment](deploy/README.md): running it on a server

## Work on it

Python 3.12 with [uv](https://docs.astral.sh/uv/), Node 24, Docker.

```bash
docker compose -f compose.dev.yaml up -d      # Postgres and a mail catcher

cd backend
uv sync
uv run pytest                                 # all backend tests, against real Postgres
uv run ruff check . ../evals

cd ../frontend
npm ci
npm test
npm run e2e                                   # real browser, API and worker, with a fake model
```

| Folder | Content |
|---|---|
| `backend/src/wikiwoowoo` | API, worker, research agent, command line |
| `frontend` | React app |
| `evals` | Questions, runner, scoring |
| `config` | Models per step, prices, settings template |
| `deploy` | Server guide, proxy examples, backup scripts |
| `loadtest` | Load scenarios |
