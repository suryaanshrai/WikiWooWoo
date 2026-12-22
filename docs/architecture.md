# Architecture

An interactive version of the diagrams is served by the app itself at `/architecture`. To make a page again after a change in `docs/diagrams/<name>.json`: `node <archify>/bin/archify.mjs render <type> docs/diagrams/<name>.json backend/src/wikiwoowoo/templates/architecture/<name>.html --repo-root .` ([archify](https://github.com/tt-a1i/archify)), then `sed -i -E 's#/(blob|tree)/[0-9a-f]{40}#/\1/main#g'` on that page, so that its links follow `main`.

## Parts

| Part | Job |
|---|---|
| Browser app (`frontend/`) | Ask questions, watch a run live, read the answer with its sources |
| API (`backend/src/wikiwoowoo/api`) | Sign-in, chats, submitting questions, live event streams. It never calls a model or Wikipedia. |
| Worker (`backend/src/wikiwoowoo/worker`) | Picks queued runs, does the research, sends emails, runs the cleanup jobs |
| Postgres with pgvector | The only store: users, runs, queue, events, articles, passages with embeddings, checkpoints, emails |

The API and the worker are separate processes from one Docker image. They share nothing but the database, and `NOTIFY` wakes the other side when something changed. More than one worker can run; the limits below live in the database, so they still hold.

Outside services: Wikipedia (search and article HTML), a model provider (Anthropic, OpenAI or Google) for text and embeddings, an SMTP server for email.

## Life of a run

```mermaid
stateDiagram-v2
  [*] --> queued: question submitted
  queued --> running: a slot is free
  running --> awaiting_clarification: the question has several meanings
  awaiting_clarification --> queued: user replied
  running --> queued: worker stopped or crashed
  running --> completed
  running --> completed_with_gaps
  running --> failed
  queued --> cancelled
  running --> cancelled
  awaiting_clarification --> cancelled: cancelled, or no reply for 3 hours
```

1. **Submit.** The sender gives a question and a unique `request_id`. The same id with the same content returns the run that already exists; the same id with other content is refused with 409.
2. **Queue.** At most two runs are active in the whole service. A database lock makes "count the active runs, then start one" a single step, so two workers cannot both take the last slot. Users with fewer active runs go first, then the oldest question.
3. **Run.** The worker holds a lease on the run and renews it every 15 seconds. If the worker dies, the lease expires and another worker continues from the last checkpoint. After three crashes the run fails with a clear error.
4. **Finish.** The answer, the final status and the notification are saved in one transaction, so a finished run always has all three.

Every status change is an `UPDATE ... WHERE status = <expected>`. If someone else was faster, no row changes and nothing happens twice.

## How a question is researched

The research is a LangGraph graph. Each step is saved, so a restart repeats at most one step. The user picks one of two modes; the choice is saved in the account and stays until the user changes it.

In a chat, the first step also sees the earlier answered questions and rewrites a follow-up question so that it makes sense alone; a question of more than 300 characters is taken as it is. Every question is its own run, with its own 3 searches and 3 articles.

**Fast**

1. *Analyze*: what is asked, which articles are likely, is the question ambiguous?
2. *Search* Wikipedia once and *pick* up to two articles (three when three things are compared).
3. *Fetch, split and index* the articles, then *retrieve* the best passages.
4. *Write* the answer as a list of claims, each with the passages it rests on.
5. *Check citations* in code (see below).
6. If the draft says that something is missing, do one more round: search for the missing part, read another article, write again.

**Detailed** uses separate steps, each with its own prompt and model:

1. *Planner*: splits the question into up to six short sub-questions, for a pasted text about one per claim. The user sees them.
2. *Look up* (code, no model): finds passages for every sub-question in the stored articles. This runs again after each newly read article, and never otherwise.
3. *Researcher*: reads the passages, rates each sub-question as covered or not, and chooses to search, read an article or finish. Then back to step 2.
4. *Writer*, then the citation check in code.
5. *Judge*: a second model reviews the draft and can send the run back once to look for more evidence.

A long text is never used as one lookup. In fast mode, a question of more than 300 characters is split by the *Analyze* step, without an extra model call.

If a question has several clear meanings ("Mercury"), the run asks the user and gives up its slot while it waits. Senders that cannot answer set `interactive: false` and get a short answer for the two most likely meanings.

### Limits per run

At most 3 searches and 3 articles. Each is reserved in the `budget_ledger` table before the call goes out, under a fixed key. A retry or a restart finds the same key and does not pay again, and a database constraint rejects a fourth. A failed fetch does not use up an article, but a run stops after three failures. Model cost is reserved the same way, up to $0.50 per run.

### Articles

- An article is fetched once and shared by all runs. When two runs want the same article, one row in the database decides who fetches it; the other waits and reuses the result.
- Sections are split into passages of up to 512 tokens. A passage keeps its article title, section and source URL.
- Search over passages combines meaning (vectors) and exact words (Postgres full text), merged by rank.
- Articles expire after 7 days. An answer keeps its own copy of every cited passage, so old answers stay complete.
- The search request also brings the free lead image that Wikipedia shows for an article. Its address is stored with the article, also when a stored article is used again, and the browser loads it from `upload.wikimedia.org`. The picture links to its file page, which names the author and the licence.

### Citations

The model may only cite passages that were retrieved in this run. Code then checks every claim: the passage exists, belongs to this run, and contains the numbers, years and names in the claim. A claim that fails goes back to the writer once; if it still fails, it is removed and reported as a gap. The answer is shown only after this check.

## Live progress

Each step writes a row to `run_events` with a running number per run. The browser keeps one stream open (server-sent events). After a lost connection it sends the last number it saw and gets the rest, so nothing is missing or shown twice.

## Notifications

When a run finishes, open tabs of the user get a message and confirm it. Without a confirmation within 30 seconds, the app sends an email: five attempts in total, 1 minute, 5 minutes, 30 minutes and 6 hours apart. The run page shows the state: delivered in the browser, emailed, waiting for another attempt, or failed. The answer is saved before any of this starts, so it is always available.

## Research map

`GET /v1/map` returns the newest 50 answered questions of a user (or of one chat) with the articles they cite, their topics and their key claims. All of it is saved when a run finishes, so the map needs no model and no Wikipedia call. The browser places the nodes with `d3-force` and offers the same data as a list.

- **Related questions.** When a run finishes, the average vector of its cited passages is saved with the answer. Two questions are related when the cosine similarity of these vectors is at least 0.6; Postgres compares them. Questions that are all close to each other form a group, named after their most common topic.
- **Overview.** `POST /v1/map/overview` puts a request in `map_overviews`; the worker writes it from the saved answers with the `overview` model stage. Code drops every statement that names no known question. The cost is reserved and counted in `daily_spend` and saved with the overview. It uses no research slot.

## When something fails

| Failure | What happens |
|---|---|
| An article cannot be fetched | Shown in the run with the reason; the run goes on with the other evidence |
| Wikipedia is slow or limits us | All workers share one limiter (3 at a time, 150 per minute); the run shows "waiting for Wikipedia" |
| A model provider is down | The next model in the configured list takes over |
| The model returns broken output | One repair attempt, then the run fails with a clear message |
| A worker crashes | The run continues from its last checkpoint without repeating paid calls |
| The daily spend cap is reached | New questions are refused until 00:00 UTC; the operator gets an alert |

## Security

- Passwords are hashed with argon2id. Access tokens live 10 minutes; the refresh token is an HttpOnly cookie that changes on every use.
- Every query for private data filters by the signed-in user. Other users' runs answer with 404.
- Article text is untrusted. It is passed to models as marked data, the set of actions is fixed, and limits are enforced in code, so text in an article cannot make the app do anything else.
- Secrets are read from files, never from the repository, and are removed from logs.
