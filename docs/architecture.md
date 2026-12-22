# Architecture

An interactive version of the diagrams is served by the app itself at `/architecture`. After a change in `docs/diagrams/<name>.json`, make its page again with [archify](https://github.com/tt-a1i/archify):

```bash
page=backend/src/wikiwoowoo/templates/architecture/<name>.html
node <archify>/bin/archify.mjs render <type> docs/diagrams/<name>.json $page --repo-root .
# Links follow main, rows are not numbered like steps, and the header links back to the index.
sed -i -E \
  -e 's#/(blob|tree)/[0-9a-f]{40}#/\1/main#g' \
  -e 's#>0[1-9] / #>#g' \
  -e 's#<div class="pulse-dot"></div>#<a href="/architecture" style="flex:none;color:inherit;font-size:0.875rem;padding:0.5rem 0;white-space:nowrap">← All diagrams</a>#' \
  $page
```

## Parts

Page: [`/architecture/system`](http://localhost:8080/architecture/system). The API and the worker are separate processes from one Docker image. All logic is in these two; Postgres only stores. They never call each other: one saves a row and sends a `NOTIFY` signal, the other wakes up and reads the row. The API never calls a model or Wikipedia. More than one worker can run; the limits live in the database, so they still hold.

## Life of a run

Page: [`/architecture/run`](http://localhost:8080/architecture/run). Code: [`db/repos/run_submission.py`](../backend/src/wikiwoowoo/db/repos/run_submission.py), [`db/repos/run_queue.py`](../backend/src/wikiwoowoo/db/repos/run_queue.py), [`db/repos/run_endings.py`](../backend/src/wikiwoowoo/db/repos/run_endings.py).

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

- Every status change is an `UPDATE ... WHERE status = <expected>`. If someone else was faster, no row changes and nothing happens twice.
- Users with fewer active runs go first, then the oldest question. Plain age order would let one user take every free slot.
- The answer, the final status and the notification are saved in one transaction, so a finished run always has all three.

## How a question is researched

Page: [`/architecture/agents`](http://localhost:8080/architecture/agents). Code: [`agent/fast_graph.py`](../backend/src/wikiwoowoo/agent/fast_graph.py), [`agent/detailed_graph.py`](../backend/src/wikiwoowoo/agent/detailed_graph.py), [`agent/shared_nodes.py`](../backend/src/wikiwoowoo/agent/shared_nodes.py).

The research is a LangGraph graph. Each step is saved, so a restart repeats at most one step. The user picks fast or detailed mode; the choice is saved in the account.

- **Follow-up questions.** The first step also sees the earlier answered questions of the chat, with the gaps shown under the newest two, and rewrites a follow-up so that it makes sense alone. "Address the gaps" becomes a question for the missing facts. Every question is its own run, with its own limits.
- **Long questions.** A question of more than 300 characters is taken as it is and never used as one lookup. It is split into parts: in fast mode by the *Analyze* step, without an extra model call, in detailed mode by the *Planner*, about one part per claim.
- **Several meanings.** If a question is ambiguous ("Mercury"), the run asks the user and gives up its slot while it waits. Senders that cannot answer set `interactive: false` and get a short answer for the two most likely meanings.
- **Fast mode.** Two model calls: *Analyze* writes the search query and names up to two articles, *Write* answers. In between, code looks the titles up while it searches, and reads up to three articles at once: the named ones, then the best search results. If nothing is found, it searches once more for the bare subject. Passages are looked up with the question and with the search query, which names what the question only hints at. What the articles do not answer is reported as a gap.
- **Second look.** Only in detailed mode: a second model judges the draft and can send the run back once.

## Articles and citations

Page: [`/architecture/articles`](http://localhost:8080/architecture/articles). Code: [`indexing/pipeline.py`](../backend/src/wikiwoowoo/indexing/pipeline.py), [`retrieval/strategies.py`](../backend/src/wikiwoowoo/retrieval/strategies.py), [`agent/validator.py`](../backend/src/wikiwoowoo/agent/validator.py).

- Search over passages combines meaning (vectors) and exact words (Postgres full text), merged by rank.
- Articles expire after 7 days. A run keeps its own copy of the passages it found, so old answers stay complete.
- The model may only cite passages that were found in this run. Code drops every other label. A claim that states a fact and has no valid passage left is removed and reported as a gap. If more than 30% of such claims fail, the writer first tries once more. A summary sentence with a name or number that no source has is removed too; in detailed mode the writer first gets a chance to correct it.
- Numbers, years and names in a claim are compared with the cited text. In detailed mode the model that reviews the draft is told about a difference. Fast mode has no such model, so a number that is not in the cited passages is listed as a gap that asks the reader to check it. The claim stays, because often only the format differs.
- The search request also brings the free lead image of an article. The browser loads it from `upload.wikimedia.org`, and it links to its file page, which names the author and the licence.

## Limits

Page: [`/architecture/limits`](http://localhost:8080/architecture/limits). Code: [`db/repos/tool_budget.py`](../backend/src/wikiwoowoo/db/repos/tool_budget.py), [`db/repos/llm_costs.py`](../backend/src/wikiwoowoo/db/repos/llm_costs.py), [`sources/limiter.py`](../backend/src/wikiwoowoo/sources/limiter.py).

- At most 2 active runs in the whole service, and 3 searches and 3 article downloads per run. An article that is stored already needs no download.
- A search or download is reserved under a fixed key before the call goes out. After a restart the same key is found, so it does not count twice, and a database constraint rejects a fourth.
- A failed search counts. A failed download does not, but a run stops downloading after three failures.
- Model calls reserve their highest possible price, up to $0.50 per run by default. A call that is repeated after a crash is paid again and counted again.

## Live progress and notifications

Page: [`/architecture/live`](http://localhost:8080/architecture/live). Code: [`api/routes/streams.py`](../backend/src/wikiwoowoo/api/routes/streams.py), [`db/repos/events.py`](../backend/src/wikiwoowoo/db/repos/events.py), [`worker/emails.py`](../backend/src/wikiwoowoo/worker/emails.py).

- An event and its `NOTIFY` belong to one transaction. `NOTIFY` is only a wake-up: the API reads the events from the table, so a lost one causes a delay of a few seconds, not a gap.
- Events have a running number per run. After a lost connection the browser sends the last number it saw, so nothing is missing or shown twice.
- An email goes out only if no open tab confirms the notification within 30 seconds. After the fifth failed attempt, the run page shows that it could not be delivered. The answer is saved before any of this starts.

## Research map

`GET /v1/map` returns the newest 50 answered questions of a user (or of one chat) with the articles they cite, their topics and their key claims. All of it is saved when a run finishes, so the map needs no model and no Wikipedia call. The browser places the nodes with `d3-force` and offers the same data as a list.

- **Related questions.** When a run finishes, the average vector of its cited passages is saved with the answer. Two questions are related when the cosine similarity of these vectors is at least 0.6; Postgres compares them. Questions that are all close to each other form a group, named after the topic or article that most of them share.
- **Filter.** The map of all chats can be limited to some chats and to the last 7 or 30 days. The browser does this with the data it has, and suggests other chats with a similar answer.
- **Overview.** The user chooses what it covers: one subject (a group), some chats, or everything on the map, as a summary, a comparison or a timeline. `POST /v1/map/overviews` puts the ids of these questions in `map_overviews`; the worker writes it from the saved answers with the `overview` model stage. The same questions and kind are the same overview, so it is written once and then read. Code drops every statement that names no known question. The cost is reserved and counted in `daily_spend` and saved with the overview. It uses no research slot.

## When something fails

| Failure | What happens |
|---|---|
| An article cannot be fetched | Shown in the run with the reason; the run goes on with the other evidence |
| Wikipedia is slow or limits us | All workers share one limiter (3 at a time, 150 per minute); the run shows "waiting for Wikipedia" |
| A model provider is down | The next model in the configured list takes over |
| The model returns broken output | One repair attempt, then the run fails with a clear message |
| A worker crashes | Its lease ends after 60 seconds and any worker goes on from the last saved step; after three starts the run fails |
| The daily spend cap is reached | New questions are refused until 00:00 UTC; the operator gets an alert |

## Security

- Passwords are hashed with argon2id. Access tokens live 10 minutes; the refresh token is an HttpOnly cookie that changes on every use. The old one works for 30 more seconds, in case a reload lost the reply; used later, it ends the session as stolen.
- Every query for private data filters by the signed-in user. Other users' runs answer with 404.
- Article text is untrusted. It is passed to models as marked data, the set of actions is fixed, and limits are enforced in code, so text in an article cannot make the app do anything else.
- Secrets are read from files, never from the repository, and are removed from logs.
