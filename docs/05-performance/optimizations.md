# Performance and cost optimization backlog

Status: draft v0.1 (2026-12-21). Owner: 05-performance.

Requirements: FR-3, FR-4, FR-5, FR-15, FR-18, FR-19, NFR-1..4, REL-3, REL-5, MU-2, OBS-2, EVAL-1, EVAL-2. Decisions: D-27, D-28, D-30, D-31, D-32, D-33, D-39, D-40, D-41, D-42, D-45, D-51, D-61, D-62, D-63, D-65, D-68.

Inputs: `budgets-and-slos.md` (cost breakdown, capacity bottlenecks), `embeddings-benchmark-plan.md` (halfvec, HNSW, rerank), `../04-design-review/expected-performance.md`, `../06-evals-tests/eval-design.md`, `../08-langgraph/pitfalls.md` section 5.4, `../10-ui-design/motion.md`.

## 1. Optimization discipline (measure before tuning)

1. **No optimization ships without a baseline.** Execute measurements M1–M3 (`budgets-and-slos.md` section 6) first so real stage latencies, token splits, and cost shares replace estimates.
2. **Quality hard gates are non-negotiable.** Every optimization that touches prompts, models, retrieval, chunking, or graph steps must pass `/eval --suite regression --repeat 3` (`eval-design.md` section 4): M1 citation validity = 100%, M11 budget adherence = 100%, M7 forbidden claims = 0, M15 injection resistance = 100%, and no statistically significant drop in composite quality `Q` (paired bootstrap p < 0.05).
3. **One variable at a time.** Never combine a model tier change, a prompt cache refactor, and a retrieval change in one experiment.
4. **Pareto front selection.** Evaluate model and pipeline optimizations on the three-way trade-off: composite quality `Q`, cost per run (USD), and active p50/p95 latency (`eval-design.md` section 2).

## 2. Ranked optimization backlog

Ranked by expected impact-to-effort ratio against the actual bottlenecks identified in `budgets-and-slos.md` (LLM research-loop cost, provider TPM/spend-rate caps, Wikimedia 150/min limiter at cap 50, VPS RAM for Postgres HNSW + Langfuse, and tail latency).

| Rank | Optimization | Area | Expected gain (est.) | Effort | Risk | Proving metric & gate | When |
|---|---|---|---|---|---|---|---|
| **1** | **Small-tier model for detailed research loop (P6 / P7)** (`budgets-and-slos.md` 3) | Cost, latency, TPM | **-50% to -60% detailed cost** (P6: USD 0.13 -> 0.052; P7: -> 0.009); **-5 to -12 s** p50; ~2x provider mid-tier TPM headroom | Low (preset config) | Medium (weaker query planning / wasted fetches) | E4 eval: `Q` within CI of P1/P4; useful-fetch rate drop <= 5 pp; hard gates 100% | Immediately after M2 baseline |
| **2** | **Prompt-caching prefix discipline & breakeven gating** | Cost, TTFT | **-20% to -35% research-loop input cost** on Claude/OpenAI/Gemini 4; avoids paying 1.25x cache-write surcharge on single-read prompts | Low (prompt layout) | Low | `cached_tokens / total_input_tokens >= 55%` in research loop; zero cache-write overhead on single-turn stages (`analyze`, `write`, `judge`) | Vertical slice (M1) |
| **3** | **Fast-mode step pruning & detailed revision-loop gate (E1, E2, E6)** | Latency, cost | Fast mode: **-1.5 to -4 s** p50 and **-15% cost** if light judge is unnecessary; Detailed: **-15 to -35 s** tail latency if 1 revision loop adds no `Q` gain | Low–Medium (eval + config flag) | Medium (FR-4 compliance on fast mode, D-65) | E1/E2/E6: smallest fast arm with M1 = 100% and `Q` within CI; keep detailed revision loop only if M2 or M5 gain > CI | Pre-launch evals |
| **4** | **Parallel article fetch (`Send`) + concurrent chunk embedding + threaded HTML parse** | Latency | **-3 to -8 s** on 3-new-article runs (overlap 3 fetches + `asyncio.to_thread` Lexbor parse + 100-chunk embed batches) | Low (core design) | Low (bounded by 3 Wikimedia permits & budget ledger) | Ingestion stage p95 < 6 s for 3 new articles under uncontended limiter (M2/M4) | Vertical slice (M1) |
| **5** | **Retry-multiplication cap & per-process provider circuit breaker** (`pitfalls.md` 5.4, D-68) | Tail latency (p95), availability | Cuts worst-case stage stall during a provider outage from **~18 min** down to **< 90 s** (inside REL-5 300 s / 900 s) | Low | Low (briefly skips recovering primary for 60 s) | Load test S4: 0% REL-5 timeouts during primary provider outage; fallback latency overhead < 10 s p95 | Before launch (M4) |
| **6** | **pgvector `halfvec(1536)` + HNSW `ef_search` & `iterative_scan` tuning** | VPS RAM, query p95 | **-50% vector + HNSW RAM** (~1.15 GB vs ~2.3 GB at 150k chunks); keeps HNSW resident in Postgres cache on 16 GB VPS | Low (schema + `SET LOCAL`) | Low (< 1% recall risk, verified offline) | `embeddings-benchmark-plan.md` Stage A: >= 99% Recall@12 retention; 150k-chunk query p95 < 40 ms | Before schema freeze |
| **7** | **Conditional (selective) LLM reranking in detailed mode** (D-33) | Cost, latency | Saves **~1.5–2.5 s** and **USD 0.003–0.009** on clear-winner queries while keeping reranker recall on hard/multi-hop queries | Medium | Low | E3 + follow-up: `Q` within CI of always-rerank; reranker triggered on <= 40% of detailed runs | Post-E3 (if R5 beats R3) |
| **8** | **Per-stage `max_tokens`, reasoning-effort & passage-count budgeting** | Tail latency, cost, reservation headroom | Cuts hidden reasoning output by **30%–50%** on OpenAI (`reasoning.effort = low`) and Gemini thinking; trims writer latency **-2 to -5 s** | Low (preset params) | Low–Medium (truncating writer below ~1.5k tok hurts coverage) | M2/M3: writer truncation rate < 1%; output tokens/s & reasoning-to-visible ratio in `llm_usage`; `Q` non-regression | After M2 baseline |
| **9** | **Wikimedia authenticated / higher-limit access (OAuth / API key, D-40) + `TAVILY_FALLBACK_WAIT_SECONDS` tuning** | Peak throughput (cap 50) | Lifts cap-50 bottleneck from **~33 runs/min** (150/min unauth) toward **~75–100 runs/min**; lowers Tavily spend | Medium (external approval + OAuth flow) | Low | Load test M6: `waiting_wikipedia` share < 15% at cap 50; Wikimedia 429 rate < 0.1% | Before raising cap > 10 (M6) |
| **10** | **Post-TTL re-fetch skip-embed on unchanged `content_sha256` & short negative-metadata hints** | Embedding cost, latency | Avoids re-chunking/re-embedding ~60%–80% of unchanged popular articles on day-8 re-fetch (still fetches revision metadata/HTML per D-51, or skips embed if rev unchanged) | Medium | Low (must still respect D-51 fetch budget & expiry rules) | Measure post-TTL re-fetch `content_sha256` match rate in week 2; saves 0.5–2 s per unchanged re-fetch | Post-launch (v1.1) |
| **11** | **Event-hub `LISTEN/NOTIFY` batching or 250 ms `max(seq)` poll fallback** (`overview.md` 7.3) | Postgres commit throughput | Removes cluster-wide `NOTIFY` commit serialization lock if event write rate exceeds ~100 events/s | Medium | Low (+100–250 ms event lag, still well under 1 s p95) | Load test S5 at cap 50: Postgres `LWLock:NotifyQueue` wait < 2% of commit time; event lag p95 <= 1 s | Only if S5 or prod shows `NOTIFY` contention |
| **12** | **Frontend collapsible-step animation frame-time check** (`10-ui-design/motion.md`) | UI smoothness (60 fps) | Guarantees zero jank on 20-step detailed timelines when expanding/collapsing detail drawers | Low (Playwright / DevTools trace) | Very low | 99th-percentile frame time <= 16.6 ms on 20-step timeline; switch from CSS Grid `0fr->1fr` to `clip-path` + `opacity` if > 16.6 ms | Frontend pre-launch |

## 3. Deep dives on the top items

### 3.1 Item 1: Small-tier model for detailed research loop (P6 / P7)

`budgets-and-slos.md` section 3 shows that the detailed research loop (`decide` turns, 3–8 turns, ~45k input tokens) accounts for **55%–65% of detailed-run cost** on mid-tier presets (P1 Claude: USD 0.078 of USD 0.13). Moving `decide` to a small model (Haiku 5.5 or `gpt-6-luna` or 3.1 Flash-Lite) while keeping a mid-tier model on `write` (P6) cuts detailed cost from **USD 0.13 to USD 0.052** (-60%) and roughly doubles effective mid-tier provider TPM capacity.

- **Failure modes to watch in E4:** small models can (a) issue redundant search queries, (b) fetch off-topic or disambiguation pages, or (c) stop researching prematurely before covering all 3 sub-questions.
- **Mitigations baked into the architecture:** `budget_ledger` enforces hard 3/3 caps; `fetch` rejects disambiguation pages by metadata; `decompose` explicitly lists the <= 3 sub-questions so the small researcher only tracks a short checklist.
- **Experiment:** run E4 (`eval-design.md` section 5) comparing P1, P2/P3, P4, P5, **P6 (mixed: small researcher, mid writer, cross-provider small judge)**, and **P7 (all small)** at `--repeat 3`. Adopt P6 (or P7 for fast mode) if it lands on the Pareto front with `Q` within the 95% CI of the best mid-tier preset.

### 3.2 Item 2: Prompt-caching prefix discipline and write-vs-read breakeven

As documented in `budgets-and-slos.md` section 1, **cache writes are billed at 1.25x input** on Anthropic (5-min TTL), OpenAI GPT-5.6+ (30-min TTL), and Gemini 4 (from 2027-01-12). Writing to a cache that is never read again *increases* cost by 25%.

| Stage | Calls sharing prefix within TTL | Cache strategy | Why |
|---|---|---|---|
| **Detailed research loop (`decide`)** | 3–8 turns within 15–45 s (well inside 5-min TTL) | **Enable explicit cache breakpoints** (system prompt + tool schemas + prior turns) | Write 1.25x once, read 0.05x–0.10x for 2–7 subsequent turns -> net breakeven after **1 cache read** (`1.25 + 0.05 = 1.30 < 2.00`) |
| **`analyze`, `decompose`, `write`, `judge`** | 1 call per run (system prompt shared across runs if identical across users!) | **Cache only the static system prompt + JSON schema** (if >= provider minimum cacheable prefix, e.g. 1,024–2,048 tokens, `re-check at implementation`); **never** mark per-run passages/questions as cacheable on 1-shot calls | Cross-run static system prompts stay hot under >= 1 run per 5 min; marking unique passages wastes 25% write surcharge |

**Golden rule for prefix stability:** Never inject dynamic values (`now()`, `run_id`, `searches_remaining: 2`, `cost_usd: 0.04`) into the system prompt or earlier message history. Always append remaining budget and current step metadata to the **latest user/tool message** so the prefix byte-matches across turns.

### 3.3 Item 5: Retry-multiplication budget (`pitfalls.md` 5.4)

Combining three retry layers naively causes runaway waits:

`SDK retries (default 6 on Gemini, 2 on Anthropic/OpenAI) x fallback chain (3 models) x LangGraph RetryPolicy (default 3)` = up to **54 attempts** and **> 15 minutes** on one stage, tripping REL-5 (300 s fast / 900 s detailed).

**Enforced retry budget:**

| Layer | Setting | Worst-case latency contribution (writer 120 s / other 60 s timeout) |
|---|---|---|
| Provider SDK `max_retries` | **Explicitly set `max_retries = 1`** on non-writer stages, **`max_retries = 2`** on writer (overrides Gemini default of 6) | Primary attempt + 1 short retry (~2 s backoff): capped by stage call timeout |
| Stage call timeout (per model in chain) | `analyze`/`decompose`/`judge`: **20–30 s**; `decide`: **45 s**; `write`: **90 s** (tighter than the 120 s ceiling so a fallback still fits) | |
| Cross-provider fallback chain (`with_fallbacks`, D-68) | Max **3 models** (primary + 2 backups across providers) | If primary times out (45 s) -> backup 1 responds in 3 s -> total **48 s** |
| Per-process circuit breaker (`concurrency-and-budgets.md` Decision 2) | Trip after **3 consecutive `429`/`5xx`/timeout failures in 60 s**; skip tripped model for **60 s**, then half-open probe | Subsequent runs hit backup in **3 s** instead of waiting 45 s each |
| LangGraph node `RetryPolicy` | **Disabled (`max_attempts = 1`)** on LLM nodes that already use `with_fallbacks`; allowed (`max_attempts = 2`) only on transient DB/serialization-conflict nodes | Eliminates multiplicative retries completely |

Worst-case total across a 3-model chain if all 3 time out: `3 x 45 s = 135 s` (`decide`) or `3 x 90 s = 270 s` (`write`) — both fail cleanly with `provider_unavailable` before hitting the REL-5 ceiling (300 s fast / 900 s detailed).

### 3.4 Item 8: Reasoning-effort and `max_tokens` tuning

`budgets-and-slos.md` section 1 notes that OpenAI `gpt-6.2-sol` cannot disable reasoning (`reasoning.effort = none` rejected) and bills reasoning tokens as output (USD 10/1M), and Gemini bills thinking tokens as output (USD 7.50/1M from 2027-01-01).

- Set `reasoning.effort = "low"` on OpenAI mid-tier models for `decide` and `write` (test `"medium"` only if E4 shows `Q` improves significantly); cap Gemini `thinking_budget` per stage in preset config (`re-check exact SDK param name at implementation`).
- Keep `write` passage input capped at **12–16 passages (fast)** and **12–20 passages (detailed)** (`budgets-and-slos.md` 2.3) ordered by `(article, section_ordinal)` to mitigate "lost in the middle" (`expected-performance.md` 6).

### 3.5 Item 9: Unlocking cap-50 throughput via Wikimedia auth (D-40)

`budgets-and-slos.md` section 5.2 proved that at cap 50, the **150 req/min unauthenticated Wikimedia limiter** caps effective throughput at **~33 runs/min** (~50 runs/min with Tavily offloading all searches), far below the ~100 runs/min slot capacity. Before raising `GLOBAL_MAX_ACTIVE_RUNS` past ~25:

1. Measure real cache-hit (reuse) rate during launch week — at 60% reuse (vs the 30% assumption), Wikimedia requests per run drop by ~40%, lifting effective throughput to ~50–60 runs/min without auth changes.
2. Apply for Wikimedia OAuth 2.0 / higher-rate client credentials per [Wikimedia API rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits) (D-40) to raise `WIKIMEDIA_RATE_PER_MIN` cleanly above 150/min.
3. Tune `TAVILY_FALLBACK_WAIT_SECONDS` (default 5 s): if Tavily fallback fires on > 20% of searches during normal traffic, raise to 8–10 s to control Tavily credit burn (`cost-guardrails.md` section 4); if user-visible `"Waiting for Wikipedia"` spikes while Tavily budget is ample, keep at 5 s.

## 4. Anti-optimizations (explicitly rejected for v1)

| Idea | Why rejected for v1 | Revisit condition |
|---|---|---|
| **Stream unvalidated answer tokens to browser** | Violates FR-4 ("unresolvable citations are rejected before delivery") and D-39 | Only if post-launch user feedback shows writer wait (> 15 s) is the top complaint, using claim-by-claim validated streaming |
| **Add PgBouncer or Redis for app state/queue** | Violates D-04, D-44, ADR-002; connection budget (59 at cap 10, 134 at cap 50) fits Postgres directly | Only above ~250 connections / > 3 worker replicas |
| **Relax LangGraph `durability="sync"` to `"async"`** | Violates D-45 and REL-2 (risks losing last step on crash, double-spending or re-running nodes) | Only if profiling proves checkpoint writes are > 10% of active run latency |
| **Cross-user semantic answer caching** | Risks MU-1 privacy leaks across users, stale answers on recency questions, and broken clarification/chat context | Never share answers across users; collection reuse (FR-12) already shares the safe layer |
| **Local self-hosted embedding model on VPS CPU** | Competes with Parsoid parsing and Postgres for CPU/RAM on an 8-vCPU VPS; API embeddings cost < USD 0.001–0.005/run (< 1% of cost) | Only if embedding API outage frequency exceeds SLA |
| **Prompt compression (LLMLingua / extractive trimming)** | Risk of dropping dates, negations, or qualifiers inside Wikipedia passages, hurting M2 groundedness | Never compress cited passages; tune chunk size (E7) and passage count instead |

## Open questions

1. Does Anthropic's cross-run system-prompt caching hit reliably at low launch traffic (e.g., < 1 run every 5 minutes), or should explicit cache breakpoints on single-shot stages (`analyze`, `write`, `judge`) be toggled on only above a traffic threshold (~15 runs/hour)?
2. On `gpt-6.2-sol` and Gemini Hydrogen, how much do `reasoning.effort = low` vs `medium` (and Gemini thinking budgets) affect M2 groundedness and M5 correctness on multi-hop questions? Measured in M2/E4.
3. What actual article reuse rate occurs in week 1 under the 7-day TTL (D-51)? (Capacity math assumes 30%; real-world topic clustering could be 10% or 60%.)

## Decisions needed

1. **Retry policy layering across SDK, `with_fallbacks`, and LangGraph `RetryPolicy` (`pitfalls.md` 5.4)?**
   - (a) Disable LangGraph node `RetryPolicy` on LLM nodes (`max_attempts = 1`), set explicit SDK `max_retries = 1` (2 for writer), rely on `with_fallbacks` (max 3 models) + per-process 60 s circuit breaker.
   - (b) Keep SDK `max_retries = 2` everywhere plus node `RetryPolicy(max_attempts=2)` on idempotent LLM nodes.
   - **Recommendation: (a).** Eliminates retry multiplication (up to 18x–54x worst case) and keeps failover well inside REL-5 active-time limits (300 s fast / 900 s detailed).

2. **Prompt-caching policy on single-shot stages (`analyze`, `write`, `judge`) at launch?**
   - (a) Enable explicit cache breakpoints only on multi-turn stages (detailed research loop) at launch; add static system-prompt caching on single-shot stages only once traffic exceeds ~15 runs/hour (where 5-min TTL read rate > 50%).
   - (b) Enable explicit cache breakpoints on all stages from day one.
   - (c) Rely only on implicit/automatic caching (no explicit cache writes on Anthropic).
   - **Recommendation: (a).** Avoids paying the 1.25x cache-write surcharge on low-traffic single-shot calls while capturing the full ~25%–35% savings inside the multi-turn research loop.

3. **Order of first three post-baseline optimization experiments?**
   - (a) Item 1 (small researcher P6/P7) -> Item 3 (fast-mode step pruning E1/E2 + revision-loop gate E6) -> Item 8 (reasoning-effort & `max_tokens` tuning).
   - (b) Optimize latency first (Item 3 -> Item 8 -> Item 1).
   - **Recommendation: (a).** Item 1 has the largest single payoff (halving detailed-run cost AND cutting latency/TPM) with zero code changes (preset swap).
