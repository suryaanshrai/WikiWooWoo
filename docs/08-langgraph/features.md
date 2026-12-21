# LangChain / LangGraph features relevant to WikiWooWoo

Status: draft v0.1 (2026-12-21). Owner: wave 1, LangGraph research. Companion docs: `adoption-plan.md` (what we use and how), `pitfalls.md` (what bites).

Every API claim below links to the source it was read from on 2026-12-21. Versions are the latest on PyPI / npm on that date unless stated. Requirement IDs refer to `../00-frd/FRD.md`.

## 0. Versions checked (2026-12-21)

| Package | Latest | Python | Notes | Source |
|---|---|---|---|---|
| `langgraph` | 1.3.5 | >=3.11 | Depends on `langgraph-checkpoint>=4.4.1,<5`, `langgraph-prebuilt>=1.2,<1.3`, `langgraph-sdk>=0.4.16,<0.5`, `langchain-core>=1.4.7,<2` | [PyPI JSON](https://pypi.org/pypi/langgraph/json) |
| `langgraph-checkpoint` | 4.4.1 | | Base saver + `JsonPlusSerializer` (ormsgpack) | [PyPI JSON](https://pypi.org/pypi/langgraph-checkpoint/json) |
| `langgraph-checkpoint-postgres` | 3.3.0 (2026-12-10) | | Needs `psycopg>=3.2`, `psycopg-pool>=3.2` | [PyPI JSON](https://pypi.org/pypi/langgraph-checkpoint-postgres/json) |
| `langchain` | 1.7.1 | >=3.11 | `create_agent`, middleware, `init_chat_model`; depends on `langgraph>=1.3.2,<1.4` | [PyPI JSON](https://pypi.org/pypi/langchain/json) |
| `langchain-core` | 1.9.6 | >=3.11 | Messages, tools, runnables, `with_fallbacks` | [PyPI JSON](https://pypi.org/pypi/langchain-core/json) |
| `langchain-anthropic` | 1.9.2 | >=3.11 | `anthropic>=0.120.0` | [PyPI JSON](https://pypi.org/pypi/langchain-anthropic/json) |
| `langchain-openai` | 1.8.11 | | `openai>=2.45.0`, `tiktoken` | [PyPI JSON](https://pypi.org/pypi/langchain-openai/json) |
| `langchain-google-genai` | 4.6.0 | | `google-genai>=3.7.0` (rewritten on the consolidated GenAI SDK in 4.0.0) | [PyPI JSON](https://pypi.org/pypi/langchain-google-genai/json), [changelog](https://docs.langchain.com/oss/python/releases/changelog.md) |
| `langchain-text-splitters` | 1.2.0 | | Only depends on `langchain-core` | [PyPI JSON](https://pypi.org/pypi/langchain-text-splitters/json) |
| `langchain-postgres` | 0.0.19 (2026-10-06) | | Pre-1.0. Pins `pgvector<0.4` (Python package is at 0.5.1), pulls `asyncpg` + `sqlalchemy[asyncio]` | [PyPI JSON](https://pypi.org/pypi/langchain-postgres/json), [pgvector PyPI](https://pypi.org/pypi/pgvector/json) |
| `langsmith` | 0.18.1 | | `otel` extra available | [PyPI JSON](https://pypi.org/pypi/langsmith/json) |
| `@langchain/react` (npm) | 2.1.1 | | MIT; peer `react ^18 \|\| ^19`; depends on `@langchain/langgraph-sdk` 1.18.3 | [npm](https://registry.npmjs.org/@langchain/react/latest) |

Release policy: LangChain 1.x and LangGraph 1.x follow semver; minor releases are meant to be non-breaking; deprecated features are removed only in a major release; LangChain 1.0 / LangGraph 1.0 are LTS until 2.0 ships ([release policy](https://docs.langchain.com/oss/python/release-policy.md)). In practice minors have shipped behavior changes (see `pitfalls.md` section 1).

## 1. Persistence: checkpointers and threads

### 1.1 `AsyncPostgresSaver` (and `PostgresSaver`)

- **What it does.** Saves the graph state of a thread as a checkpoint after each super-step, so a run can be resumed, inspected or replayed. `AsyncPostgresSaver` is the asyncio variant for `.ainvoke` / `.astream` ([checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers.md)).
- **Package / version.** `langgraph-checkpoint-postgres` 3.3.0, import `from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver`.
- **Setup.** Call `setup()` once to create tables and run its migrations ([README](https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint-postgres)). Tables created: `checkpoint_migrations`, `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`; indexes are created with `CREATE INDEX CONCURRENTLY`, so `setup()` must run outside a transaction ([base.py](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/base.py)).
- **Connections.** Your own connection or pool must use `autocommit=True` and `row_factory=dict_row`; without `dict_row` you get `TypeError: tuple indices must be integers or slices, not str` ([README](https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint-postgres)). `from_conn_string(conn_string, *, pipeline=False, serde=None)` opens one `AsyncConnection` with `autocommit=True, prepare_threshold=0, row_factory=dict_row` ([aio.py source](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/aio.py)). With a single connection the saver serializes every operation behind an `asyncio.Lock`; with an `AsyncConnectionPool` it skips the lock (same source). The saver records the running event loop at construction (`self.loop = asyncio.get_running_loop()`), and its sync methods raise `asyncio.InvalidStateError` if called from that loop (same source).
- **Thread id.** Runs are scoped by `{"configurable": {"thread_id": ...}}`; keep `thread_id` under 255 characters with Postgres ([persistence](https://docs.langchain.com/oss/python/langgraph/persistence)). `checkpoint_ns` is `""` for the root graph and `"node:uuid"` for subgraphs ([checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers.md)).
- **State access.** `get_state` / `aget_state` (latest `StateSnapshot`: `values`, `next`, `config`, `metadata`, `created_at`, `parent_config`, `tasks`), `get_state_history`, `update_state` (writes a new checkpoint, reducers apply) ([checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers.md)).
- **Pending writes.** Each node's output is stored as a task write when that node finishes. If a sibling in the same super-step fails, the successful nodes' writes are kept and they do not re-run on resume (same source; also [control flow](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow.md)).
- **Cleanup.** `adelete_thread(thread_id)` deletes rows in all three tables; `aprune(thread_ids, strategy="keep_latest" | "delete")` keeps only the latest checkpoint or deletes; `keep_latest` raises `NotImplementedError` for threads that use `DeltaChannel` ([aio.py source](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/aio.py)). There is no built-in TTL in the open-source saver; TTL is an Agent Server feature, and the docs suggest a cron job pruning old checkpoints ([persistence](https://docs.langchain.com/oss/python/langgraph/persistence), [KB: checkpointers and TTL](https://kb.langchain.com/articles/6253531756-understanding-checkpointers-databases-api-memory-and-ttl)).
- **Serialization.** Default `JsonPlusSerializer` (ormsgpack + JSON); `pickle_fallback=True` for exotic types; `EncryptedSerializer.from_pycryptodome_aes()` reads `LANGGRAPH_AES_KEY` ([checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers.md)). Set `LANGGRAPH_STRICT_MSGPACK=true` or pass `allowed_msgpack_modules` to restrict deserialization to known types ([README](https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint-postgres)).
- **Requirements covered.** REL-1, REL-2, FR-7 (interrupts need a checkpointer), NFR-3 (completed work is not redone on resume).
- **Gotchas.** See `pitfalls.md` sections 3 and 4: pool vs single connection, concurrent `setup()` race, pipeline mode behind PgBouncer, `EncryptedSerializer` leaving primitive values in plaintext (open issue), U+0000 in strings.

### 1.2 Durability modes

- **What it does.** `durability=` on `invoke` / `stream` / `astream` controls when checkpoints are written: `"exit"` (only at the end: no mid-run recovery), `"async"` (written while the next step runs; a crash can lose the latest checkpoint), `"sync"` (written before the next step starts) ([checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers.md)).
- **Edge case from the docs.** Before the first durable checkpoint, a crashed thread is "indistinguishable from a thread that was never invoked": `get_tuple()` returns `None` and `invoke(None, config)` raises `EmptyInputError`. The docs recommend recording admission outside the checkpointer, for example an outbox row (same source).
- **Requirements covered.** REL-1, REL-2.

### 1.3 Resume after crash or deploy

- **How.** Re-invoke the graph with input `None` and the same `thread_id`: `graph.astream(None, config)`. Completed super-steps and completed parallel tasks are not re-run; the node that was running when the process died re-runs from its start ([fault tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance.md), [control flow](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow.md)).
- **Graceful drain (`langgraph>=1.2`).** Pass `control=RunControl()` to `invoke` / `stream`; `request_drain(reason)` stops at the next super-step boundary, saves the checkpoint and raises `GraphDrained`; resume later with `invoke(None, config)`. Drain does not cancel running asyncio tasks ([fault tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance.md)).
- **What resume does NOT do.** It does not make side effects exactly-once. Retries and re-runs are at-least-once; the docs require a stable idempotency key derived from durable state, and say a missing acknowledgement means "unknown", not "did not happen" (same source).
- **Requirements covered.** REL-2, NFR-3 (only if budget spending is idempotent, see `adoption-plan.md` section 4), REL-5.

### 1.4 Graph changes vs in-flight threads

- The latest deployed graph applies to every thread, including resumed ones. Renaming or removing a node or state key can break paused threads; edge changes between existing nodes are safe; add new state fields as `NotRequired` ([backward compatibility](https://docs.langchain.com/oss/python/langgraph/backward-compatibility.md)).
- **Requirements covered.** REL-2, OPS-1 (deploys while runs are paused in `awaiting_clarification`).

## 2. Interrupts (human in the loop)

- **What it does.** `interrupt(value, response_schema=None)` inside a node pauses the graph and saves state; resume with `Command(resume=answer)` on the same `thread_id`; the resume value becomes the return value of `interrupt()` ([interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts.md)).
- **Output shape.** With `version="v2"`, `invoke` returns `GraphOutput` with `.value` and `.interrupts` (each has `.value`, `.id`, `.response_schema`); stream `values` parts carry `interrupts`. v1 uses `result["__interrupt__"]` (same source).
- **Typed answers (`langgraph>=1.2.12`).** `response_schema` accepts Pydantic, TypedDict, dataclass or JSON Schema; Pydantic/TypedDict/dataclass answers are validated on resume and raise `pydantic.ValidationError` if invalid; retry with the same `thread_id` (same source).
- **Rules.** The node restarts from its beginning on resume, so code before `interrupt()` must be idempotent; never wrap `interrupt()` in a bare `try/except Exception`; multiple interrupts in one node are matched by position; values must be serializable; prefer one `interrupt()` per node and loop via edges (same source).
- **Parallel branches.** Parallel nodes that interrupt pause together; resume all with `Command(resume={interrupt_id: value, ...})` (same source).
- **Timeouts.** None built in: the graph "waits indefinitely" until resumed (same source). Expiry is our scheduler's job.
- **Slots.** While interrupted, nothing executes: the `astream` call returns. Releasing the NFR-1 slot is therefore purely our bookkeeping (see `adoption-plan.md` section 5).
- **Static breakpoints** (`interrupt_before` / `interrupt_after`) are for debugging only (same source).
- **Requirements covered.** FR-7, FR-14 (cancel while paused), NFR-1 (slot release), FR-8 (non-interactive path is a normal branch, no interrupt).

## 3. Streaming

- **Modes** ([streaming](https://docs.langchain.com/oss/python/langgraph/streaming.md)): `values` (full state per step), `updates` (per-node deltas), `messages` (LLM token chunks as `(chunk, metadata)`, metadata includes `langgraph_node` and `tags`), `custom` (anything sent through `get_stream_writer()`), `checkpoints`, `tasks`, `debug`. A `tools` mode exists from `langgraph>=1.2.25` with `tool-started` / `tool-output-delta` / `tool-finished` / `tool-error` events ([event-streaming migration](https://docs.langchain.com/oss/python/migrate/event-streaming.md)).
- **v2 format (`langgraph>=1.1`).** `astream(..., version="v2")` yields `StreamPart` dicts `{type, ns, data}` (types in `langgraph.types`); `subgraphs=True` adds namespaces in `ns` ([streaming](https://docs.langchain.com/oss/python/langgraph/streaming.md)).
- **Deprecated path.** `astream_events(..., version="v3")` event streaming on graphs and agents (beta in `langgraph` 1.2) is deprecated in `langchain` 1.7.0; use `astream(..., version="v2")` with stream modes instead ([migration](https://docs.langchain.com/oss/python/migrate/event-streaming.md), [changelog](https://docs.langchain.com/oss/python/releases/changelog.md)).
- **Custom events.** `from langgraph.config import get_stream_writer`; `writer({...})` inside nodes or tools; requires `stream_mode` to include `"custom"`. The Python <3.11 async caveat does not apply to us (we need 3.11+ anyway) ([streaming](https://docs.langchain.com/oss/python/langgraph/streaming.md)).
- **Hiding tokens.** Tag a model with `"nostream"` to keep its tokens out of `messages` mode ([streaming](https://docs.langchain.com/oss/python/langgraph/streaming.md)).
- **SSE bridge.** LangGraph has no SSE server in the open-source library; FastAPI has native SSE since 0.135.0: `EventSourceResponse` and `ServerSentEvent` (with `id`, `event`, `retry`, comments for keep-alive) from `fastapi.sse` ([FastAPI SSE tutorial](https://fastapi.tiangolo.com/tutorial/server-sent-events/), [reference](https://fastapi.tiangolo.com/reference/sse/)). Replay for reconnecting clients is not provided by LangGraph (Agent Server has rejoin, see section 8); we persist events and replay from `Last-Event-ID`.
- **Requirements covered.** FR-5, FR-9 (stream is also the notification channel), FR-11 (persisted events double as history).

## 4. Models: provider abstraction, tool calling, structured output

### 4.1 `init_chat_model`

- **What it does.** One factory for all providers: `init_chat_model("anthropic:<model>")`, `"google_genai:<model>"`, `"openai:<model>"`; params `model`, `model_provider`, `configurable_fields`, `config_prefix`, `temperature`, `timeout`, `max_retries`, `max_tokens`, `api_key`, `base_url`, `profile` ([models](https://docs.langchain.com/oss/python/langchain/models.md)). Package `langchain` 1.7.1 plus the provider package.
- **Runtime-configurable models.** `configurable_fields=("model", "model_provider", ...)` lets a run pick its model through `config["configurable"]` ([models](https://docs.langchain.com/oss/python/langchain/models.md)). Fits FR-15 (per-stage model, recorded per run).
- **Retries.** Default `max_retries` differs by integration: 2 for `ChatOpenAI` and `ChatAnthropic`, 6 for `ChatGoogleGenerativeAI` (same source).
- **Rate limiting.** `InMemoryRateLimiter(requests_per_second, check_every_n_seconds, max_bucket_size)` via `rate_limiter=`; per process, counts requests not tokens (same source).
- **Usage.** `AIMessage.usage_metadata`; `get_usage_metadata_callback()` aggregates by model name (same source). OpenAI needs `stream_usage=True` to report usage while streaming ([ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai.md)).
- **Profiles (beta).** `model.profile` exposes `max_input_tokens`, `tool_calling`, `structured_output`, etc. ([models](https://docs.langchain.com/oss/python/langchain/models.md)).
- **Requirements covered.** FR-15, REL-3, OBS-2.

### 4.2 Tool calling

- `bind_tools(tools, tool_choice=..., parallel_tool_calls=...)`; `tool_choice="any"` forces some tool; `parallel_tool_calls=False` supported by OpenAI and Anthropic ([models](https://docs.langchain.com/oss/python/langchain/models.md)). `strict=True` exists for Anthropic ([ChatAnthropic](https://docs.langchain.com/oss/python/integrations/chat/anthropic.md)) and OpenAI (strict schemas cannot contain optional arguments) ([ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai.md)).
- Gemini 3+ returns thought signatures on tool calls (stored in `additional_kwargs["__gemini_function_call_thought_signatures__"]`); they must be sent back with the tool results or the API may return 4xx; never rebuild the `AIMessage` from text ([ChatGoogleGenerativeAI](https://docs.langchain.com/oss/python/integrations/chat/google_generative_ai.md)).
- **Requirements covered.** FR-2, FR-3.

### 4.3 Structured output

- `with_structured_output(schema, method="json_schema" | "function_calling" | "json_mode", include_raw=...)` ([models](https://docs.langchain.com/oss/python/langchain/models.md)). Defaults differ: OpenAI and Anthropic default to function calling unless `method="json_schema"` is passed ([ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai.md), [ChatAnthropic](https://docs.langchain.com/oss/python/integrations/chat/anthropic.md)); Gemini defaults to `json_schema` ([ChatGoogleGenerativeAI](https://docs.langchain.com/oss/python/integrations/chat/google_generative_ai.md)).
- Refusals raise `ModelRefusalError` for OpenAI, Anthropic and Gemini ([models](https://docs.langchain.com/oss/python/langchain/models.md)).
- In `create_agent`, `response_format` accepts `ToolStrategy(schema, handle_errors=True)` or `ProviderStrategy(schema, strict=None)`; errors `StructuredOutputValidationError`, `MultipleStructuredOutputsError` ([structured output](https://docs.langchain.com/oss/python/langchain/structured-output.md)).
- **Requirements covered.** FR-4 (answer with claims and citation ids), FR-7 / FR-8 (ambiguity detection), FR-3 (sufficiency judgment).

### 4.4 Fallbacks and retries at the model level

- `Runnable.with_fallbacks(fallbacks, *, exceptions_to_handle=(Exception,), exception_key=None)` in `langchain-core` ([reference](https://reference.langchain.com/python/langchain-core/runnables/base/Runnable/with_fallbacks)).
- In agents: `ModelFallbackMiddleware` with parameters `first_model`, `additional_models`, `fallback_on` (`fallback_on` needs `langchain>=1.6.0`), `ModelRetryMiddleware`, `ToolRetryMiddleware` (`max_retries=2`, `backoff_factor=2.0`, `initial_delay=1.0`, `max_delay=60.0`, `jitter=True`) ([built-in middleware](https://docs.langchain.com/oss/python/langchain/middleware/built-in.md)).
- **Requirements covered.** REL-3, FR-15.

## 5. Graph-level reliability controls

| Feature | API (version) | What it gives | Req | Source |
|---|---|---|---|---|
| Node retry | `add_node(..., retry_policy=RetryPolicy(max_attempts=3, initial_interval=0.5, backoff_factor=2.0, max_interval=128.0, jitter=True, retry_on=default_retry_on))` | Re-runs the whole node. Default `retry_on` skips `ValueError`, `TypeError`, `RuntimeError`, `OSError` and others; for `httpx` / `requests` retries only 5xx | REL-3 | [fault tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance.md) |
| Node timeout | `add_node(..., timeout=...)` or `TimeoutPolicy(run_timeout, idle_timeout, refresh_on)` (`langgraph>=1.2`, async nodes only) | Raises `NodeTimeoutError` (retryable by default); failed-attempt writes cleared | REL-3, REL-5 | same |
| Error handler | `add_node(..., error_handler=fn)` (`langgraph>=1.2`) | Runs after retries are exhausted; returns `Command(update=, goto=)`; failure provenance is checkpointed | NFR-4 | same |
| Graph defaults | `set_node_defaults(retry_policy=, error_handler=, timeout=, cache_policy=)` | Applies to all nodes; not inherited by subgraphs | REL-3 | same |
| Attempt info | `runtime.execution_info.node_attempt`, `run_id`, `thread_id`, `checkpoint_id`, `task_id` | Idempotency keys, attempt-aware logic | REL-2, OBS-1 | same |
| Recursion limit | `config={"recursion_limit": N}` -> `GraphRecursionError`; counts super-steps | Hard stop for loops | NFR-3, REL-5 | [control flow](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow.md) |
| `RemainingSteps` | `remaining_steps: RemainingSteps` in state | Route to a graceful answer before the limit | NFR-3 | same |
| `max_concurrency` | top-level config key | Caps parallel tasks inside one run (not across runs) | NFR-1 (partial) | same |
| Deferred node | `add_node(n, defer=True)` | Runs after all pending branches finish | fan-in after Send | same |
| Graceful drain | `RunControl` / `GraphDrained` (`langgraph>=1.2`) | Clean stop on deploy | REL-2, OPS-1 | [fault tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance.md) |

`create_agent` sets its own recursion limit to 9,999 steps; the docs recommend a lower `recursion_limit` or `ModelCallLimitMiddleware` in production ([agents](https://docs.langchain.com/oss/python/langchain/agents.md)).

## 6. Agent construction options

### 6.1 `create_agent` + middleware (LangChain 1.x)

- **What it does.** A tool-calling loop compiled to a LangGraph graph: `create_agent(model, tools, system_prompt, response_format, middleware, checkpointer, state_schema, context_schema, name)` ([agents](https://docs.langchain.com/oss/python/langchain/agents.md)). `create_react_agent` from `langgraph.prebuilt` is deprecated in its favor (`prompt=` became `system_prompt=`) ([LangGraph v1 migration](https://docs.langchain.com/oss/python/migrate/langgraph-v1.md)).
- **Budget-like middleware.** `ToolCallLimitMiddleware(tool_name=, thread_limit=, run_limit=, exit_behavior="continue" | "error" | "end")` and `ModelCallLimitMiddleware(thread_limit=, run_limit=, exit_behavior="end" | "error")`; thread limits need a checkpointer ([built-in middleware](https://docs.langchain.com/oss/python/langchain/middleware/built-in.md)). Open bug: `run_limit` resets on every interrupt resume ([langchain#42536](https://github.com/langchain-ai/langchain/issues/42536)).
- **Other relevant middleware.** `HumanInTheLoopMiddleware` (tool-call approval, not free-form clarification), `ModelFallbackMiddleware`, `ModelRetryMiddleware`, `ToolRetryMiddleware`, `ToolErrorMiddleware` (`langchain>=1.3.14`), `ModelRefusalMiddleware` (`>=1.4.9`), `SummarizationMiddleware`, `ContextEditingMiddleware`, `PIIMiddleware` (same source).
- **Embedding as a node.** A compiled agent used as a node needs `subgraphs=True` to stream its tokens ([streaming](https://docs.langchain.com/oss/python/langgraph/streaming.md)).
- **Requirements covered.** FR-2, FR-3, REL-3; NFR-3 only partially (counts calls, not successful fetches; resume bug above).

### 6.2 Custom `StateGraph`

- **What it does.** Explicit nodes, edges, conditional routing, reducers (`Annotated[list, operator.add]`), `Command(update=, goto=)` for update-and-route, `Command(graph=Command.PARENT)` from subgraphs ([Send and Command](https://docs.langchain.com/oss/python/langgraph/graph-api-send-command.md)).
- **Requirements covered.** All agent FRs; gives exact control over NFR-3 counters, events (FR-5) and interrupt placement (FR-7).

### 6.3 `Send` (map-reduce)

- **What it does.** A conditional edge returns `[Send("fetch_article", {"title": t}) for t in titles]`; each runs in parallel with its own input; results merge through a reducer ([Send and Command](https://docs.langchain.com/oss/python/langgraph/graph-api-send-command.md)). A `Send` can carry its own `timeout=` ([fault tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance.md)).
- **Super-step semantics.** The super-step is transactional for state: if any branch raises, none of that super-step's updates apply, but completed branches' writes are saved and not re-run on resume ([control flow](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow.md)). External side effects of completed branches (DB rows, budget reservations) still happened.
- **Requirements covered.** FR-2 (parallel fetches), NFR-4 (one failed fetch does not block others if the branch catches its own errors).

### 6.4 Subgraphs

- Each subgraph has its own checkpoint namespace; parents may not see subgraph updates immediately; on resume after an interrupt in a subgraph, both the parent node and the subgraph node re-run from their starts ([persistence](https://docs.langchain.com/oss/python/langgraph/persistence), [interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts.md)). Node defaults are not inherited by subgraphs ([fault tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance.md)).

### 6.5 Functional API (`@entrypoint`, `@task`)

- Tasks cache their results in the checkpoint, so replay after a crash skips completed tasks; but adding, removing or reordering `@task` / `interrupt` calls before the resume point can match cached results to the wrong call ([backward compatibility](https://docs.langchain.com/oss/python/langgraph/backward-compatibility.md)). Open issue: node retry re-runs a completed `@task` ([langgraph#9749](https://github.com/langchain-ai/langgraph/issues/9749)).

## 7. Retrieval building blocks

### 7.1 Vector store: `langchain-postgres`

- **`PGVectorStore` (v2) is the recommended class; `PGVector` is deprecated since 0.0.14** ([repo README](https://github.com/langchain-ai/langchain-postgres)). MIT license (same source).
- **Setup.** `PGEngine.from_connection_string(url=...)` or `PGEngine.from_engine(engine=AsyncEngine)`; async URL `postgresql+asyncpg://...` (use `ssl=require`, not `sslmode`); `await engine.ainit_vectorstore_table(table_name, vector_size, schema_name="public", metadata_columns=[Column("len", "INTEGER")], id_column=..., store_metadata=...)`; it runs `CREATE EXTENSION IF NOT EXISTS vector` itself ([PGVectorStore docs](https://docs.langchain.com/oss/python/integrations/vectorstores/pgvectorstore.md)).
- **Existing table.** `PGVectorStore.create(engine, table_name, embedding_service, id_column=, content_column=, embedding_column=, metadata_columns=[...], metadata_json_column=)` maps onto a table we own (same source).
- **Filters.** `$eq $ne $lt $lte $gt $gte $in $nin $between $exists $like $ilike $and $or`; filtering targets real metadata columns (same source).
- **Indexes.** `aapply_vector_index(HNSWIndex(name=...))`, `IVFFlatIndex(lists=...)`, `areindex`, `adrop_vector_index` from `langchain_postgres.v2.indexes` (same source).
- **Hybrid search.** `HybridSearchConfig(fusion_function=reciprocal_rank_fusion)` combines vector and Postgres full-text search ([README](https://github.com/langchain-ai/langchain-postgres)).
- **Async.** Every sync method has an async twin (`aadd_documents`, `asimilarity_search`, `adelete`) (same sources).
- **Open issues (2026).** Numeric metadata filter raises `DataError` for the whole query if one row's value does not parse ([#354](https://github.com/langchain-ai/langchain-postgres/issues/354)); hybrid search mutates the caller's config ([#337](https://github.com/langchain-ai/langchain-postgres/issues/337)); race on `CREATE EXTENSION vector` ([#329](https://github.com/langchain-ai/langchain-postgres/issues/329)); mixed-case column names unquoted ([#301](https://github.com/langchain-ai/langchain-postgres/issues/301)); version constraint clash with `pgvector>=0.4.2` ([#307](https://github.com/langchain-ai/langchain-postgres/issues/307)).
- **Requirements covered.** FR-2, FR-3, FR-12, FR-13.

### 7.2 Text splitters (`langchain-text-splitters` 1.2.0)

- `RecursiveCharacterTextSplitter(chunk_size, chunk_overlap)`; token-length variant via `from_tiktoken_encoder(encoding_name="cl100k_base", ...)` ([splitters](https://docs.langchain.com/oss/python/integrations/splitters/index.md)).
- `MarkdownHeaderTextSplitter(headers_to_split_on=[("#","Header 1"),...], strip_headers=..., return_each_line=...)`; header names land in chunk metadata; follow with `RecursiveCharacterTextSplitter.split_documents(...)` so overlap stays inside a section and metadata is kept ([markdown splitter](https://docs.langchain.com/oss/python/integrations/splitters/markdown_header_metadata_splitter)).
- HTML: `HTMLHeaderTextSplitter`, `HTMLSectionSplitter` (XSLT-based), `HTMLSemanticPreservingSplitter(headers_to_split_on, max_chunk_size, elements_to_preserve=["table","ul","ol"], denylist_tags=[...])`; `max_chunk_size` is "not a definite maximum" ([HTML splitters](https://docs.langchain.com/oss/python/integrations/splitters/split_html)).
- **Requirements covered.** FR-2 (section-based passages), FR-4 (section in citations).

### 7.3 Embeddings

- `OpenAIEmbeddings` (`langchain-openai`; `text-embedding-3-small` 1536 dims, `-large` 3072; 8191-token context) and `GoogleGenerativeAIEmbeddings` (`langchain-google-genai`; `gemini-embedding-001`) ([embeddings index](https://docs.langchain.com/oss/python/integrations/embeddings/index.md)). Both implement the base `embed_documents` / `embed_query` interface. Async method names and batch-size options are not on that page; confirm on the provider pages before implementation.
- `CacheBackedEmbeddings` lives in `langchain_classic` now (same source). Not needed: our chunk table is the cache.
- **Requirements covered.** FR-2, D-09.

## 8. LangGraph deployment products vs self-hosted library

| Option | What it gives | Cost / licence | Fit | Source |
|---|---|---|---|---|
| Open-source `langgraph` inside our FastAPI | Graph runtime, checkpointer, interrupts, streaming. No HTTP server, queue, auth, rejoin, double-texting | MIT, free | Full control on own server and own Postgres (D-04) | [Agent Server](https://docs.langchain.com/langsmith/agent-server.md) contrasts |
| Agent Server, LangSmith Cloud | Assistants, threads, runs, Postgres task queue (max 1 run per thread), `N_JOBS_PER_WORKER` (default 10), SSE streaming, double-texting (`enqueue` default, `reject`, `interrupt`, `rollback`), webhooks, cron, auth, store, MCP/A2A | Plus $39/seat/month includes 1 Small serverless Agent Server; more billed per vCPU-hour / GiB-hour in LSUs ($1/LSU); serverless "scales to zero" and is aimed at testing/internal agents; Dedicated recommended for customer-facing | Data and DB live in LangChain's cloud, not the user's server | [pricing](https://www.langchain.com/pricing), [double texting](https://docs.langchain.com/langsmith/double-texting.md), [Agent Server](https://docs.langchain.com/langsmith/agent-server.md) |
| Agent Server, standalone self-hosted | Same server, our Postgres + Redis, `DATABASE_URI`, `REDIS_URI`, license key checked at startup, egress to `beacon.langchain.com` | "Self-hosted deployments require an Enterprise plan" | Enterprise sales cycle; not "by tomorrow" | [self-hosted overview](https://docs.langchain.com/langsmith/deploy-to-self-hosted-overview.md), [standalone](https://docs.langchain.com/langsmith/deploy-standalone-server.md) |
| `langgraph dev` | Local in-memory Agent Server for development and Studio | Free | Dev only | [join/rejoin](https://docs.langchain.com/oss/python/langchain/frontend/join-rejoin.md) |

Requirements touched: NFR-1 (Agent Server limits concurrency per thread and per worker, not per user), NFR-2 (double-texting is per thread, not per `(user, request_id)`), FR-5, SEC-1, OPS-1.

## 9. Store / long-term memory

- `BaseStore` with `PostgresStore` / `AsyncPostgresStore`: namespaced key-value items across threads, optional semantic index (`index={"embed": ..., "dims": ..., "fields": [...]}`); `search(namespace_prefix, query=, filter=, limit=10)` silently truncates past `limit` ([stores](https://docs.langchain.com/oss/python/langgraph/stores.md)).
- Intended for cross-thread memory such as user preferences (same source). Our shared knowledge (articles, chunks) needs relational constraints, dedupe and reset (FR-12, FR-13, NFR-2), which a key-value store does not give.

## 10. Observability

| Option | Integration | Cost / hosting | Req | Source |
|---|---|---|---|---|
| LangSmith Cloud | `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY`; per-run `tags` / `metadata`; `ls.tracing_context(enabled=True)` for selective tracing; anonymizers via `create_anonymizer()` | Developer: $0, 1 seat, 5k base traces/month; Plus: $39/seat, 10k traces/month; base retention 14 days, extended 180 days | OBS-3 | [observability](https://docs.langchain.com/oss/python/langgraph/observability.md), [pricing](https://www.langchain.com/pricing) |
| LangSmith self-hosted | Full platform in our infra | Enterprise only | OBS-3 | [self-hosted overview](https://docs.langchain.com/langsmith/deploy-to-self-hosted-overview.md) |
| LangSmith OTel bridge | `langsmith[otel]`, `LANGSMITH_OTEL_ENABLED`; `LANGSMITH_OTEL_ONLY=true` sends only to an OTLP endpoint | Free SDK | OBS-3 | [trace with OpenTelemetry](https://docs.langchain.com/langsmith/trace-with-opentelemetry) |
| Langfuse | `from langfuse.langchain import CallbackHandler`; `config={"callbacks": [handler], "metadata": {"langfuse_session_id": ..., "langfuse_user_id": ...}}`; SDK v5 needs `langchain-core>=1` | Open source; self-host needs Web + Worker + Postgres + Redis/Valkey + ClickHouse + S3; some features need an EE key | OBS-3 | [Langfuse LangChain](https://langfuse.com/integrations/frameworks/langchain), [self-hosting](https://langfuse.com/self-hosting) |
| Plain usage capture | `usage_metadata` on every `AIMessage` + our own tables | Free | OBS-2 | [models](https://docs.langchain.com/oss/python/langchain/models.md) |

EVAL-3 / D-18: judging runs in Claude Code subagents, so LangSmith evaluators are not needed; traces are still useful for debugging and for the eval report links.

## 11. Frontend pieces

| Piece | What | Backend contract | Fit for React + Vite | Source |
|---|---|---|---|---|
| `@langchain/react` `useStream` (2.1.1) | Hook with `values`, `subgraphs`, `useMessages`, `useChannel`, `hydrate()`, `disconnect()` | Agent Server protocol, or our own server implementing the Agent Streaming Protocol endpoints `POST /threads/:id/commands` and `POST /threads/:id/stream` via `HttpAgentServerAdapter`; SSE `id:` mirrors `event_id` / `seq`; `since` for replay | Works in any React app; protocol cost on our side | [frontend overview](https://docs.langchain.com/oss/python/langgraph/frontend/overview.md), [transports](https://reference.langchain.com/javascript/langchain-react/transports), [npm](https://registry.npmjs.org/@langchain/react/latest) |
| Rejoin after reload | `hydrate()` re-reads the thread and joins its running run | "This feature requires the LangGraph Agent Server" | Only with Agent Server or full protocol | [join/rejoin](https://docs.langchain.com/oss/python/langchain/frontend/join-rejoin.md) |
| Agent Chat UI | Next.js chat app for any LangGraph server with a `messages` key | Agent Server | Archived (read-only) since 2026-11-03; Next.js, not Vite; chat-shaped, not timeline-shaped | [repo](https://github.com/langchain-ai/agent-chat-ui) |
| Third-party integrations | CopilotKit, AI Elements, assistant-ui, OpenUI listed by LangChain | Agent Server / AG-UI | Evaluated in `03-frontend/` | [build index](https://docs.langchain.com/_llms/agent-runtime/build/python.txt) |

Requirements touched: FR-5, FR-7 (clarification UI), FR-9, FR-11.

## Open questions

1. Will the live service ever sit behind PgBouncer in transaction mode? If yes, the checkpointer needs `pipeline=False` and prepared statements disabled (see `pitfalls.md` 3.4).
2. Should LLM token streaming (live typing of the final answer) be shown at all, or only step events? Tokens are not replayable and add load.
3. Is sending questions and Wikipedia text to LangSmith Cloud acceptable for OBS-3, given MU-1 (runs are private to their user)?
4. Is `@langchain/react` worth implementing the Agent Streaming Protocol for, given our UI is a research timeline rather than a chat?

## Decisions needed

1. **Runtime: open-source LangGraph in our FastAPI, or LangGraph Agent Server?**
   - A. Open-source `langgraph` library inside FastAPI + our own queue, slots, SSE (recommended: MIT, own server and Postgres per D-04, no Enterprise contract, per-user limits and `(user, request_id)` idempotency need custom code anyway).
   - B. Agent Server on LangSmith Cloud (fast start; data leaves the user's server; serverless tier not for customer-facing).
   - C. Self-hosted Agent Server (needs Enterprise licence).
2. **Agent construction: custom `StateGraph` or `create_agent` + middleware?**
   - A. Custom `StateGraph` with explicit nodes and budget counters (recommended; see `adoption-plan.md` section 3).
   - B. `create_agent` with `ToolCallLimitMiddleware(thread_limit=3)` per tool (less code; counts calls not fetches; known resume bug).
   - C. Custom outer graph with a `create_agent` research sub-loop.
3. **Vector store access: raw pgvector SQL or `langchain-postgres` `PGVectorStore`?**
   - A. Raw SQL over our own tables (recommended; see `adoption-plan.md` section 6).
   - B. `PGVectorStore` mapped onto our table.
4. **Tracing backend for OBS-3?**
   - A. LangSmith Cloud Developer/Plus with metadata `run_id`, `user_id` (recommended for day one).
   - B. Self-hosted Langfuse (more infra: ClickHouse, Redis, S3).
   - C. OTel only to an existing collector.
