# WikiWooWoo

> **woo-woo** *(noun)*: a belief held without evidence. This app is here to reduce it, one cited claim at a time.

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

| Requirement | Where to look | Test |
|---|---|---|
| FR1 Accept questions with a unique request id | [`submit_run`](backend/src/wikiwoowoo/api/routes/runs.py) takes the request, [`submit_run`](backend/src/wikiwoowoo/db/repos/run_submission.py) checks and queues it | [runs API](backend/tests/integration/test_runs_api.py) |
| FR2 Choose, fetch and store articles | [`search_wikipedia`](backend/src/wikiwoowoo/agent/search_tools.py) and [`fetch_article`](backend/src/wikiwoowoo/agent/fetch_tool.py); [`extract_parsoid_html`](backend/src/wikiwoowoo/sources/extractor.py) gets the text, [`chunk_sections`](backend/src/wikiwoowoo/indexing/chunker.py) splits it, [`ensure_article`](backend/src/wikiwoowoo/indexing/pipeline.py) stores it | [ingestion](backend/tests/integration/test_ingest.py) |
| FR3 Decide if there is enough evidence, look further | Fast: the writer reports as gaps what the articles do not answer; one pass keeps it quick. Detailed: in [`decide`](backend/src/wikiwoowoo/agent/detailed_graph.py) a model picks search, read or finish | [fast](backend/tests/integration/test_agent_fast.py), [detailed](backend/tests/integration/test_agent_detailed.py) |
| FR4 Sources for claims, and gaps | [`validate_citations`](backend/src/wikiwoowoo/agent/validator.py) checks every claim in code; [`append_systemic_gaps`](backend/src/wikiwoowoo/agent/validator.py) adds what went wrong in the run | [citation check](backend/tests/unit/test_agent_validator.py) |
| FR5 Live progress in the browser | [`stream_run_events`](backend/src/wikiwoowoo/api/routes/streams.py) sends saved events, [`useRun`](frontend/src/features/runs/useRun.ts) receives them, [`RunBlock`](frontend/src/features/runs/RunBlock.tsx) shows them | [streams](backend/tests/integration/test_runs_streams.py), [browser](frontend/e2e/journeys.spec.ts) |
| FR6 Notification with visible delivery state | [`escalate_due_browser_notifications`](backend/src/wikiwoowoo/db/repos/notifications.py) queues an email if no open tab confirmed; [`dispatch_email_batch`](backend/src/wikiwoowoo/worker/emails.py) sends and retries; [`notificationText`](frontend/src/features/runs/RunBlock.tsx) shows the state | [delivery](backend/tests/integration/test_email_delivery.py) |
| NFR1 At most two active runs | [`admit_next_run`](backend/src/wikiwoowoo/db/repos/run_queue.py) counts and starts under one database lock, for the whole service | [two workers](backend/tests/integration/test_worker_runs.py) |
| NFR2 Repeated submissions, overlapping ingestion | [`_find_run_by_request_id`](backend/src/wikiwoowoo/db/repos/run_submission.py) returns the first run again; [`try_claim_article`](backend/src/wikiwoowoo/db/repos/collection.py) lets one run download, the others wait | [submissions](backend/tests/integration/test_runs_api.py), [ingestion](backend/tests/integration/test_ingest.py) |
| NFR3 At most 3 searches and 3 articles per run | [`reserve_search`](backend/src/wikiwoowoo/db/repos/tool_budget.py) and [`reserve_fetch`](backend/src/wikiwoowoo/db/repos/tool_budget.py) save a row before each call | [budget](backend/tests/integration/test_ledger.py), [restart after a crash](backend/tests/integration/test_worker_crash.py) |
| NFR4 A failed fetch is visible and not fatal | [`fetch_article`](backend/src/wikiwoowoo/agent/fetch_tool.py) never raises; [`_not_read`](backend/src/wikiwoowoo/agent/fetch_tool.py) adds the reason to the run's steps | [faults](backend/tests/integration/test_agent_faults.py) |

## Read the code in this order

One question, from the request to the notification. The paths are in `backend/src/wikiwoowoo`.

1. [`api/routes/runs.py`](backend/src/wikiwoowoo/api/routes/runs.py): `submit_run`: the request, and the 201 or 200 that tells a new run from a repeated one.
2. [`db/repos/run_submission.py`](backend/src/wikiwoowoo/db/repos/run_submission.py): `submit_run`: repeated ids, daily limits, then the row in the queue.
3. [`db/repos/run_queue.py`](backend/src/wikiwoowoo/db/repos/run_queue.py): `admit_next_run`: the lock and the limit of two active runs.
4. [`worker/runner.py`](backend/src/wikiwoowoo/worker/runner.py): `_execute_and_record_end`: lease, time limit, cancelling, errors.
5. [`agent/runner.py`](backend/src/wikiwoowoo/agent/runner.py): `AgentRunner.__call__`: starts the graph, or continues it from a checkpoint.
6. [`agent/fast_graph.py`](backend/src/wikiwoowoo/agent/fast_graph.py): the steps of Fast mode and the rules for what comes next. `detailed_graph.py` beside it has the same form.
7. [`agent/understanding.py`](backend/src/wikiwoowoo/agent/understanding.py): `analyze`, then [`agent/shared_nodes.py`](backend/src/wikiwoowoo/agent/shared_nodes.py): `write` and `finalize`: the steps both modes share.
8. [`agent/fetch_tool.py`](backend/src/wikiwoowoo/agent/fetch_tool.py): `fetch_article`: one article from the budget to the stored passages.
9. [`agent/validator.py`](backend/src/wikiwoowoo/agent/validator.py): `validate_citations`: which claims are kept, sent back or dropped.
10. [`db/repos/run_endings.py`](backend/src/wikiwoowoo/db/repos/run_endings.py): `complete_run`: answer, status and notification in one transaction.
11. [`worker/emails.py`](backend/src/wikiwoowoo/worker/emails.py): `dispatch_email_batch`: sending, and the waiting times between attempts.

## See what happened

```bash
docker compose -f compose.dev.yaml exec worker wikiwoowoo runs list       # newest runs; --status failed
docker compose -f compose.dev.yaml exec worker wikiwoowoo runs show <id>  # a unique beginning of the id is enough
```

- **One run:** `runs show` ([code](backend/src/wikiwoowoo/cli/runs.py)) prints every step, model call and article, and where time and money went. `--json` is for other tools.
- **Logs:** one JSON object per line, in `docker compose logs` and in the files `api.log` and `worker.log` in the folder `logs`. Lines about a run have its `run_id`.
- **Langfuse (optional):** put both Langfuse keys into `.env`; on a server they are the secret files `langfuse_public_key` and `langfuse_secret_key`. `LANGFUSE_BASE_URL` selects another region or your own server. Without both keys nothing is sent.
- **A trace** is one run: its graph steps, prompts and model replies, tokens, cost, searches, articles read and the answer. Only credentials are hidden, so questions and answers leave your machine.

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
