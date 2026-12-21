# Cost guardrails and token accounting

Status: draft v0.1 (2026-12-21). Owner: 05-performance.

Requirements: MU-2, NFR-3, NFR-4, REL-2, REL-3, SEC-5, OBS-2, OPS-3, FR-15, FR-18. Decisions: D-34, D-41, D-45, D-55, D-61, D-62, D-63, D-67, D-68, D-70.

Inputs: `budgets-and-slos.md` (published prices, per-stage caps, provider caps), `../01-architecture/concurrency-and-budgets.md` section 6, `../01-architecture/persistence-and-recovery.md` section 3.4, `../01-architecture/adr/ADR-005-budget-and-cost-ledger.md` (open question 1).

## 1. Defence-in-depth cost layers

Cost is controlled at **six independent layers** in code — never by prompt instructions alone (ADR-005):

```mermaid
flowchart TB
  L1["1. Registration & submit rate limits<br/>5 reg/IP/h, 100 reg/h global, 10 submits/min (SEC-5)"] --> L2
  L2["2. Per-user daily run quota<br/>USER_DAILY_RUN_QUOTA = 20/day UTC (D-55)<br/>Bounds 1 user to <= USD 10/day worst case"] --> L3
  L3["3. Global daily spend cap<br/>GLOBAL_DAILY_SPEND_CAP_USD (D-55, D-67)<br/>503 'paused until 00:00 UTC' when tripped"] --> L4
  L4["4. Per-run cost cap + answer reserve<br/>RUN_COST_CAP_USD = 0.50 (D-41)<br/>Pre-call reservation in llm_usage"] --> L5
  L5["5. Stage token, step & budget caps<br/>3 searches / 3 fetches, max 10 turns, max_tokens,<br/>16-20 passages, 400 chunks/article, Tavily daily cap"] --> L6
  L6["6. Provider billing hard caps<br/>Account-level monthly caps on Anthropic / OpenAI / Google / Tavily"]
```

## 2. Per-run cost cap and `max_tokens`-bounded reservations (D-41, ADR-005)

### 2.1 Pre-call reservation formula (`budgets-and-slos.md` 2.3)

Every LLM and embedding call flows through one instrumented wrapper (`concurrency-and-budgets.md` 6.1) that reserves the **worst-case call cost** in Postgres (`llm_usage` + `runs.cost_usd` + `daily_spend.reserved_usd`) *before* opening the HTTP request:

```text
est_input_tokens  = ceil(char_count / 3.2) * tokenizer_multiplier   # 1.3 for Claude 4.7+, 1.0 otherwise
max_output_tokens = stage.max_completion_tokens                      # includes reasoning/thinking cap
reserved_usd      = (est_input_tokens  * model.worst_input_price_per_token)
                  + (max_output_tokens * model.output_price_per_token)
```

Rules that keep reservations safe without over-blocking:

1. **`worst_input_price_per_token`** uses the cache-write price (`1.25x` input) on stages with explicit caching enabled, and the standard uncached input price otherwise. For Haiku 5.5, code hard-rejects any prompt > 95k tokens before the call so the 5x >100k pricing cliff (`budgets-and-slos.md` 1) can never trigger.
2. **`max_completion_tokens`** on OpenAI (`gpt-6.2-sol`, `gpt-6-luna`) and `max_output_tokens` on Gemini bound **visible + hidden reasoning/thinking tokens combined** (`budgets-and-slos.md` 1, item 3). Set the API cap explicitly (e.g., `2,500` visible + `1,500` reasoning = `4,000` total on detailed `write`) so a runaway reasoning chain cannot overshoot the reservation.
3. **Cross-provider fallback (D-68):** if the primary model fails before producing a billable response, the primary `llm_usage` row is marked `abandoned` (releasing its reservation) and a new reservation is inserted priced at the **fallback model's** rate.
4. **Orphaned reservations on crash:** when the maintenance leader sweeps an expired run lease (`persistence-and-recovery.md` 5.2), it settles any `llm_usage` rows still in `state = 'reserved'` older than `RUN_LEASE_SECONDS` (60 s) as `abandoned` (subtracting `reserved_usd` from `runs.cost_usd` and `daily_spend.reserved_usd`), or keeps the conservative reservation if the provider might have billed the aborted request (see Decisions needed 2).

### 2.2 Exact `ANSWER_RESERVE_USD` per preset and fallback chain (resolves ADR-005 Open Question 1)

Before `write`, research-phase stages (`analyze`, `decompose`, `decide`, `embed_chunks`, `rerank`) may spend only up to `RUN_COST_CAP_USD - ANSWER_RESERVE_USD`. When a research reservation would cross that threshold, the research loop stops cleanly with gap reason `cost_cap` and hands collected `run_evidence` to `write` so the user still gets a cited answer (D-41).

Computed from `budgets-and-slos.md` sections 1 & 2.2 caps (detailed writer: `16k` generic input, `2.5k` visible / `4k` total output incl. reasoning; judge: `9k` input, `0.8k` visible / `1.8k` total output; Claude `1.3x` tokenizer; worst-case `1.25x` cache-write input):

| Preset / fallback chain | Worst-case writer reservation | Worst-case judge reservation | Sum (1 write + 1 judge) | Computed `ANSWER_RESERVE_USD` (+USD 0.01 buffer) | Fits USD 0.50 cap? |
|---|---|---|---|---|---|
| P1 Claude (Sonnet 5.5 + Haiku 5.5) | USD 0.0845 (`20.8k*2.50 + 3.25k*10`) | USD 0.0020 | USD 0.0865 | **USD 0.10** | Yes (USD 0.40 research room) |
| P2/P3 Gemini (3.8 Flash post-2027-01-01 or Hydrogen + Flash-Lite) | USD 0.0600 (`16k*1.875 + 4k*7.50`) | USD 0.0050 | USD 0.0650 | **USD 0.08** | Yes (USD 0.42 research room) |
| P4 OpenAI (`gpt-6.2-sol` + `gpt-6-luna`) | USD 0.0800 (`16k*2.50 + 4k*10`) | USD 0.0019 | USD 0.0819 | **USD 0.10** | Yes (USD 0.40 research room) |
| P5 OpenAI budget (`gpt-6.1-terra` + `gpt-6-luna`) | USD 0.0400 | USD 0.0019 | USD 0.0419 | **USD 0.06** | Yes (USD 0.44 research room) |
| P6 Mixed (Haiku research, Sonnet write, `gpt-6-luna` judge) | USD 0.0845 | USD 0.0019 | USD 0.0864 | **USD 0.10** | Yes (USD 0.40 research room) |
| P7 All small (Haiku 5.5 everywhere) | USD 0.0042 | USD 0.0020 | USD 0.0062 | **USD 0.02** | Yes (USD 0.48 research room) |
| **Any cross-provider fallback chain containing Sonnet 5.5 or `gpt-6.2-sol`** | **USD 0.0845** | **USD 0.0050** | **USD 0.0895** | **USD 0.10** | **Yes** |

**Rule (computed at startup, never hardcoded blindly):**

```text
ANSWER_RESERVE_USD(preset) = max(writer_max_res(m) for m in preset.write.chain)
                           + max(judge_max_res(m)  for m in preset.judge.chain)
                           + 0.01
```

Startup refuses to boot if `ANSWER_RESERVE_USD >= RUN_COST_CAP_USD * 0.5` (prevents pricing misconfiguration or accidentally adding a large/Opus-tier model to a fallback chain). If `validate_citations` triggers the optional single writer retry (`overview.md` 8.3), that retry runs only if unspent run budget covers a second writer reservation; otherwise the run drops invalid claims to gaps and finalizes as `completed_with_gaps`.

## 3. Global daily spend cap and per-user quotas (D-55, D-67, D-70)

### 3.1 Sizing `GLOBAL_DAILY_SPEND_CAP_USD` (`budgets-and-slos.md` 5.2)

`GLOBAL_DAILY_SPEND_CAP_USD` has **no default**: the app refuses to start unless the operator sets it explicitly (`overview.md` section 9).

**Sizing rule:**

```text
max_overshoot_usd        = GLOBAL_MAX_ACTIVE_RUNS * RUN_COST_CAP_USD
                         # USD 5 at cap 10; USD 25 at cap 50
safe_provider_daily_max  = floor(lowest_primary_provider_monthly_cap_usd / 31)
GLOBAL_DAILY_SPEND_CAP   <= min(operator_daily_budget_usd, safe_provider_daily_max) - max_overshoot_usd
```

Example: on Anthropic Start tier (USD 500/month cap, `budgets-and-slos.md` 5.2), `500 / 31 = USD 16.12/day`. At cap 10 (`max_overshoot = USD 5`), set `GLOBAL_DAILY_SPEND_CAP_USD <= 11` (supporting ~130 typical P1 runs/day, or ~240 P6 runs/day) until the account moves to Build tier (USD 1,000/month -> `<= USD 27/day`).

### 3.2 Behaviour when the global daily cap trips (D-67)

| Actor / flow | Behaviour |
|---|---|
| `daily_spend` check (in admission & submit) | Tripped when `spent_usd + reserved_usd >= GLOBAL_DAILY_SPEND_CAP_USD` |
| New `POST /v1/runs` | Rejected immediately with **`503 service_capacity_reached`**, body `"Paused until 00:00 UTC"`, header `Retry-After: <seconds until 00:00 UTC>` (D-67) |
| Runs already `running` | Allowed to finish up to their own USD 0.50 cap (source of `max_overshoot_usd`) |
| Runs already `queued` | Stay queued; UI shows `"Paused: daily service capacity reached, resumes at 00:00 UTC"` (`state-machine.md` 3) |
| Clarification replies (`POST /v1/runs/{id}/clarification`) | Still accepted; run re-queues with original `queue_ts` and starts after reset |
| Operator notification | Maintenance leader sets `service_flags.spend_capped`, logs `ERROR`, enqueues `operator_alert` email + webhook, pushes `service.paused` on user streams |
| Reset | Automatic at `00:00 UTC` (new `daily_spend` row, clears `spend_capped`, wakes admission); or immediate via `wikiwoowoo spend-cap set <usd>` CLI (writes `operator_audit`) |

### 3.3 Per-user daily run quota (D-55, MU-2, D-70)

- Default `USER_DAILY_RUN_QUOTA = 20` runs per UTC day (overridable per user via `users.daily_run_quota`).
- Enforced atomically inside the submit transaction under `SELECT ... FROM users WHERE id = $u FOR UPDATE` (`concurrency-and-budgets.md` 6.3). Duplicate `request_id` replays do **not** consume quota.
- **Spend bound without a per-user dollar cap (D-70):** `20 runs x USD 0.50 cap = USD 10.00/day` absolute worst case per user (`USD 0.80–2.60/day` typical on P1/P4, `USD 0.40–1.00/day` on P6).
- **Trigger to add a per-user daily USD cap later:** if the operator raises `USER_DAILY_RUN_QUOTA` above 50/day for power users or observes a single user triggering > 20% of the global daily cap consistently.

## 4. Non-LLM external costs: embeddings and Tavily fallback (`budgets-and-slos.md` 3, D-63)

### 4.1 Embeddings

- Charged to the ingesting run in `llm_usage` (`stage = 'embed_chunks'` for ingestion, `'embed_query'` for retrieval) and rolled into both `runs.cost_usd` and `daily_spend`.
- Worst-case single-article bound: `MAX_CHUNKS_PER_ARTICLE = 400` (`09-sources/extraction.md` 5) x 512 tokens = 204.8k tokens -> **USD 0.0041** on `text-embedding-3-small`, **USD 0.031** on `gemini-embedding-001`. Even 3 maximal articles stay under 10% of the USD 0.50 run cap.

### 4.2 Tavily discovery fallback (D-63)

Published Tavily pricing (read 2026-12-21, **re-check at implementation**; [Tavily pricing](https://docs.tavily.com/documentation/api-credits)):
- Always use `search_depth = "basic"` (**1 credit per search**; never `"advanced"` which costs 2 credits) with `include_domains = ["en.wikipedia.org"]`.
- Effective unit cost: free tier 1,000 credits/month; PAYG ~**USD 0.008 / search**; monthly plans ~USD 0.005–0.0075 / search.

**Cost ledger & guardrail rules:**

1. **Record every Tavily call in `llm_usage`** (or an equivalent cost-ledger entry with `provider = 'tavily'`, `model = 'search-basic'`, `stage = 'search_fallback'`, `cost_usd = TAVILY_USD_PER_CREDIT`) so Tavily spend counts honestly against both `runs.cost_usd` and `daily_spend`. (Worst case 3 searches = USD 0.024/run.)
2. **Dedicated daily credit guardrail:** add `TAVILY_DAILY_CREDIT_CAP` (default e.g. **500 credits/day** ≈ USD 4/day PAYG, or `monthly_plan_credits / 31`). Track daily credits in `daily_spend` (column `tavily_credits_used`). When reached:
   - Do **not** pause the whole service; instead, stop diverting searches to Tavily and fall back to waiting on the Wikimedia limiter (`concurrency-and-budgets.md` 7.1: "If Tavily fails or is not configured, the search keeps waiting on the limiter").
   - Emit `wk_tavily_fallback_total{outcome="capped"}` and alert the operator (`load-and-observability.md` 5.2).

## 5. Token accounting accuracy and `llm_usage` instrumentation (`budgets-and-slos.md` 6 M1)

### 5.1 Schema gap to close in `llm_usage`

`persistence-and-recovery.md` section 3.4 currently drafts three token columns: `input_tokens`, `output_tokens`, `cached_tokens`. Because **cache writes are billed at 1.25x** (Anthropic, OpenAI GPT-5.6+, Gemini 4) and **reasoning/thinking tokens are billed as output** (OpenAI, Gemini), storing only three columns makes cost auditing ambiguous and hides reasoning inflation.

**Required columns on `llm_usage` (extend `persistence-and-recovery.md` 3.4 before migration 001):**

| Column | Type | Meaning (always **mutually exclusive** buckets) |
|---|---|---|
| `input_tokens` | `int` | **Uncached** standard input tokens billed at 1.0x input rate |
| `cache_read_tokens` | `int` | Cached input tokens billed at 0.05x–0.10x rate (renames `cached_tokens`) |
| `cache_write_tokens` | `int` | Prompt-cache write tokens billed at 1.25x rate (0 if implicit/free) |
| `output_tokens` | `int` | **Visible** generated output tokens billed at output rate |
| `reasoning_tokens` | `int` | Hidden thinking/reasoning tokens billed at output rate (0 if none) |
| `pricing_version` | `text` | Version tag of `pricing.yaml` row used to compute `cost_usd` |

`cost_usd` is then one unambiguous linear combination across all three providers:

```text
cost_usd = (input_tokens       * p.input)
         + (cache_read_tokens  * p.cache_read)
         + (cache_write_tokens * p.cache_write)
         + ((output_tokens + reasoning_tokens) * p.output)
```

### 5.2 Provider `usage_metadata` normalization (avoid double-counting)

Provider APIs report overlapping vs disjoint fields differently (`re-check exact LangChain usage_metadata keys at implementation`):

| Provider | Raw API quirk | Normalization into our 5 mutually exclusive columns |
|---|---|---|
| **Anthropic** | `input_tokens` is **already exclusive** of `cache_read_input_tokens` and `cache_creation_input_tokens`; extended-thinking tokens (if enabled) appear inside `output_tokens` | `input = raw.input_tokens`; `cache_read = raw.cache_read_input_tokens`; `cache_write = raw.cache_creation_input_tokens`; `output = raw.output_tokens` (subtract thinking if separately exposed) |
| **OpenAI** | `prompt_tokens` is **inclusive** of `prompt_tokens_details.cached_tokens`; `completion_tokens` is **inclusive** of `completion_tokens_details.reasoning_tokens` | `cache_read = details.cached_tokens`; `cache_write = details.cache_write_tokens` (if exposed, else 0); `input = prompt_tokens - cache_read - cache_write`; `reasoning = details.reasoning_tokens`; `output = completion_tokens - reasoning` |
| **Google Gemini** | `prompt_token_count` is **inclusive** of `cached_content_token_count`; `thoughts_token_count` is reported separately alongside `candidates_token_count` | `cache_read = cached_content_token_count`; `input = prompt_token_count - cache_read`; `output = candidates_token_count`; `reasoning = thoughts_token_count` (verify inclusive vs exclusive in SDK unit test against live API!) |

**Mandatory unit + live-probe test:** during M1/M2, run 1 real call per provider with caching and reasoning active, verify `input + cache_read + cache_write == provider_total_input` and `output + reasoning == provider_total_output`, and assert `cost_usd` matches the provider console's logged cost to within 1%.

### 5.3 Versioned pricing config (`pricing.yaml`)

Store model rates in a checked-in, operator-overridable `pricing.yaml` with `effective_from` UTC dates so scheduled price changes (such as **Gemini 3.8 Flash doubling on 2027-01-01** and **Gemini 4 cache-write fees starting 2027-01-12**, `budgets-and-slos.md` section 1) take effect automatically without a code deploy:

```yaml
# Illustrative pricing.yaml entry (USD per 1M tokens)
models:
  google/gemini-3.8-flash:
    - effective_from: "2026-01-01T00:00:00Z"
      input: 0.75
      cache_read: 0.075
      cache_write: 0.75
      output: 3.75
    - effective_from: "2027-01-01T00:00:00Z"
      input: 1.50
      cache_read: 0.15
      cache_write: 1.50
      output: 7.50
```

Startup validation fails fast if any model referenced in `MODEL_PRESETS` or `EMBEDDING_MODEL` is missing from `pricing.yaml`.

### 5.4 Weekly billing reconciliation

Token accounting drifts silently when providers change prices, introduce new surcharge tiers, or bill aborted/timed-out requests.

- Run a weekly CLI report (`wikiwoowoo report spend --from <date> --to <date>`) that aggregates `llm_usage` by `(provider, model)` (both `settled` and `abandoned` rows) and compares against provider billing exports (Anthropic/OpenAI/Google usage CSVs or Billing APIs).
- **Acceptance bar:** tracked `settled` cost within **<= 3%** of provider invoice. Drift **> 5%** triggers an operator investigation: check `abandoned` call share (timeouts still billed by provider), uncounted reasoning/cache-write fields, or an unrecorded provider price change.

## 6. Cost alerts and abuse response

Alert definitions live in `load-and-observability.md` section 5.2; cost-specific thresholds and operator actions:

| Signal | Threshold | Operator action |
|---|---|---|
| Daily spend warning | **50%** of `GLOBAL_DAILY_SPEND_CAP_USD` before 12:00 UTC, or **80%** at any time | Check top-user SQL query and hourly registration rate |
| Hourly spend anomaly | 1-hour spend > **3x** trailing 7-day same-hour average (min USD 2) | Check for new accounts abusing open registration (D-55) or a fallback to a costlier model (D-68) |
| Global daily spend cap tripped | **100%** (`wk_spend_capped == 1`, D-67) | Service returns 503 until 00:00 UTC; disable abusive accounts via CLI, enable D-70 abuse playbook (email-domain allowlist / invite codes, then CAPTCHA) if under attack, or raise cap via CLI if organic |
| Per-run cap hits elevated | `end_reason = cost_cap` > **2%** of runs in 1 h | Inspect traces in Langfuse for runaway research loops, broken prompt caching, or huge reasoning outputs |
| Tavily credit cap approaching | **80%** of `TAVILY_DAILY_CREDIT_CAP` | Check Wikimedia limiter health & reuse rate; raise `TAVILY_FALLBACK_WAIT_SECONDS` or accept Wikimedia queueing |
| Unreconciled invoice drift | Weekly check > **5%** | Audit `pricing.yaml`, provider SDK `usage_metadata` mapping, and `abandoned` timeout rate |

## Open questions

1. What exact monthly budget does the operator set for launch (and what are the operator's current Anthropic/OpenAI/Google monthly caps)? This directly sets `GLOBAL_DAILY_SPEND_CAP_USD`.
2. What Tavily plan (free 1,000 credits/mo vs PAYG vs Project USD 30/mo) will the operator use at launch? This sets `TAVILY_DAILY_CREDIT_CAP`.
3. Should Langfuse's own built-in cost display be synced from `pricing.yaml`, or should operators treat Postgres `llm_usage` as the sole billing source of truth (ADR-008)? (ADR-008 already says `llm_usage` is authoritative for budgets.)

## Decisions needed

1. **Extend `llm_usage` schema with `cache_write_tokens`, `reasoning_tokens`, and `pricing_version` (updating `persistence-and-recovery.md` 3.4 before migration 001)?**
   - (a) Yes: store all 5 mutually exclusive token buckets (`input_tokens`, `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `reasoning_tokens`) plus `pricing_version`.
   - (b) Keep only the 3 drafted columns (`input_tokens`, `output_tokens`, `cached_tokens`) and fold cache writes and reasoning into `input_tokens` / `output_tokens`.
   - **Recommendation: (a).** Folding 1.25x cache writes into 1.0x `input_tokens` breaks cost math, and folding hidden reasoning into `output_tokens` hides the exact knob needed to tune `gpt-6.2-sol` and Gemini latency/cost.

2. **How should `abandoned` LLM reservations (worker crash or client timeout mid-call) be accounted in `daily_spend`?**
   - (a) Release `runs.cost_usd` on crash so the resumed run is not unfairly truncated, but keep 50% of `reserved_usd` (or full conservative estimate) counted in `daily_spend` until midnight UTC so crashes cannot cause silent daily overspend.
   - (b) Release both `runs.cost_usd` and `daily_spend.reserved_usd` fully on `abandoned`.
   - (c) Keep 100% charged to both `runs.cost_usd` and `daily_spend`.
   - **Recommendation: (a).** Protects the operator's global daily spend cap against provider-billed timeouts while preserving a fair USD 0.50 budget for an innocent resumed run.

3. **How should `ANSWER_RESERVE_USD` be configured (`ADR-005` Open Question 1)?**
   - (a) Compute automatically at startup per preset from the most expensive model in each stage's fallback chain (`max_writer_res + max_judge_res + USD 0.01`, yielding USD 0.10 for all mid-tier chains), failing startup if >= 50% of `RUN_COST_CAP_USD`.
   - (b) Static config value `ANSWER_RESERVE_USD = 0.10` regardless of preset.
   - (c) Reserve enough for two writer attempts (`~USD 0.18`) so the optional validation retry is always funded.
   - **Recommendation: (a).** Prevents silent drift if presets or prices change, guarantees 1 full write + judge pass on `cost_cap`, and leaves USD 0.40 for research.

4. **Add a dedicated `TAVILY_DAILY_CREDIT_CAP` alongside `GLOBAL_DAILY_SPEND_CAP_USD` (D-63)?**
   - (a) Yes (default 500 credits/day, or `monthly_plan / 31`), gracefully falling back to waiting on the Wikimedia limiter when hit, while also charging Tavily calls into `llm_usage` / `daily_spend`.
   - (b) No separate Tavily cap; rely only on `GLOBAL_DAILY_SPEND_CAP_USD`.
   - **Recommendation: (a).** Prevents a prolonged Wikimedia slowdown from exhausting a small Tavily plan (e.g. 1,000 free credits/month) in a single afternoon without pausing the whole service.
