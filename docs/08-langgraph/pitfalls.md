# LangChain / LangGraph pitfalls for WikiWooWoo

Status: draft v0.1 (2026-12-21). Companion to `features.md` and `adoption-plan.md`. Issue states (open / closed) are as seen on GitHub on 2026-12-21; re-check before relying on a workaround.

Each item: what goes wrong, why it matters here (requirement IDs), mitigation, source.

## 1. Version churn and breaking changes

| # | Pitfall | Impact | Mitigation | Source |
|---|---|---|---|---|
| 1.1 | "Minor releases are non-breaking" is not the whole story. LangGraph 1.3.0 dropped Python 3.10, while the release policy page still says LangGraph requires 3.10+ and that Python bumps happen only in majors | Surprise install failures on older images | Use Python 3.12; lockfile; read the changelog before each bump | [changelog](https://docs.langchain.com/oss/python/releases/changelog.md), [release policy](https://docs.langchain.com/oss/python/release-policy.md), [PyPI](https://pypi.org/pypi/langgraph/json) |
| 1.2 | `langchain-core` 1.7.0: iterating `message.tool_calls` on streamed chunks yields only new argument parts; "upgrade clients before the server" | Code that rebuilds tool calls from chunks breaks | We do not parse streamed tool calls; pin `langchain-core>=1.9.4` everywhere | [changelog](https://docs.langchain.com/oss/python/releases/changelog.md) |
| 1.3 | Streaming APIs moved three times: v1 tuples, `version="v2"` `StreamPart` dicts (1.1), `version="v3"` event streaming (beta 1.2, deprecated in `langchain` 1.7.0) | Tutorials and blog posts show the wrong API | Use only `astream(..., version="v2")` | [migration](https://docs.langchain.com/oss/python/migrate/event-streaming.md) |
| 1.4 | `create_react_agent` (`langgraph.prebuilt`) is deprecated in favor of `langchain.agents.create_agent`; `prompt=` became `system_prompt=` | Old examples | Do not use `langgraph.prebuilt` agents | [LangGraph v1 migration](https://docs.langchain.com/oss/python/migrate/langgraph-v1.md), [langgraph#9922](https://github.com/langchain-ai/langgraph/issues/9922) |
| 1.5 | `langchain-google-genai` 4.0.0 was rewritten on the consolidated `google-genai` SDK | Old `google.generativeai` snippets do not apply | Use 4.x docs only | [changelog](https://docs.langchain.com/oss/python/releases/changelog.md) |
| 1.6 | `PIIMiddleware(apply_to_output=True)` stops token streaming from `langchain` 1.7.0 | Only if we adopt it | Not planned | [changelog](https://docs.langchain.com/oss/python/releases/changelog.md) |
| 1.7 | `langchain-postgres` is 0.0.x, deprecated its own `PGVector` class at 0.0.14, says there is no data migration on schema changes, and pins `pgvector<0.4` while `pgvector` is 0.5.1 | Dependency conflicts and table rebuilds | Skip it (adoption plan section 6) | [README](https://github.com/langchain-ai/langchain-postgres), [pgvector docs](https://docs.langchain.com/oss/python/integrations/vectorstores/pgvector.md), [#307](https://github.com/langchain-ai/langchain-postgres/issues/307) |
| 1.8 | Model names in LangChain docs change monthly (Claude 5.x, Gemini 4, GPT-6 appear in current examples) | Hard-coded model strings go stale | Model ids only in config (FR-15), never in code | [ChatAnthropic](https://docs.langchain.com/oss/python/integrations/chat/anthropic.md), [ChatGoogleGenerativeAI](https://docs.langchain.com/oss/python/integrations/chat/google_generative_ai.md), [ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai.md) |

## 2. Async pitfalls (general)

| # | Pitfall | Impact | Mitigation | Source |
|---|---|---|---|---|
| 2.1 | `AsyncPostgresSaver` remembers the event loop it was created on; its sync methods raise `asyncio.InvalidStateError` when called from that loop, and otherwise hop to it with `run_coroutine_threadsafe` | Saver created at import time or in another loop fails or deadlocks | Create the pool and saver in the FastAPI lifespan; only use `a*` methods | [aio.py source](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/aio.py) |
| 2.2 | Open: `put()` / `put_writes()` deadlock instead of raising when called in-loop | Hung run, slot never freed (NFR-1) | Same as 2.1; wall-clock timeout per run (REL-5) | [langgraph#10085](https://github.com/langchain-ai/langgraph/issues/10085) |
| 2.3 | CPU work on the event loop (HTML parsing, `tiktoken` counting, msgpack of large state) stalls every SSE stream and run in the process | FR-5 latency | `asyncio.to_thread` for parsing and chunking; keep state small (section 4) | [langgraph#10151](https://github.com/langchain-ai/langgraph/issues/10151) (blob loading runs synchronously on the loop) |
| 2.4 | Node `timeout` works only for async nodes; sync nodes with a timeout are rejected at compile time | Compile error | All nodes `async def` | [fault tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance.md) |
| 2.5 | `RunControl` drain does not cancel running asyncio tasks | Deploy waits for a long LLM call | Drain first, then hard-cancel after a grace period; resume handles the re-run | same |
| 2.6 | Closed but instructive: `stream()` deadlocked under `max_concurrency=1` with `messages` / `custom` modes | Do not set `max_concurrency=1` as a cheap limiter | Concurrency limits live in our dispatcher (NFR-1) | [langgraph#9394](https://github.com/langchain-ai/langgraph/issues/9394) |

## 3. Postgres checkpointer: connections, pools, setup

| # | Pitfall | Impact | Mitigation | Source |
|---|---|---|---|---|
| 3.1 | With a single `AsyncConnection` (what `from_conn_string` gives), every checkpoint operation of every run in the process is serialized behind one `asyncio.Lock`; with an `AsyncConnectionPool` there is no lock | Two concurrent runs plus parallel fetch branches queue on one connection | Pass an `AsyncConnectionPool`; size it for active runs x parallel branches + API traffic | [aio.py source](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/aio.py) |
| 3.2 | Your own connections must use `autocommit=True` and `row_factory=dict_row`, else `TypeError: tuple indices must be integers or slices, not str` | Startup failure | Pool `kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0}` | [README](https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint-postgres) |
| 3.3 | Concurrent `setup()` calls fail with `UniqueViolation`; `setup()` also uses `CREATE INDEX CONCURRENTLY` (no transaction) | Two replicas starting together crash | Run `setup()` once in the migration job (OPS-1) | [langgraph#9941](https://github.com/langchain-ai/langgraph/issues/9941), [base.py](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/base.py) |
| 3.4 | PgBouncer transaction mode: `from_conn_string` hard-codes `prepare_threshold=0` (exposing it is an open request); pipeline mode failures (`psycopg.AsyncPipeline [BAD]`, `SSL error: bad length`) are long-standing open reports | Random checkpoint write failures, runs stuck | Connect directly to Postgres (no PgBouncer) for the checkpointer; if a pooler is added, use session mode or pass a pool with `prepare_threshold=None` and no pipeline | [langgraph#6705](https://github.com/langchain-ai/langgraph/issues/6705), [#5675](https://github.com/langchain-ai/langgraph/issues/5675), [#3716](https://github.com/langchain-ai/langgraph/issues/3716), [#8420](https://github.com/langchain-ai/langgraph/issues/8420) (closed) |
| 3.5 | Pool lifecycle: a pool recreated while old saver instances still reference the closed one gives `PoolClosed` | Errors after reconnect logic | One pool and one saver per process, owned by the lifespan | [forum thread](https://forum.langchain.com/t/postgres-checkpointer-error-with-the-pool/1195) |
| 3.6 | Open: default `durability="async"` accumulates pending checkpoint coroutines when writes have latency (memory leak); `"sync"` stays flat | Memory growth on long runs | `durability="sync"` | [langgraph#7094](https://github.com/langchain-ai/langgraph/issues/7094) |
| 3.7 | Open: `aget_tuple` raises `operator does not exist: text = bytea` on a fresh thread / empty `checkpoint_ns` with some psycopg 3 setups | First run on a thread fails | Integration test on day one against the pinned versions in Docker (D-05) | [langgraph#7916](https://github.com/langchain-ai/langgraph/issues/7916) |
| 3.8 | Open: a string state value containing U+0000 cannot be saved | Wikipedia text with a NUL byte crashes the step | Strip `\x00` at extraction; keep article text out of state anyway | [langgraph#9936](https://github.com/langchain-ai/langgraph/issues/9936) |
| 3.9 | No built-in checkpoint TTL in the open-source saver (TTL is an Agent Server feature) | Unbounded table growth (OPS-2 backups grow too) | `aprune(..., "keep_latest")` on terminal state; nightly `adelete_thread` | [persistence](https://docs.langchain.com/oss/python/langgraph/persistence), [KB](https://kb.langchain.com/articles/6253531756-understanding-checkpointers-databases-api-memory-and-ttl) |
| 3.10 | `aprune(strategy="keep_latest")` raises for `DeltaChannel` threads, and can raise `SerializationFailure` / `DeadlockDetected` if two prunes overlap | Cleanup job errors | No `DeltaChannel`; one cleanup worker | [aio.py source](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/aio.py) |
| 3.11 | `durability="sync"` on a graph compiled without a checkpointer raises `AttributeError "_put_checkpoint_fut"` (open) | Unit tests with no saver | Tests use `InMemorySaver` | [langgraph#9267](https://github.com/langchain-ai/langgraph/issues/9267) |

## 4. Serialization and state size

| # | Pitfall | Impact | Mitigation | Source |
|---|---|---|---|---|
| 4.1 | Every super-step writes channel values; large or growing lists are re-serialized repeatedly (open report on long message lists; a closed report measured 85% storage bloat) | Slow steps, big DB | State holds ids and short extracts only; no article or chunk text; no `messages` list growing per step | [langgraph#10229](https://github.com/langchain-ai/langgraph/issues/10229), [#7714](https://github.com/langchain-ai/langgraph/issues/7714) |
| 4.2 | Strict msgpack (`LANGGRAPH_STRICT_MSGPACK=true`) blocks subclasses of state-schema types and silently degrades them on resume (open); the env var is read at import time (open) | Resumed state has dicts instead of models, or strict mode is off when you think it is on | Plain `TypedDict` / primitive state; set the env var in the container environment, not in code | [langgraph#10204](https://github.com/langchain-ai/langgraph/issues/10204), [#7847](https://github.com/langchain-ai/langgraph/issues/7847) |
| 4.3 | `EncryptedSerializer` leaves primitive channel values in plaintext JSONB (open, CWE-312) | False sense of encryption for SEC-4 | Do not rely on it; encrypt disk/backups (OPS-2) | [langgraph#10150](https://github.com/langchain-ai/langgraph/issues/10150) |
| 4.4 | Interrupt payloads and resume values must be JSON-serializable | Pause fails | Pass plain dicts | [interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts.md) |
| 4.5 | Open: Postgres savers keep stale special-channel writes in mixed batches | Odd resume behavior around interrupts/errors | Cover crash-and-resume in tests (REL-2) | [langgraph#10077](https://github.com/langchain-ai/langgraph/issues/10077) |

## 5. Retries, timeouts and side effects

| # | Pitfall | Impact | Mitigation | Source |
|---|---|---|---|---|
| 5.1 | Retries and resumes re-run the whole node: at-least-once, never exactly-once. A missing acknowledgement means "unknown" | Duplicate searches or fetches break NFR-3 | Budget ledger with deterministic keys (adoption plan section 4) | [fault tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance.md) |
| 5.2 | `default_retry_on` retries after the server already committed (`RemoteProtocolError`, `ReadTimeout`, 5xx), duplicating side effects (open) | Same | No `RetryPolicy` on search/fetch nodes | [langgraph#9622](https://github.com/langchain-ai/langgraph/issues/9622) |
| 5.3 | `TimeoutPolicy` + `RetryPolicy`: the retry can start while the timed-out attempt is still running (open); a raw `TimeoutError` path in the runner (open) | Two concurrent LLM calls, double cost | Put the hard timeout on the HTTP/LLM client (`timeout=` on the model) and keep node timeouts as a backstop larger than client timeout x attempts | [langgraph#10233](https://github.com/langchain-ai/langgraph/issues/10233), [#10252](https://github.com/langchain-ai/langgraph/issues/10252) |
| 5.4 | Retry multiplication: provider SDK retries (`max_retries` default 2 for OpenAI/Anthropic, 6 for Gemini) x `with_fallbacks` x node `RetryPolicy` | Worst case minutes per step; REL-5 timeouts | Set `max_retries=2` explicitly on every model; node retry at most 2 attempts; budget the total in `05-performance/` | [models](https://docs.langchain.com/oss/python/langchain/models.md) |
| 5.5 | Default `retry_on` does not retry `ValueError`, `RuntimeError`, `OSError` and others | Some transient errors are not retried | Custom predicate that delegates to `default_retry_on` | [fault tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance.md) |
| 5.6 | Recursion limit counts super-steps, not nodes or tool calls; `create_agent` sets 9,999 | Loop runs long before stopping | `recursion_limit` 60 + `RemainingSteps` guard; budget enforced separately | [control flow](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow.md), [agents](https://docs.langchain.com/oss/python/langchain/agents.md) |
| 5.7 | `recursion_limit` is a top-level config key; an open issue asks for an error when the limit is placed inside `configurable` instead, which suggests it is not honored there | Limit not applied | Top-level key; unit test that hits `GraphRecursionError` | [langgraph#9498](https://github.com/langchain-ai/langgraph/issues/9498), [control flow](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow.md) |
| 5.8 | Agent Server Cloud re-dispatched long tool calls (~180 s) from the checkpoint while the original was still running (open) | Only if we used Agent Server; shows why idempotency keys matter | Self-host; ledger | [langgraph#7417](https://github.com/langchain-ai/langgraph/issues/7417) |
| 5.9 | `ToolCallLimitMiddleware` / `ModelCallLimitMiddleware` `run_limit` resets on every interrupt resume (open); the limiter can emit a duplicate `ToolMessage` (open) | Built-in limits do not hold NFR-3 across clarification | Our own ledger | [langchain#42536](https://github.com/langchain-ai/langchain/issues/42536), [#39815](https://github.com/langchain-ai/langchain/issues/39815) |
| 5.10 | `ModelFallbackMiddleware`: a bare exception class in `fallback_on` falls back on all errors or raises `TypeError` (open); fallback strips Anthropic `cache_control` (open) | Fallback on non-transient errors (e.g. validation) | We use `with_fallbacks(exceptions_to_handle=...)` with a tuple of transient error types | [langchain#42371](https://github.com/langchain-ai/langchain/issues/42371), [#40996](https://github.com/langchain-ai/langchain/issues/40996) |

## 6. Interrupts, checkpoints and graph evolution

| # | Pitfall | Impact | Mitigation | Source |
|---|---|---|---|---|
| 6.1 | The latest graph code applies to paused threads. Renaming/removing a node or state key, or making a field required, breaks runs paused in `awaiting_clarification` across a deploy | Paused runs fail after deploy (REL-2, OPS-1) | New fields `NotRequired`; add-then-remove renames; keep `flow_version` in state; before removing a node, check for paused runs | [backward compatibility](https://docs.langchain.com/oss/python/langgraph/backward-compatibility.md) |
| 6.2 | Functional API replay matches cached `@task` results by order; adding/reordering tasks before the resume point misroutes results; node retry re-runs a completed `@task` (open); crash recovery can replay a stale downstream result (open) | Wrong data after deploy or crash | Do not use the Functional API | same, [langgraph#9749](https://github.com/langchain-ai/langgraph/issues/9749), [#9546](https://github.com/langchain-ai/langgraph/issues/9546) |
| 6.3 | On resume the interrupted node restarts from its first line; code before `interrupt()` runs again | Duplicate events or DB writes | `interrupt()` first in `clarify`; events keyed idempotently | [interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts.md) |
| 6.4 | A bare `try/except Exception` around `interrupt()` swallows the pause | Run never pauses; clarification silently skipped | Lint rule / review checklist | same |
| 6.5 | Several `interrupt()` calls in one node are matched by index | Wrong answer routed to wrong question | One interrupt per node | same |
| 6.6 | No interrupt timeout: the graph waits indefinitely | Paused runs pile up | Our sweeper with `expires_at` (FR-7) | same |
| 6.7 | A node `RetryPolicy` can hide an invalid typed interrupt answer (open) | Bad clarification payload loops or passes | No retry policy on `clarify`; validate at the API (SEC-2) | [langgraph#10127](https://github.com/langchain-ai/langgraph/issues/10127) |
| 6.8 | Interrupt inside a subgraph re-runs both the parent node and the subgraph node from their starts | Double side effects | No subgraphs | [interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts.md) |
| 6.9 | Crash before the first durable checkpoint: thread looks never-invoked; `invoke(None, config)` raises `EmptyInputError` | Resume logic crashes | Runs table is the admission record; restart from stored input | [checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers.md) |
| 6.10 | Passing a `Command` as input (other than to resume) resumes from the latest checkpoint, not from `START` | Retried submission continues an old run | Fresh runs always pass a state dict; resumes only `Command(resume=...)` | [Send and Command](https://docs.langchain.com/oss/python/langgraph/graph-api-send-command.md) |
| 6.11 | A `Send` super-step is transactional for state: one raising branch discards all branches' state updates for that step (their external effects still happened) | Fetched articles not recorded in state | `fetch_article` catches its own errors and returns a `failed` outcome (NFR-4) | [control flow](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow.md) |

## 7. Provider tool-calling and structured-output quirks

| # | Provider | Pitfall | Mitigation | Source |
|---|---|---|---|---|
| 7.1 | Claude | Non-default `temperature`, `top_p`, `top_k` return HTTP 400 on several current models (`claude-opus-5`, `claude-sonnet-5`, `claude-opus-4-7/4-8`, `claude-fable-5`) | Never set sampling params for Claude; per-provider param map | [ChatAnthropic](https://docs.langchain.com/oss/python/integrations/chat/anthropic.md) |
| 7.2 | Claude | `with_structured_output` defaults to function calling; native mode needs `method="json_schema"` | Always pass the method | same |
| 7.3 | Claude | Empty `HumanMessage` content gives a 400 (open) | Validate prompt inputs | [langchain#35081](https://github.com/langchain-ai/langchain/issues/35081) |
| 7.4 | Gemini | Thought signatures must be passed back with tool results or Gemini 3+ may return 4xx; rebuilding an `AIMessage` from text drops them | Our nodes use structured output, not multi-turn tool loops; if a loop is added, append original messages | [ChatGoogleGenerativeAI](https://docs.langchain.com/oss/python/integrations/chat/google_generative_ai.md) |
| 7.5 | Gemini | `$defs` in schemas warns "not supported" (open); titleless dict schema with `function_calling` crashes (open); `json_mode` less reliable (open); non-ASCII tool args escaped (open) | Flat Pydantic schemas with titles, no nested models; `method="json_schema"` | [langchain-google#1880](https://github.com/langchain-ai/langchain-google/issues/1880), [#1807](https://github.com/langchain-ai/langchain-google/issues/1807), [#2110](https://github.com/langchain-ai/langchain-google/issues/2110), [#1789](https://github.com/langchain-ai/langchain-google/issues/1789) |
| 7.6 | Gemini | Default `max_retries` is 6 (vs 2 elsewhere) | Set explicitly | [models](https://docs.langchain.com/oss/python/langchain/models.md) |
| 7.7 | Gemini | Safety blocks show up in `response_metadata["prompt_feedback"]`, not as exceptions | Treat as a failed stage with a reason; try fallback model | [ChatGoogleGenerativeAI](https://docs.langchain.com/oss/python/integrations/chat/google_generative_ai.md) |
| 7.8 | OpenAI | `with_structured_output` defaults to function calling; `strict=True` forbids optional arguments; nested Pydantic + Responses API streaming produced invalid strict schemas (open); `strict=True` conversion skips `oneOf` (open) | All fields required, no unions, `method="json_schema"`, no streaming for structured calls | [ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai.md), [langchain#38223](https://github.com/langchain-ai/langchain/issues/38223), [#41866](https://github.com/langchain-ai/langchain/issues/41866) |
| 7.9 | OpenAI | Silent routing to the Responses API when built-in tools, `reasoning` or certain models are used; before `langchain-openai` 1.8.8 `strict` was omitted there, letting the model invent optional values | Pin `>=1.8.8` | [ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai.md) |
| 7.10 | OpenAI | No token usage while streaming unless `stream_usage=True` | Set it (OBS-2) | same |
| 7.11 | All | Native structured-output support is read from model profiles (beta); the structured-output docs list Gemini inconsistently | Explicit `method=` everywhere; contract tests per provider in evals | [structured output](https://docs.langchain.com/oss/python/langchain/structured-output.md) |
| 7.12 | All | Refusals raise `ModelRefusalError` | Catch and record as a stage failure with reason | [models](https://docs.langchain.com/oss/python/langchain/models.md) |
| 7.13 | All | Article text in prompts can contain instructions (prompt injection) | Wrap passages as quoted data; tools and budget are code-enforced, never model-decided (SEC-3) | FRD SEC-3 |

## 8. Streaming

| # | Pitfall | Impact | Mitigation | Source |
|---|---|---|---|---|
| 8.1 | `messages` mode drops messages wrapped in `Overwrite` (open), skips messages when `Command.update` is a list of pairs (open), iterates every character of a string returned by a node (open) | Missing or garbled token stream | Use `messages` mode only for answer typing; durable events come from `run_events` | [langgraph#10193](https://github.com/langchain-ai/langgraph/issues/10193), [#10203](https://github.com/langchain-ai/langgraph/issues/10203), [#10011](https://github.com/langchain-ai/langgraph/issues/10011) |
| 8.2 | `add_messages` appends a duplicate after an in-place id edit (regression, open) | Duplicate chat messages | We do not keep a `messages` channel | [langgraph#10093](https://github.com/langchain-ai/langgraph/issues/10093) |
| 8.3 | `messages` mode also emits `ToolMessage` parts; filter to `AIMessageChunk` | Tool output shown as answer text | Filter by type and `metadata["langgraph_node"]` | [migration](https://docs.langchain.com/oss/python/migrate/event-streaming.md), [streaming](https://docs.langchain.com/oss/python/langgraph/streaming.md) |
| 8.4 | Proxies buffer or cut idle SSE | Live view freezes (FR-5) | Comment keep-alives every 15 s; disable proxy buffering (owned by `07-deployment/`) | [FastAPI SSE](https://fastapi.tiangolo.com/tutorial/server-sent-events/) |
| 8.5 | `useStream` rejoin needs the Agent Server; Agent Chat UI is archived | Frontend assumptions fail against our FastAPI | Plain `EventSource`/`fetch` SSE client with `Last-Event-ID` | [join/rejoin](https://docs.langchain.com/oss/python/langchain/frontend/join-rejoin.md), [agent-chat-ui](https://github.com/langchain-ai/agent-chat-ui) |

## 9. Vector store and chunking

| # | Pitfall | Impact | Mitigation | Source |
|---|---|---|---|---|
| 9.1 | `PGVectorStore` numeric filter raises `DataError` for the whole query if one row does not parse; `PGVector` `$ne`/`$in` compare inconsistently | Retrieval errors | Raw SQL with typed columns | [langchain-postgres#354](https://github.com/langchain-ai/langchain-postgres/issues/354), [#355](https://github.com/langchain-ai/langchain-postgres/issues/355) |
| 9.2 | `CREATE EXTENSION vector` race in `PGEngine` (open) | Startup failure with two workers | Extension created in migrations | [#329](https://github.com/langchain-ai/langchain-postgres/issues/329) |
| 9.3 | `PGVector.add_documents` silently truncates via `zip` and reports all ids inserted (open) | Silent data loss | Do not use `PGVector` | [#300](https://github.com/langchain-ai/langchain-postgres/issues/300) |
| 9.4 | `MarkdownHeaderTextSplitter` strips whitespace and newlines by default; `split_text` instead of `split_documents` loses section metadata and lets overlap cross sections | Citations lose section (FR-4) | `split_documents`; section metadata set by our extractor | [markdown splitter](https://docs.langchain.com/oss/python/integrations/splitters/markdown_header_metadata_splitter) |
| 9.5 | `HTMLSemanticPreservingSplitter.max_chunk_size` "is not a definite maximum" | Oversized chunks exceed embedding limits | Final pass with token-length `RecursiveCharacterTextSplitter` | [HTML splitters](https://docs.langchain.com/oss/python/integrations/splitters/split_html) |
| 9.6 | Token counts from `cl100k_base` approximate Gemini/Claude tokenization | Chunk sizes drift by provider | Acceptable for sizing; embedding limits (8191 for OpenAI) leave ample margin | [embeddings](https://docs.langchain.com/oss/python/integrations/embeddings/index.md) |
| 9.7 | Changing embedding model or dimension needs a re-embed of the whole collection | Long migration | Store `embedding_model` per chunk; plan as a background job; FR-13 reset as fallback | design note |

## 10. Platform and licensing traps

| # | Pitfall | Source |
|---|---|---|
| 10.1 | "Self-hosted deployments require an Enterprise plan" applies to the standalone Agent Server too (it needs a licence key checked at startup and egress to `beacon.langchain.com`) | [self-hosted overview](https://docs.langchain.com/langsmith/deploy-to-self-hosted-overview.md), [standalone](https://docs.langchain.com/langsmith/deploy-standalone-server.md) |
| 10.2 | Agent Server double-texting is per thread (enqueue by default), not per client request id; it does not cover NFR-2's `(user, request_id)` | [double texting](https://docs.langchain.com/langsmith/double-texting.md) |
| 10.3 | LangSmith Developer plan: 1 seat, 5k base traces/month, 14-day retention; traces carry user questions (MU-1) to a third party | [pricing](https://www.langchain.com/pricing) |
| 10.4 | Langfuse self-host is not one container: Web, Worker, Postgres, Redis/Valkey, ClickHouse, S3 | [Langfuse self-hosting](https://langfuse.com/self-hosting) |

## Open questions

1. Will a connection pooler (PgBouncer) sit in front of Postgres on the user's server? It changes 3.4.
2. Which Python version does the server's container base image use? We need 3.11+, recommend 3.12.
3. Is a weekly dependency-upgrade window acceptable, given how often these packages change (patches weekly, minors monthly)?
4. Do traces need redaction (user questions) before they reach LangSmith?

## Decisions needed

1. **Dependency policy?**
   - A. Pin majors in `pyproject.toml`, exact versions in a lockfile, upgrade weekly behind the smoke eval suite (recommended).
   - B. Pin exact versions and upgrade only for security fixes.
   - C. Float within majors (fast fixes, surprise regressions such as 1.1 and 1.2 above).
2. **Checkpointer connection path?**
   - A. Direct connection to Postgres with an `AsyncConnectionPool` owned by the app (recommended).
   - B. Through PgBouncer in session mode.
   - C. Through PgBouncer in transaction mode (needs `prepare_threshold=None`, no pipeline; most open issues live here).
3. **Structured output method across providers?**
   - A. `method="json_schema"` everywhere with flat, all-required schemas (recommended).
   - B. Function calling everywhere (broader schema support, less strict).
   - C. Per-provider defaults (inconsistent behavior across Claude, Gemini, OpenAI).
4. **Strict msgpack deserialization for checkpoints?**
   - A. On (`LANGGRAPH_STRICT_MSGPACK=true`) with primitive-only state (recommended).
   - B. Off (fewer surprises, weaker SEC-3 posture).
