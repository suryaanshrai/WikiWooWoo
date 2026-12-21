# LangChain / LangGraph adoption plan

Status: draft v0.1 (2026-12-21). Inputs: `features.md` (sources and versions), `../00-frd/FRD.md`, `../00-frd/decisions-log.md` (D-02 FastAPI, D-03 prefer built-ins, D-04 Postgres for everything, D-11 clarification, D-14 resume, D-18 eval judging), `../09-sources/recommendation.md` (MediaWiki search, Parsoid HTML fetch). Pitfalls referenced by section number in `pitfalls.md`.

Illustrative pseudo-code only. Final API contracts, SQL and table names belong to `01-architecture/` and `02-backend/`.

## 1. Summary

1. Run the open-source `langgraph` library inside our FastAPI process. Do not use LangGraph Agent Server: self-hosting it needs an Enterprise plan, and the cloud version keeps runs and state outside the user's server and Postgres (D-04).
2. Build one custom `StateGraph` whose "decide" node is the agent and whose tools are explicit nodes (search, fetch, retrieve, answer, verify, judge). This is the "single tool-using agent loop" shape asked for in D-19, with budget counters, events and the clarification interrupt in places we control.
3. Use `AsyncPostgresSaver` on an `AsyncConnectionPool`, `durability="sync"`, `thread_id = run_id`. One thread per run.
4. Enforce NFR-3 with an idempotent budget ledger in Postgres, checked before every search and fetch. Graph state only mirrors the counts. Built-in limit middleware is not sufficient (it counts calls and has an open resume bug).
5. Clarification (FR-7) is `interrupt()` with a typed `response_schema`. While paused nothing runs, so the slot (NFR-1) is released by our dispatcher. Expiry is our sweeper, not LangGraph.
6. Live progress (FR-5) comes from our own `run_events` table written by nodes with idempotent event keys, pushed to the browser over FastAPI SSE with `Last-Event-ID` replay. LangGraph `messages` streaming is optional, for answer typing only.
7. Models through `init_chat_model("provider:model")`, per stage from config (FR-15), with `with_structured_output(method="json_schema")` and `with_fallbacks` on transient errors.
8. Retrieval: our own tables with raw pgvector SQL; LangChain text splitters and embeddings classes; skip `langchain-postgres`.
9. Tracing: LangSmith Cloud (Developer or Plus) with `run_id` / `user_id` metadata; token and cost metrics go to our tables from `usage_metadata`.

## 2. Use / skip / maybe

| Feature | Verdict | Reason | Req |
|---|---|---|---|
| `StateGraph` (Graph API) | **Use** | Explicit nodes for budget, events, interrupt placement | FR-2..FR-4, NFR-3 |
| `AsyncPostgresSaver` + `AsyncConnectionPool` | **Use** | Durable checkpoints in the primary Postgres; pool avoids the single-connection lock (`pitfalls.md` 3.1) | REL-1, REL-2 |
| `durability="sync"` | **Use** | Crash recovery needs the checkpoint before the next step; avoids the `"async"` memory-leak issue (`pitfalls.md` 3.6) | REL-2 |
| `interrupt()` + `Command(resume=...)` + `response_schema` | **Use** | Built-in pause and typed resume | FR-7, SEC-2 |
| `Send` fan-out for fetches | **Use** | Parallel fetch of up to 3 articles; branch-level failure isolation | FR-2, NFR-4 |
| Reducers (`Annotated[list, operator.add]`) | **Use** | Merge parallel branch results | FR-2 |
| `RetryPolicy` | **Use, narrowly** | Only on LLM nodes (idempotent). Not on search/fetch nodes: HTTP retries stay inside the unit (`09-sources`) | REL-3 |
| Node `timeout` / `TimeoutPolicy` | **Use** on async LLM nodes | Hard per-attempt cap; see `pitfalls.md` 5.3 for the retry overlap bug | REL-3, REL-5 |
| `error_handler` | **Use** | Turn exhausted failures into visible events and a graceful route | NFR-4 |
| `recursion_limit` + `RemainingSteps` | **Use** | Hard stop plus graceful answer before the stop | NFR-3, REL-5 |
| `RunControl` drain | **Use** | Clean stop on deploy, resume on the next process | REL-2, OPS-1 |
| `astream(..., version="v2")` | **Use** | Current stream format; v3 event streaming is deprecated | FR-5 |
| `get_stream_writer` / `custom` mode | **Skip** for durable events | In-memory only; events must survive crashes and be deduplicated (section 7) | FR-5, REL-2 |
| `messages` stream mode | **Maybe** | Only if we show the final answer typing live; not persisted | FR-5 |
| `init_chat_model` | **Use** | One factory for Claude, Gemini, OpenAI | FR-15 |
| `with_structured_output(method="json_schema")` | **Use** | Same native mode on all three providers | FR-3, FR-4, FR-7, FR-8 |
| `Runnable.with_fallbacks` | **Use** | Provider failover on 429 / 5xx / timeout | REL-3 |
| `InMemoryRateLimiter` | **Maybe** | Per process, counts requests only; useful if we hit provider RPM limits | REL-3 |
| `create_agent` + middleware | **Maybe (later)** | Less code, but counts tool calls not fetches, and `run_limit` resets on resume ([langchain#42536](https://github.com/langchain-ai/langchain/issues/42536)) | FR-3, NFR-3 |
| `HumanInTheLoopMiddleware` | **Skip** | Approves tool calls; our clarification is a free-form question | FR-7 |
| Subgraphs | **Skip** | One graph is small enough; subgraphs add namespace and resume complexity | |
| Functional API (`@task`) | **Skip** | Replay-order fragility on code changes (`pitfalls.md` 6.2) | |
| `DeltaChannel` | **Skip** | Beta; blocks `aprune(strategy="keep_latest")` | REL-1 |
| `EncryptedSerializer` | **Maybe** | DB is on our server; note it leaves primitive values in plaintext (open issue) | SEC-4 |
| `LANGGRAPH_STRICT_MSGPACK=true` | **Use** | Restrict checkpoint deserialization to known types | SEC-3 |
| Store (`AsyncPostgresStore`) | **Skip** | Shared collection needs relational constraints, dedupe and reset | FR-12, FR-13 |
| `langchain-postgres` `PGVectorStore` | **Skip (maybe later)** | Section 6 | FR-2 |
| `RecursiveCharacterTextSplitter` (token length) | **Use** | Size-limit section text into chunks | FR-2 |
| `HTMLSemanticPreservingSplitter` / `HTMLHeaderTextSplitter` | **Maybe** | `09-sources/extraction.md` already extracts sections from Parsoid HTML | FR-2 |
| `OpenAIEmbeddings` / `GoogleGenerativeAIEmbeddings` | **Use** | Pluggable embeddings (D-09) | FR-2 |
| LangGraph Agent Server (cloud or self-hosted) | **Skip** | Section 9 | |
| Agent Chat UI | **Skip** | Archived 2026-11-03, Next.js, chat-shaped | FR-5 |
| `@langchain/react` `useStream` | **Maybe (later)** | Needs Agent Streaming Protocol endpoints on our side | FR-5 |
| LangSmith tracing | **Use** | Zero infra; free tier covers early traffic | OBS-3 |
| LangSmith evaluators | **Skip** | Judging runs through Claude Code subagents (D-18, EVAL-3) | EVAL-3 |
| Langfuse self-hosted | **Maybe** | If traces must stay on our server | OBS-3, MU-1 |

## 3. Graph design

### 3.1 Nodes

| Node | Kind | Does | Budget | Events (examples) |
|---|---|---|---|---|
| `intake` | code | Load run config (models per stage, mode), set `flow_version` | none | `run.started` |
| `analyze` | LLM, structured | Ambiguity check, interpretations, grouped sub-queries (proposed design "Query Analyser") | none | `analysis.done` |
| `clarify` | `interrupt()` | Interactive mode only: ask the user to choose an interpretation | none | `clarification.requested`, `clarification.answered` |
| `decide` | LLM, structured | The agent step: choose `search(query)`, `fetch(page_ids)`, `retrieve`, or `answer`, given a state summary and remaining budget. Actions with zero budget are not offered | none | `decision` |
| `search` | code (tool) | Reserve a search unit, call MediaWiki search, store candidates (title, page id, extract) | 1 search | `search.started`, `search.done` / `search.failed` |
| `fetch_article` | code (tool), one per `Send` | Reuse from collection if acceptable (FR-12) or reserve a fetch unit, fetch, extract, chunk, embed, upsert under a per-article lock (NFR-2) | 0 (reused) or 1 fetch | `article.reused`, `article.added`, `fetch.failed` |
| `collect` | code, `defer=True` | Fan-in after fetch branches | none | |
| `retrieve` | code | Vector search per query group over the run's linked articles; optional cheap-model rerank | none | `retrieval.done` |
| `answer` | LLM, structured | Claims with chunk-id citations, gaps list | none | `answer.drafted` |
| `verify` | code | Every cited chunk id exists and was retrieved in this run; drop or flag unsupported claims (FR-4) | none | `verify.done` |
| `judge` | LLM, structured | Groundedness and sufficiency; route back to `decide` at most twice (proposed design) | none | `judge.verdict` |
| `finalize` | code | Persist answer, terminal status, outbox row in one transaction (FR-6, REL-4) | none | `run.completed` / `run.completed_with_gaps` |

### 3.2 Graph

```mermaid
flowchart TD
  S((START)) --> intake --> analyze
  analyze -->|ambiguous and interactive| clarify
  analyze -->|"clear, or ambiguous and non-interactive (FR-8)"| decide
  clarify -.->|"interrupt(): run paused, slot released"| clarify
  clarify -->|"Command(resume=choice) or expiry"| decide
  decide -->|"search, searches_left > 0"| search --> decide
  decide -->|"fetch, fetches_left > 0"| fan{{"Send per page_id"}}
  fan --> fetch_article --> collect --> retrieve
  decide -->|retrieve| retrieve --> decide
  decide -->|"answer, or budget spent, or remaining_steps low"| answer
  answer --> verify --> judge
  judge -->|"insufficient, judge_rounds < 2, budget left"| decide
  judge -->|"good enough, or rounds or budget spent"| finalize --> E((END))
```

Interrupt point: only `clarify`. Budget checks: inside `search` and `fetch_article` (authoritative, section 4) and in the `decide` router (advisory, hides spent actions). Loop guards: `judge_rounds`, `RemainingSteps`, `recursion_limit`, wall-clock timeout in the runner (REL-5).

### 3.3 State schema (illustrative)

```python
class ResearchState(TypedDict):
    run_id: str                                   # == thread_id
    flow_version: int                             # branch on it after behavior changes
    question: str
    interactive: bool                             # FR-7 vs FR-8
    models: dict[str, str]                        # stage -> "anthropic:...", frozen at intake (FR-15)
    interpretation: NotRequired[str | None]       # chosen or assumed meaning
    query_groups: NotRequired[list[list[str]]]
    searches_used: int                            # mirror of ledger, for prompts and routing
    fetches_used: Annotated[int, operator.add]    # parallel fetch branches add 0 or 1
    candidates: Annotated[list[Candidate], operator.add]   # page_id, title, short extract
    articles: Annotated[list[ArticleOutcome], operator.add]  # page_id, rev_id, added|reused|failed, reason
    evidence: list[str]                           # chunk ids only, never chunk text
    draft: NotRequired[Answer | None]
    judge_rounds: int
    remaining_steps: RemainingSteps
```

Rules: keep state small (ids and short extracts; article text lives in Postgres), every new field `NotRequired` (`pitfalls.md` 6.1), Pydantic models for nested items only if they are in the strict msgpack allow-list (`pitfalls.md` 4.2).

### 3.4 Wiring (illustrative)

```python
b = StateGraph(ResearchState)
b.add_node("analyze", analyze, retry_policy=RetryPolicy(max_attempts=2), timeout=60)
b.add_node("search", search)                  # no RetryPolicy: unit retries inside the HTTP client
b.add_node("fetch_article", fetch_article)    # catches its own errors -> ArticleOutcome(failed)
b.add_node("collect", collect, defer=True)
# ... other nodes
b.add_conditional_edges("decide", route_decision)   # returns "search" | [Send(...)] | "retrieve" | "answer"
graph = b.compile(checkpointer=checkpointer)
```

## 4. Budget enforcement (NFR-3)

Why not state alone: a node that crashes after its HTTP call but before its checkpoint re-runs on resume (`features.md` 1.3). State counters would not double-count, but the external call would happen twice. NFR-3 counts real work "across all stages, loops, retries and resumes".

Pattern: a Postgres ledger keyed by a deterministic unit key, reserved in its own committed transaction before the external call, holding the cached result after it.

| Unit | Key | Counts |
|---|---|---|
| Search | `(run_id, "search", ordinal)` with `ordinal = state.searches_used + 1` (same value on re-run, because state is the last checkpoint) | yes |
| Fetch | `(run_id, "fetch", page_id)` | yes, unless reused (FR-12) |
| Reuse | no ledger row | no |

```python
async def reserve(run_id, kind, key, limit=3) -> Reservation | None:
    # one transaction: insert ledger row ON CONFLICT DO NOTHING; if new, increment
    # runs.<kind>_used WHERE <kind>_used < limit; roll back if no row updated.
    # Existing row -> return it (re-run after crash): reuse its stored result if present.
```

- Parallel `Send` branches race on the same counter; the conditional `UPDATE ... WHERE used < 3` makes the cap hold under concurrency.
- HTTP retries inside one unit (timeouts, 429, 5xx per `09-sources`) do not create new units (REL-3).
- Failed fetch: whether it consumes budget is an open FRD question (NFR-4). The ledger supports both: delete the row on failure, or keep it.
- The UI budget display (NFR-3) reads `runs.searches_used` / `fetches_used`.

## 5. Interrupts, slots and expiry (FR-7, NFR-1, FR-14)

```mermaid
sequenceDiagram
  participant D as Dispatcher
  participant W as Runner
  participant G as Graph
  participant DB as Postgres
  D->>DB: claim next queued run (per-user and global caps)
  D->>W: start(run_id)
  W->>G: astream(input, thread_id=run_id)
  G-->>W: values part with interrupts
  W->>DB: status=awaiting_clarification, expires_at, release slot
  Note over W,G: nothing runs while paused
  DB-->>D: user reply stored, status=queued(resume)
  D->>W: resume(run_id, answer)
  W->>G: astream(Command(resume=answer))
  G-->>W: ... finalize
```

- Detect the pause from the `values` stream parts with `version="v2"` (`part["interrupts"]`) ([interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts.md)).
- `clarify` calls `interrupt({...choices...}, response_schema=ClarificationAnswer)` as its first statement, so the restart-from-node-start rule costs nothing.
- Validate the reply at the API boundary too (SEC-2): the graph-level schema check is a second line, and a node `RetryPolicy` can hide a typed-answer error ([langgraph#10127](https://github.com/langchain-ai/langgraph/issues/10127)); `clarify` gets no retry policy.
- Expiry: a sweeper resumes expired runs with `Command(resume={"expired": True})`; `clarify` then takes the FR-8 path (state the assumption) or the run is cancelled, per the FRD decision.
- Cancel while paused: mark `cancelled`; no graph call needed. Cancel while running: cancel the runner task; the last checkpoint stays for debugging until cleanup.
- A resumed run re-enters the FIFO queue; it does not jump the queue (open question below).

## 6. Retrieval and ingestion

- Chunking: `09-sources/extraction.md` turns Parsoid HTML into sections (heading path, anchor). Each section becomes a `Document` with that metadata, then `RecursiveCharacterTextSplitter.from_tiktoken_encoder(encoding_name="cl100k_base", chunk_size=512, chunk_overlap=64).split_documents(docs)` keeps overlap inside a section and keeps metadata ([markdown splitter](https://docs.langchain.com/oss/python/integrations/splitters/markdown_header_metadata_splitter), [splitters](https://docs.langchain.com/oss/python/integrations/splitters/index.md)). This resolves the proposed design's "512" as tokens; the 50-character overlap becomes 64 tokens. Final numbers belong to `05-performance/`.
- Embeddings: `OpenAIEmbeddings` or `GoogleGenerativeAIEmbeddings` behind LangChain's `Embeddings` interface (D-09). Store `embedding_model` and dimension with each chunk; a model change means re-embedding.
- Vector store: raw SQL on our own `chunks` table (`vector(n)` column + HNSW index) with psycopg and the `pgvector` Python adapter.

| Option | Pros | Cons |
|---|---|---|
| **Raw pgvector SQL (recommended)** | Same psycopg pool and transactions as article upsert and per-article lock (NFR-2); joins with run-article links (MU-1, FR-12); reset is plain SQL (FR-13); no extra driver stack | We write about 3 queries |
| `PGVectorStore` over our table | LangChain-native retriever, filters, index helpers | 0.0.x; adds asyncpg + SQLAlchemy; pins `pgvector<0.4`; open filter bugs (`features.md` 7.1); separate connections, so no shared transaction with ingestion |
| Legacy `PGVector` | Simple | Deprecated since 0.0.14 |

## 7. Streaming to the browser (FR-5, FR-9, FR-11)

- Nodes write domain events to `run_events(run_id, seq, event_key UNIQUE per run, type, payload, created_at)` with `ON CONFLICT DO NOTHING` on `(run_id, event_key)`, then `NOTIFY`. Event keys are deterministic (for example `search:2:done`), so a node re-run after a crash does not duplicate events (REL-2).
- The SSE endpoint (`fastapi.sse.EventSourceResponse`, FastAPI >= 0.135.0) sends rows with `seq > Last-Event-ID`, then follows `LISTEN` notifications; SSE `id:` = `seq`; comment keep-alives ([FastAPI SSE](https://fastapi.tiangolo.com/tutorial/server-sent-events/)).
- Why not stream `custom` parts straight to HTTP: the runner and the HTTP connection have different lifetimes (queue, reconnects, crash), and in-memory events between a node finishing and the runner consuming them can be lost.
- Optional: answer typing from `stream_mode="messages"` relayed live by the runner, tagged per node, not persisted. Mark judge and rerank models `"nostream"`.

## 8. Models and provider handling (FR-15, REL-3)

```python
def model_for(stage: str, state) -> Runnable:
    primary = init_chat_model(state["models"][stage], timeout=60, max_retries=2)
    fallback = init_chat_model(settings.fallback[stage], timeout=60, max_retries=1)
    return primary.with_structured_output(Schema, method="json_schema", include_raw=True) \
        .with_fallbacks([fallback.with_structured_output(Schema, method="json_schema", include_raw=True)],
                        exceptions_to_handle=TRANSIENT_ERRORS)
```

- Record the model that actually answered (from `include_raw` response metadata) for evals (FR-15, EVAL-1).
- Schemas: flat Pydantic models, all fields required (use `None`-able values, not defaults), no unions, enums as `Literal` (`pitfalls.md` 7).
- Do not send `temperature` / `top_p` to Claude models that reject non-defaults (`pitfalls.md` 7.1).
- Usage: read `usage_metadata` per call into per-run metrics (OBS-2). For OpenAI streaming calls set `stream_usage=True`.

## 9. Runtime and hosting choice

| Option | Verdict | Why |
|---|---|---|
| **FastAPI + open-source LangGraph (recommended)** | Use | MIT; our server and Postgres; per-user caps (NFR-1), `(user, request_id)` idempotency (NFR-2), API keys (SEC-1) are ours anyway |
| Agent Server on LangSmith Cloud | Skip | Runs and checkpoints live in LangChain's cloud (breaks D-04); serverless tier is for testing/internal; double-texting is per thread, not per request id |
| Self-hosted Agent Server | Skip | Enterprise plan and licence key; Kubernetes recommended for production; Redis required |

What we build instead of Agent Server features: run queue and slots (Postgres `FOR UPDATE SKIP LOCKED`), idempotent create (unique `(user_id, request_id)`), SSE with replay (section 7), cancel, wall-clock timeout, checkpoint cleanup (section 10). Owned by `01-architecture/`.

## 10. Checkpointer operations

- Create the pool and saver inside the FastAPI lifespan (same event loop as the graph). Pool kwargs: `autocommit=True`, `row_factory=dict_row`, `prepare_threshold=0` (direct connection) or `None` (behind PgBouncer transaction mode).
- Run `checkpointer.setup()` once in the migration step, not on every worker start (concurrent `setup()` race, `pitfalls.md` 3.3).
- Run config: `{"configurable": {"thread_id": run_id}, "recursion_limit": 60, "metadata": {"run_id": ..., "user_id": ...}, "tags": [...]}`, `durability="sync"`.
- Crash recovery: on startup and periodically, runs `running` with an expired lease are resumed with `astream(None, config)`. If the thread has no checkpoint (`EmptyInputError`), start again from the stored input; the ledger makes it safe.
- Deploy: on SIGTERM call `RunControl.request_drain()` for active runs; on `GraphDrained` put the run back at the head of the queue.
- Retention: on a terminal state call `aprune([run_id], strategy="keep_latest")` (history lives in `run_events` and the answer tables, FR-11); a nightly job calls `adelete_thread` after `CHECKPOINT_RETENTION_DAYS` (default 30).

## 11. Observability (OBS-1..3)

- LangSmith: `LANGSMITH_TRACING=true`, project per environment, `metadata={"run_id", "user_id", "stage"}`, tags for model and flow version ([observability](https://docs.langchain.com/oss/python/langgraph/observability.md)). Developer plan: 5k traces/month, 14-day retention; Plus $39/seat for 10k ([pricing](https://www.langchain.com/pricing)).
- Evals (D-18): the eval runner links each case to its trace URL; judging happens in Claude Code subagents, not LangSmith evaluators.
- Escape hatch: `langsmith[otel]` with `LANGSMITH_OTEL_ONLY=true` to send OTLP elsewhere, or Langfuse `CallbackHandler`.

## 12. Packages

Python 3.12 (LangGraph 1.3 and LangChain 1.5+ need >= 3.11). Pin majors in `pyproject.toml`; commit a lockfile (uv); upgrade deliberately, not by accident.

| Package | Constraint | Latest seen | Why |
|---|---|---|---|
| `langgraph` | `>=1.3.5,<2` | 1.3.5 | Graph runtime; timeouts, error handlers, drain need >= 1.2; `response_schema` >= 1.2.12 |
| `langgraph-checkpoint-postgres` | `>=3.3,<4` | 3.3.0 | Checkpointer |
| `langchain` | `>=1.7,<2` | 1.7.1 | `init_chat_model` |
| `langchain-core` | `>=1.9.4,<2` | 1.9.6 | Shared core; >= 1.7 changed tool-call streaming |
| `langchain-anthropic` | `>=1.9,<2` | 1.9.2 | Claude |
| `langchain-openai` | `>=1.8.8,<2` | 1.8.11 | OpenAI; 1.8.8 sends `strict: false` on Responses API |
| `langchain-google-genai` | `>=4.6,<5` | 4.6.0 | Gemini |
| `langchain-text-splitters` | `>=1.2,<2` | 1.2.0 | Chunking |
| `psycopg[binary,pool]` | `>=3.2,<4` | | Checkpointer and our SQL |
| `pgvector` | `>=0.5,<0.6` | 0.5.1 | Vector type adapter |
| `langsmith` | `>=0.18,<0.19` | 0.18.1 | Tracing (0.x: pin minor) |
| `fastapi` | `>=0.135` | | Native SSE (owned by `02-backend/`) |

Not installed: `langchain-postgres`, `langgraph-cli`, `langgraph-api`, `langchain-community`.

## Open questions

1. When a paused run is resumed after clarification, does it go to the back of the FIFO queue or get priority when a slot frees?
2. Should retrieval search only the run's linked articles, or the whole shared collection (which could cite articles the run never "added" or "reused" in the UI)?
3. How long should checkpoints be kept after a run ends: prune immediately, or keep full history for debugging for N days?
4. Can a collection reset (FR-13) run while runs are active? Chunk ids in a live run's state would point to deleted rows.
5. Is it acceptable that a crash in the middle of an LLM call re-runs that call (extra token cost, no budget impact)?

## Decisions needed

1. **Graph shape: how much is LLM-driven?**
   - A. One `decide` agent node that chooses search / fetch / retrieve / answer, plus fixed analyze, verify, judge (recommended: matches D-19, few LLM stages, budget enforced in tool nodes).
   - B. The proposed design's fixed pipeline (gather -> index -> analyse -> retrieve -> summarize -> judge), 6+ LLM stages.
   - C. `create_agent` with tools and limit middleware inside an outer graph.
2. **Where is NFR-3 enforced?**
   - A. Postgres ledger with deterministic unit keys, checked inside tool nodes; state mirrors counts (recommended).
   - B. State counters only (simpler; external calls can repeat after a crash).
   - C. `ToolCallLimitMiddleware(thread_limit=3)` (counts calls, not fetches; resume bug).
3. **How are live events produced?**
   - A. Nodes write idempotent rows to `run_events`; SSE replays from `Last-Event-ID` (recommended).
   - B. `get_stream_writer` custom events persisted by the runner (small loss window on crash).
   - C. Stream graph output straight to the HTTP client (no replay, no reconnect).
4. **Clarification expiry behavior (FR-7)?**
   - A. On expiry resume with `expired=True` and answer with a stated assumption, as in FR-8 (recommended: the user still gets a result).
   - B. Cancel the run.
   - C. Keep it paused forever (until cancelled).
5. **Checkpoint durability mode?**
   - A. `"sync"` (recommended: REL-2 guarantee; a few ms per step).
   - B. `"async"` (faster; can lose the latest step; open memory-leak issue).
   - C. `"exit"` (no mid-run recovery; breaks REL-2).
