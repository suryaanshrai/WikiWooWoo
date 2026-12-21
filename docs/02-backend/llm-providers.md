# LLM and embedding providers

Status: draft v0.1 (2026-12-21). Owner: backend (`docs/02-backend/`).

Requirements: FR-15, FR-18, REL-3, REL-5, SEC-3, SEC-4, MU-2, OBS-1, OBS-2, OBS-3, EVAL-1. Decisions: D-03, D-08, D-09, D-41, D-45, D-55, D-61 (overrides D-47), D-62, D-67, D-68.

Inputs: `../01-architecture/concurrency-and-budgets.md` 6, 8 & 10, `adr/ADR-015-operator-model-presets-and-fallback.md`, `../08-langgraph/adoption-plan.md` 8 & 12, `../08-langgraph/pitfalls.md` 5 & 7, `../05-performance/budgets-and-slos.md` 1–3, `../05-performance/cost-guardrails.md` 2 & 5, `../05-performance/embeddings-benchmark-plan.md` 1–2.

## 1. Design principles

1. **Operator presets, never user-picked providers (D-61):** Users choose only `mode: fast | detailed`. Operator config (`config/model-presets.yaml`) maps each `(mode, stage)` to a primary model and an ordered cross-provider fallback chain (D-68). The resolved preset is frozen into `runs.preset_id` and `runs.models` at submit time so mid-run config deploys never mutate an in-flight run (FR-15).
2. **One wrapper for all calls:** Every chat completion and embedding call passes through `ModelGateway`, which enforces: concurrency semaphores, circuit breakers, cost-cap reservations (`llm_usage`, `runs.cost_usd`, `daily_spend`), structured-output parsing, `usage_metadata` normalization, Langfuse tracing metadata (OBS-3), and `model.fallback` event emission.
3. **Single collection embedding model (D-62):** One operator-configured model (`EMBEDDING_MODEL`) embeds all chunks and queries across the shared collection, with **no** cross-provider fallback (vectors from different models live in incompatible spaces).

## 2. Operator preset configuration (`config/model-presets.yaml`)

Mounted read-only into `api` and `worker` containers (`../07-deployment/compose-and-config.md` 1). Model identifiers live **only** in config files, never hardcoded in Python (`pitfalls.md` 1.8).

```yaml
# Illustrative config/model-presets.yaml (re-check exact model IDs at implementation)
active_presets:
  fast: fast-p6-v1
  detailed: detailed-p6-v1
  research_map: map-v1

presets:
  fast-p6-v1:
    mode: fast
    stages:
      analyze:
        max_input_tokens: 3000
        max_output_tokens: 600
        timeout_seconds: 20
        chain: ["anthropic:claude-haiku-5-5", "openai:gpt-6-luna", "google_genai:gemini-3.1-flash-lite"]
      write:
        max_input_tokens: 14000
        max_output_tokens: 1800
        timeout_seconds: 120
        chain: ["anthropic:claude-sonnet-5-5", "openai:gpt-6.2-sol", "google_genai:gemini-4-hydrogen"]
      light_judge:
        max_input_tokens: 8000
        max_output_tokens: 600
        timeout_seconds: 30
        chain: ["openai:gpt-6-luna", "anthropic:claude-haiku-5-5", "google_genai:gemini-3.1-flash-lite"]

  detailed-p6-v1:
    mode: detailed
    stages:
      analyze:
        max_input_tokens: 4000
        max_output_tokens: 600
        timeout_seconds: 20
        chain: ["anthropic:claude-haiku-5-5", "openai:gpt-6-luna", "google_genai:gemini-3.1-flash-lite"]
      decompose:
        max_input_tokens: 3000
        max_output_tokens: 600
        timeout_seconds: 20
        chain: ["anthropic:claude-haiku-5-5", "openai:gpt-6-luna", "google_genai:gemini-3.1-flash-lite"]
      decide:
        max_input_tokens: 18000       # per turn; 80k loop total cap in code
        max_output_tokens: 2000
        timeout_seconds: 60
        prompt_cache: true
        chain: ["anthropic:claude-haiku-5-5", "openai:gpt-6-luna", "google_genai:gemini-3.1-flash-lite"]
      rerank:                         # used only if RETRIEVAL_STRATEGY_DETAILED=R5 (D-33)
        max_input_tokens: 11000
        max_output_tokens: 400
        timeout_seconds: 30
        chain: ["anthropic:claude-haiku-5-5", "openai:gpt-6-luna", "google_genai:gemini-3.1-flash-lite"]
      write:
        max_input_tokens: 16000
        max_output_tokens: 4000       # includes reasoning headroom (2.5k visible + 1.5k thinking)
        timeout_seconds: 120
        prompt_cache: true
        chain: ["anthropic:claude-sonnet-5-5", "openai:gpt-6.2-sol", "google_genai:gemini-4-hydrogen"]
      judge:
        max_input_tokens: 9000
        max_output_tokens: 1800       # includes reasoning headroom
        timeout_seconds: 30
        chain: ["openai:gpt-6-luna", "anthropic:claude-haiku-5-5", "google_genai:gemini-3.1-flash-lite"]
      rewrite:
        max_input_tokens: 16000
        max_output_tokens: 4000
        timeout_seconds: 120
        chain: ["anthropic:claude-sonnet-5-5", "openai:gpt-6.2-sol", "google_genai:gemini-4-hydrogen"]

  map-v1:
    mode: research_map
    stages:
      map_insights:
        max_input_tokens: 24000
        max_output_tokens: 2000
        timeout_seconds: 60
        chain: ["anthropic:claude-haiku-5-5", "openai:gpt-6-luna", "google_genai:gemini-3.1-flash-lite"]
```

**Startup validation (fail fast):**
1. Every provider referenced in `active_presets` must have a non-empty API key in `WK_SECRETS_DIR`.
2. Every model referenced in `active_presets` and `EMBEDDING_MODEL` must have an active rate entry in `config/pricing.yaml` (`cost-guardrails.md` 5.3).
3. Computed `ANSWER_RESERVE_USD` (`max(write chain) + max(judge chain) + 0.01`) must be `< RUN_COST_CAP_USD * 0.50` (`cost-guardrails.md` 2.2).
4. Evals override presets cleanly via `--preset <id>` or an eval-only YAML file without changing application code (`../06-evals-tests/eval-skill-spec.md`).

## 3. Model factory (`init_chat_model`) and provider quirks (`pitfalls.md` 7)

All chat models are instantiated via `langchain.chat_models.init_chat_model(model_spec, ...)` (D-03, `adoption-plan.md` 8) with a per-provider parameter adapter so provider-specific quirks stay isolated in one module (`wikiwoowoo/llm/factory.py`):

| Provider (`init_chat_model` prefix) | Package | Required kwargs & quirks |
|---|---|---|
| **Anthropic** (`anthropic:...`) | `langchain-anthropic>=1.9,<2` | **Never pass `temperature`, `top_p`, or `top_k`** — Claude 4.7+/5.x models return HTTP 400 on non-defaults (`pitfalls.md` 7.1). Set `max_tokens=stage.max_output_tokens`, `max_retries=2`, `timeout=stage.timeout_seconds`. Validate non-empty `HumanMessage` (`pitfalls.md` 7.3). For Haiku 5.5, hard-reject prompts > 95k estimated tokens before calling so the 5x >100k pricing cliff cannot trigger (`cost-guardrails.md` 2.1). |
| **OpenAI** (`openai:...`) | `langchain-openai>=1.8.8,<2` | Pin `>=1.8.8` so Responses API honors `strict` (`pitfalls.md` 7.9). Pass `max_completion_tokens=stage.max_output_tokens`, `max_retries=2`, `timeout=stage.timeout_seconds`, `stream_usage=True` (OBS-2). For reasoning-mandatory models (`gpt-6.2-sol`), set `reasoning={"effort": "low"}` (never `"none"`, `budgets-and-slos.md` 1). Do not stream structured-output calls (`pitfalls.md` 7.8). |
| **Google Gemini** (`google_genai:...`) | `langchain-google-genai>=4.6,<5` | Consolidated `google-genai` SDK (`pitfalls.md` 1.5). **Always override `max_retries=2`** (SDK default is 6, `pitfalls.md` 7.6). Pass `max_output_tokens=stage.max_output_tokens`, `timeout=stage.timeout_seconds`. Inspect `response_metadata.get("prompt_feedback")` and `finish_reason` for safety blocks—Gemini does not raise an exception on safety blocks (`pitfalls.md` 7.7); convert them to `ProviderSafetyBlockError` so the fallback chain can try the next provider. |

### 3.1 Structured output discipline (D-45, `pitfalls.md` 7)

Every LLM node uses:
```python
runnable = model.with_structured_output(Schema, method="json_schema", include_raw=True)
```
Schema rules enforced by a unit test over every registered output Pydantic model:
- `ConfigDict(extra="forbid")`, explicit schema title.
- **All fields required** (no optional defaults; use `""`, `[]`, or `None`-typed required fields only where verified against all 3 providers—prefer `""` / `[]` to avoid `anyOf`/`oneOf` issues in OpenAI `strict=True` and Gemini `$defs`, `pitfalls.md` 7.5 & 7.8).
- Flat structure or simple `list[SimpleSubModel]` verified by a **contract smoke test against all 3 live providers** before enabling any model in a preset (`concurrency-and-budgets.md` 8).
- `include_raw=True` is mandatory so `ModelGateway` always receives `raw.usage_metadata`, `raw.response_metadata`, and catches `parsing_error` cleanly (recording token usage even when JSON parsing fails!).
- `ModelRefusalError` (`pitfalls.md` 7.12): caught explicitly, logged (without prompt text), recorded as a stage refusal; treated as non-retryable on the same model and allowed to fall back once to a secondary provider if configured.

## 4. Cross-provider fallback chain and circuit breaker (D-68, ADR-015)

```mermaid
flowchart LR
  CALL["ModelGateway.invoke_structured(stage, schema, messages)"] --> CB{"Primary circuit open?<br/>(3 fails in 60 s -> skip 60 s)"}
  CB -->|"Open"| NEXT["Next model in stage.chain"]
  CB -->|"Closed / Half-Open"| SEM["Acquire asyncio.Semaphore<br/>(provider, model)"]
  SEM --> RES["Reserve worst-case USD<br/>in llm_usage + runs + daily_spend"]
  RES -->|"Exceeds cap/reserve"| CAP["Raise CostReserveReached"]
  RES -->|"OK"| INV["Invoke model (SDK max_retries=2)"]
  INV -->|"Success + valid JSON"| SET["Settle llm_usage (actual cost)<br/>record success on breaker"]
  INV -->|"Transient error:<br/>429, 5xx, timeout, conn, safety block"| AB["Mark llm_usage abandoned<br/>record failure on breaker<br/>emit model.fallback event"] --> NEXT
  INV -->|"Schema parse error"| PARSE["Settle llm_usage (tokens were billed!)<br/>retry same model once with error hint;<br/>if 2nd fail -> invalid_model_output"]
  NEXT -->|"Chain exhausted"| EXH["Raise ProviderUnavailableError"]
```

**Why `ModelGateway` orchestrates the chain instead of a bare `Runnable.with_fallbacks`:**
1. **Per-model cost reservation:** Primary (`claude-sonnet-5-5`) and fallback (`gemini-4-hydrogen`) have different token prices (`cost-guardrails.md` 2.1). `ModelGateway` marks a failed primary's `llm_usage` row `abandoned` and inserts a fresh reservation priced at the fallback model's rate before calling it.
2. **Anthropic `cache_control` hygiene (`pitfalls.md` 5.10):** LangChain's fallback wrapper can strip or leak Anthropic-specific `cache_control` blocks onto OpenAI/Gemini payloads. Building provider-formatted messages per attempt inside `ModelGateway` attaches `cache_control` only when `provider == "anthropic"` and `stage.prompt_cache == True`.
3. **In-process circuit breaker (`concurrency-and-budgets.md` Decisions needed 2b):** Each worker maintains a lightweight per-model sliding window: **3 transient failures within 60 s** opens the circuit for **60 s** (subsequent calls skip straight to the next model in the chain without wasting 30–60 s on timeouts), then allows one half-open probe. If **every** model's circuit is open, the breaker bypasses and tries the primary once so a transient blip cannot self-lock.
4. **Visibility:** Every fallback writes a `model.fallback` detail event (`{stage, from_model, to_model, reason}`) and records `fallback_from` in `llm_usage`.
5. **Failure outcome:** When the entire chain is exhausted:
   - In research stages (`analyze` lookup fallback, `decide`, `rerank`), the run proceeds to `write` with whatever evidence exists and records a gap (if `analyze` fails before any search, the run fails `provider_unavailable`).
   - In `write` or `rewrite`, the run transitions to `failed / provider_unavailable` (`state-machine.md` 2.3).

## 5. Prompt caching discipline (`../05-performance/optimizations.md` 3.2)

Because Anthropic (1.25x, 5 min TTL), OpenAI GPT-5.6+ (1.25x, 30 min TTL), and Gemini 4 (1.25x from 2027-01-12) bill cache writes (`budgets-and-slos.md` 1):
- **Enable explicit caching (`prompt_cache: true`) only where a prefix is read >= 2 times** within the TTL: specifically `decide` (3–8 turns per detailed run) and `write` (re-read on validator retry or post-judge revision). Leave explicit cache writes **off** on one-shot stages (`analyze`, `decompose`, `judge`, fast `write`) unless implicit caching applies for free.
- **Strict prefix ordering:** `[static system prompt + untrusted-data clause]` -> `[fixed run context: question, interpretation, sub-questions]` -> `[append-only turn history / retrieved passages]`. Never inject per-turn volatile counters (`remaining_steps`, current timestamp) before the cache breakpoint; place volatile budget counters at the **end** of the user message.

## 6. Token and cost accounting (`cost-guardrails.md` 5, OBS-2)

### 6.1 Extended `llm_usage` schema (mutually exclusive buckets)

Per `../05-performance/cost-guardrails.md` section 5.1, `llm_usage` stores **5 mutually exclusive token columns** plus `pricing_version` (superseding the 3-column draft in `persistence-and-recovery.md` 3.4):

```sql
-- Mutually exclusive token columns on llm_usage:
input_tokens        int,    -- uncached input tokens (1.0x)
cache_read_tokens   int,    -- cached input tokens (0.05x-0.10x)
cache_write_tokens  int,    -- cache-write input tokens (1.25x)
output_tokens       int,    -- visible output tokens (1.0x output)
reasoning_tokens    int,    -- hidden thinking/reasoning tokens (1.0x output)
pricing_version     text    -- effective_from tag from pricing.yaml
```

### 6.2 Provider `usage_metadata` normalizer

`wikiwoowoo/llm/usage.py` normalizes raw LangChain `AIMessage.usage_metadata` + `response_metadata` into those 5 mutually exclusive counts (preventing double-counting of cached or reasoning tokens):

| Provider | Normalization (`re-check exact LangChain keys against live API in M1 unit test`) |
|---|---|
| **Anthropic** | `input = raw.input_tokens` (already exclusive); `cache_read = details.cache_read`; `cache_write = details.cache_creation`; `reasoning = details.reasoning` (if extended thinking enabled, subtracted if included in `output_tokens`); `output = visible_output` |
| **OpenAI** | `cache_read = input_details.cache_read`; `cache_write = input_details.get("cache_creation", 0)`; `input = max(0, total_input - cache_read - cache_write)`; `reasoning = output_details.reasoning`; `output = max(0, total_output - reasoning)` |
| **Google Gemini** | `cache_read = input_details.cache_read`; `cache_write = 0` (or explicit write field from 2027-01-12); `input = max(0, total_input - cache_read)`; `output = candidates_tokens`; `reasoning = output_details.reasoning` (`thoughts_token_count`) |

### 6.3 Pre-call reservation and settlement transaction

1. **Estimate:** `est_in = ceil(char_count / 3.2) * (1.3 if provider == "anthropic" else 1.0)`. Compute `reserved_usd = est_in * worst_input_rate + max_output_tokens * output_rate`.
2. **Reserve (one Postgres tx):** Lock `runs` row and `daily_spend` row for `current_date AT TIME ZONE 'UTC'`; verify `runs.cost_usd + reserved_usd <= effective_cap` (where `effective_cap = runs.cost_cap_usd - ANSWER_RESERVE_USD` for pre-write stages, else `runs.cost_cap_usd`); insert `llm_usage(state='reserved', reserved_usd=...)`; increment `runs.cost_usd += reserved_usd` and `daily_spend.reserved_usd += reserved_usd`.
3. **Settle (one Postgres tx):** Compute exact `actual_usd` using the `pricing.yaml` row active at `created_at` (`effective_from <= created_at`); update `llm_usage` to `state='settled'`, `cost_usd=actual_usd`, token columns, `latency_ms`, `trace_id`; adjust `runs.cost_usd += (actual_usd - reserved_usd)`; adjust `daily_spend.reserved_usd -= reserved_usd`, `daily_spend.spent_usd += actual_usd`. If `daily_spend.spent_usd + daily_spend.reserved_usd >= GLOBAL_DAILY_SPEND_CAP_USD`, set `service_flags.spend_capped` and trigger operator alert (D-55, D-67).
4. **Abandon on pre-billing failure / crash:** Set `state='abandoned'`; subtract `reserved_usd` from `runs.cost_usd` and `daily_spend.reserved_usd`. (If a provider timeout occurred after the request was sent, keep `reserved_usd` or mark `abandoned` per Decisions needed 2 in `cost-guardrails.md`.)

## 7. Timeouts, retries, and concurrency semaphores (REL-3, `pitfalls.md` 5.3–5.4)

To prevent retry multiplication (`pitfalls.md` 5.4) and overlapping timed-out retries (`pitfalls.md` 5.3):

| Control | Setting | Rationale |
|---|---|---|
| Per-provider/model `asyncio.Semaphore` | `LLM_MAX_CONCURRENCY_<PROVIDER>` divided by `worker_count` (defaults: Anthropic 15, OpenAI 20, Gemini 15 at launch) | Prevents bursts from triggering provider RPM/OTPM 429 storms |
| Provider SDK `max_retries` | **2** explicitly on Anthropic, OpenAI, **and** Gemini (overrides Gemini's default 6) | Honours `Retry-After` on 429 with bounded backoff |
| LangGraph node `RetryPolicy` | `max_attempts=2` on idempotent LLM nodes only, `retry_on` limited to non-handled transient infra errors (never `CostReserveReached`, `ProviderUnavailableError`, or validation errors) | Avoids multiplying SDK retries x fallback chain x node retries |
| Client HTTP timeout | `20 s` (`analyze`/`decompose`), `30 s` (`judge`/`rerank`), `60 s` (`decide`), `120 s` (`write`/`rewrite`) | Hard cap on each single attempt |
| Node timeout backstop | `300 s` (always > client timeout x retries) | Avoids `TimeoutPolicy` + `RetryPolicy` overlap bug (`pitfalls.md` 5.3) |

## 8. Embedding provider wrapper (D-09, D-62)

- **Launch default (`../05-performance/embeddings-benchmark-plan.md` 1):** OpenAI `text-embedding-3-small` with `dimensions=1536` (`OpenAIEmbeddings` from `langchain-openai`).
- **Alternate supported via config:** OpenAI `text-embedding-3-large` (`dimensions=1536`) or Google `gemini-embedding-001` (`GoogleGenerativeAIEmbeddings`, `output_dimensionality=1536`).
- **Interface (`EmbeddingClient`):**
  - `embed_documents(texts: list[str], titles: list[str] | None = None) -> list[list[float]]`: splits into batches of **<= 100** texts, calls provider with `30 s` timeout and `max_retries=2`. For Gemini models, passes `task_type="RETRIEVAL_DOCUMENT"` and **L2-renormalizes** every vector when `dimensions < 3072` (`embeddings-benchmark-plan.md` 1 & 2).
  - `embed_query(text: str) -> list[float]`: passes `task_type="RETRIEVAL_QUERY"` on Gemini, L2-renormalizes if truncated.
  - **Accounting:** Every call reserves and settles in `llm_usage` (`stage='embed_chunks'` or `'embed_query'`), charged to the calling run.
  - **No fallback:** If the embedding provider is unavailable after retries, ingestion of new articles fails visibly (`fetch.failed`, `reason="embedding_unavailable"`), and the run continues with reused articles and reports gaps (`concurrency-and-budgets.md` 8).

## 9. Tracing integration (OBS-3, D-37, ADR-008)

- Each worker initializes one async Langfuse client pointing at `LANGFUSE_HOST` (internal Docker network `http://langfuse-web:3000`) with a masking function redacting secrets, passwords, and tokens (`multi-user-and-security.md` 9).
- LangGraph `astream` passes a Langfuse `CallbackHandler` per run tagged with `user_id`, `run_id`, `chat_id`, `mode`, `preset_id`, and `flow_version`.
- **Failure isolation (ADR-008):** Langfuse SDK flush errors or unavailability are caught and logged at `WARNING`; they never fail or stall a research run.

---

## Open questions

1. Should `config/model-presets.yaml` support hot-reloading on `SIGHUP` or remain restart-only (`docker compose up -d --force-recreate api worker`, ~45 s per `../07-deployment/rollout-checklist.md` 4.2)?
2. Should `decide` in detailed mode use prompt caching from turn 1, or only when estimated loop context exceeds 2,048 tokens (above Anthropic's minimum cacheable token threshold, `re-check at implementation`)?
3. When OpenAI's Responses API vs Chat Completions API is auto-selected by `langchain-openai`, does `usage_metadata` report identical `reasoning` and `cache_read` keys? Must be locked down by a live M1 smoke test.

## Decisions needed

1. **How should `config/model-presets.yaml` changes take effect in production?**
   - (a) Read at process startup only; preset or pricing updates apply via a standard rolling restart (`deploy.sh` or `docker compose up -d --force-recreate`, ~45 s, with worker drain preserving in-flight runs).
   - (b) Support hot-reload via `SIGHUP` or DB-stored presets.
   - **Recommendation: (a).** Startup-only validation guarantees a bad preset or missing pricing entry fails fast before serving traffic and keeps git/VPS config as the single source of truth; in-flight runs already have their preset frozen in `runs.models`.

2. **When a provider returns `ModelRefusalError` or a Gemini safety block on an encyclopedic Wikipedia topic (false-positive safety filter on e.g. war, disease, or crime history), should `ModelGateway` fall back to the next provider in the chain?**
   - (a) Yes: treat `ModelRefusalError` and Gemini `prompt_feedback` safety blocks as fallback triggers so another provider in the chain can answer legitimately encyclopedic queries, while logging the refusal for operator review.
   - (b) No: fail the stage immediately on any refusal without trying another provider.
   - **Recommendation: (a).** Wikipedia contains legitimate historical/medical/violent topics that occasionally trigger overly sensitive safety filters on one provider; falling back once while logging keeps reliability high without weakening prompt-injection defenses (SEC-3).

3. **Should `ModelGateway` use LangChain's built-in `Runnable.with_fallbacks` or an explicit async fallback loop inside `ModelGateway`?**
   - (a) Explicit async loop inside `ModelGateway` wrapping each provider's `init_chat_model(...).with_structured_output(..., include_raw=True)` runnable.
   - (b) Built-in `Runnable.with_fallbacks`.
   - **Recommendation: (a).** Gives exact per-fallback cost reservations at the fallback model's price, clean in-process circuit-breaker skipping, proper Anthropic-only `cache_control` formatting (`pitfalls.md` 5.10), and accurate `model.fallback` event emission—all in ~60 lines of clear Python while still using `init_chat_model` and `with_structured_output` built-ins (D-03).
