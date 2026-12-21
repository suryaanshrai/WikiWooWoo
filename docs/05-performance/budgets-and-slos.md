# Budgets and provisional SLOs

Status: draft v0.1 (2026-12-21). Owner: 05-performance.

Requirements: NFR-1, NFR-3, REL-3, REL-5, MU-2, OBS-2, FR-15, FR-18. Decisions: D-27, D-30, D-33, D-40, D-41, D-42, D-48, D-55, D-61, D-62, D-63, D-65, D-66, D-67, D-68.

Inputs: `../04-design-review/expected-performance.md` (token and latency estimates), `../01-architecture/concurrency-and-budgets.md` (caps, limiter, pools), `../01-architecture/overview.md` (graph shapes).

**Every number here is an estimate unless it is a published price or limit with a linked source.** D-42 says no latency SLOs until the first eval baseline exists. This doc therefore gives **provisional targets to validate**, a measurement plan, and budgets that code enforces (token caps, timeouts). Prices and limits below were read on 2026-12-21; each is marked "re-check at implementation" because all three providers changed prices during 2026.

## 1. Price reference (published, read 2026-12-21, re-check at implementation)

USD per million tokens, standard tier, short prompts.

| Provider | Model | Tier used here | Input | Cache read | Cache write | Output | Notes | Source |
|---|---|---|---|---|---|---|---|---|
| Anthropic | Claude Haiku 5.5 | small | 0.10 | 0.01 | 0.125 (5 min) | 0.50 | Prompts over 100k tokens cost 5x | [Claude pricing](https://platform.claude.com/docs/en/about-claude/pricing) |
| Anthropic | Claude Sonnet 5.5 | mid | 2.00 | 0.10 | 2.50 (5 min) | 10.00 | Cache hit is 0.05x input | same |
| Anthropic | Claude Opus 5.5 | large | 4.00 | 0.20 | 5.00 | 20.00 | Not proposed per run | same |
| Google | Gemini 3.1 Flash-Lite | small | 0.25 | 0.025 | none (implicit) | 1.50 | Output includes thinking tokens | [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing) |
| Google | Gemini 3.8 Flash | mid | 0.75, **1.50 from 2027-01-01** | 0.075, 0.15 from 2027-01-01 | none (implicit) | 3.75, **7.50 from 2027-01-01** | Price doubles 10 days after this doc | same |
| Google | Gemini Hydrogen (`gemini-4-hydrogen`) | mid | 1.50 | 0.075 | 1.25x input from 2027-01-12 | 7.50 | Implicit caching only | same |
| Google | Gemini Neon / Carbon (`gemini-4-neon`, `gemini-4-carbon`) | large | 3.00 / 4.00 | 0.15 / 0.20 | as above | 15.00 / 20.00 | Not proposed per run | same |
| Google | Gemini 3.1 Pro Preview | large | 2.00 | 0.20 | explicit cache has storage fee | 12.00 | Preview: tighter limits | same |
| OpenAI | gpt-6-luna | small | 0.10 | 0.01 | 0.125 (30 min) | 0.50 | Reasoning tokens billed as output | [OpenAI pricing](https://developers.openai.com/api/docs/pricing) |
| OpenAI | gpt-6.1-terra | mid (budget) | 1.00 | 0.05 | 1.25 | 5.00 | | same |
| OpenAI | gpt-6.2-sol | mid | 2.00 | 0.10 | 2.50 | 10.00 | Rejects `reasoning.effort = none` ([model page](https://developers.openai.com/api/docs/models/gpt-6.2-sol)) | same |
| OpenAI | gpt-6.3-astra | large | 8.00 | 0.40 | 10.00 | 40.00 | Not proposed per run | same |
| OpenAI | text-embedding-3-small / -large | embeddings | 0.02 / 0.13 | | | | 1536 / 3072 dims | [model page](https://developers.openai.com/api/docs/models/text-embedding-3-small) |
| Google | gemini-embedding-001 / gemini-embedding-2 | embeddings | 0.15 / 0.20 | | | | 3072 dims default, truncatable | [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing) |

Pricing facts that change the earlier estimates:

1. **Claude tokenizer.** Claude 4.7 and later produce about 30 percent more tokens for the same text ([Claude pricing](https://platform.claude.com/docs/en/about-claude/pricing)). All Claude rows below multiply generic token counts by 1.3.
2. **Cache writes are billed** on Anthropic (1.25x, 5-minute TTL), on OpenAI GPT-5.6 and later (1.25x for 30 minutes, 2.5x for 12 hours: [OpenAI prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching)), and on Gemini 4 from 2027-01-12. `expected-performance.md` priced only cache reads. Caching still wins when a prefix is read at least once more, but less than estimated.
3. **Thinking and reasoning tokens are billed as output** on Gemini and OpenAI. gpt-6.2-sol cannot turn reasoning off. The estimates add 0.5k (OpenAI, effort `low`) to 1k (Gemini) hidden output tokens per mid-tier call. Measure them.

## 2. Per-stage budgets per mode

Token counts are generic tokens (about `cl100k_base`). "Cap" values are enforced by code as `max_tokens` or input truncation; "typical" values are estimates to validate.

### 2.1 Fast mode (D-27, D-30, D-65)

| Stage | Model tier | Input typical / cap | Output typical / cap (`max_tokens`) | Latency typical (estimate) | Latency budget (timeout) |
|---|---|---|---|---|---|
| intake + admission | none | | | under 50 ms | 2 s |
| analyze (ambiguity + first query) | small | 1.5k / 3k | 250 / 600 | 0.8 to 2 s | 20 s |
| search x1 (Wikimedia, or Tavily under load, D-63) | none | | | 0.2 to 0.8 s, plus limiter wait | 45 s per op |
| fetch or reuse up to 3 (parallel `Send`) | embedding | 0 to 48k embedded | | 0 s (reuse) to 2 to 5 s | 45 s fetch + 30 s embed |
| retrieve (hybrid, unexpired) | embedding (query) | about 30 tokens | | 0.1 to 0.4 s | 5 s |
| answer | mid | 9k / 14k (12 to 16 passages) | 1.1k / 1.8k | 5 to 15 s | 120 s |
| validate citations (eval-gated, D-65) | none | | | under 50 ms | 1 s |
| light judge (candidate, D-30) | small | 5k / 8k | 300 / 600 | 1 to 2.5 s | 30 s |
| finalize | none | | | under 100 ms | 5 s |
| **Run total (no queue)** | | **about 11k LLM input** | **about 1.4k visible output** | **8 to 25 s** | **300 s (REL-5, D-66)** |

### 2.2 Detailed mode (D-27, D-31, D-35, D-48)

| Stage | Model tier | Input typical / cap | Output typical / cap | Latency typical (estimate) | Latency budget |
|---|---|---|---|---|---|
| analyze + free title lookups | small | 2k / 4k | 300 / 600 | 1 to 2.5 s | 20 s |
| decompose (max 3 sub-questions) | small | 1.5k / 3k | 300 / 600 | 0.8 to 2 s | 20 s |
| research loop (3 to 8 turns, step cap 10) | mid | 45k total, 60 percent cache reads / 80k total | 1.5k / 2k per turn, 6k total | 12 to 35 s | per turn 60 s |
| collect evidence (one retrieval per sub-question) | embedding | | | 0.2 to 0.6 s | 10 s |
| write (claims, labels, gaps, summary, topics) | mid | 11k / 16k (12 to 20 passages) | 1.3k / 2.5k | 8 to 20 s | 120 s |
| validate citations | none | | | under 50 ms | 1 s |
| runtime judge (model from preset, D-61) | small | 6k / 9k | 450 / 800 | 1 to 3 s | 30 s |
| revision loop (at most once, D-31) | mixed | 35k / 60k | 2.5k / 5k | 15 to 35 s | inside REL-5 |
| finalize | none | | | under 100 ms | 5 s |
| **Run total, no revision** | | **about 66k** | **about 3.3k visible** | **25 to 60 s** | **900 s (REL-5)** |
| **Run total, with revision** | | **about 100k** | **about 6k visible** | **45 to 95 s** | |

### 2.3 Why the caps matter

- `max_tokens` bounds the cost reservation (`cost-guardrails.md` section 2). A high cap only costs reservation headroom; Anthropic's OTPM limit counts generated tokens only, so a high cap has no rate-limit downside ([Claude rate limits](https://platform.claude.com/docs/en/api/rate-limits)).
- Input caps protect against long articles: passages per prompt are capped (16 fast, 20 detailed), not whole articles (`simplifications.md` 7.4).
- Haiku 5.5 switches to 5x prices above 100k prompt tokens. No stage may exceed 100k input on Haiku; the research loop cap (80k) keeps it under.

## 3. Cost per run per candidate preset (estimates)

Method: token counts from section 2 (detailed: composite question, no revision; fast: typical), prices from section 1, Claude counts x1.3, cache reads and writes as in section 1, reasoning output as in section 1 point 3, embeddings of 3 new articles (36k tokens) on `text-embedding-3-small` (USD 0.0007). Worst case = detailed with revision loop, long articles, 10 research turns.

| Preset (D-61) | Small stages | Mid stages (research, write/answer) | Judge | Fast run | Detailed run | Detailed worst case | Cost per 1,000 runs (50/50 mix) |
|---|---|---|---|---|---|---|---|
| P1 Claude | Haiku 5.5 | Sonnet 5.5 | Haiku 5.5 | USD 0.040 | USD 0.13 | USD 0.30 | USD 85 |
| P2 Gemini 3.x, before 2027-01-01 | 3.1 Flash-Lite | 3.8 Flash | 3.1 Flash-Lite | USD 0.017 | USD 0.050 | USD 0.12 | USD 34 |
| P2 Gemini 3.x, from 2027-01-01 | 3.1 Flash-Lite | 3.8 Flash | 3.1 Flash-Lite | USD 0.031 | USD 0.096 | USD 0.23 | USD 64 |
| P3 Gemini 4 | 3.1 Flash-Lite | Hydrogen | 3.1 Flash-Lite | USD 0.031 | USD 0.10 | USD 0.24 | USD 66 |
| P4 OpenAI | gpt-6-luna | gpt-6.2-sol | gpt-6-luna | USD 0.036 | USD 0.13 | USD 0.32 | USD 83 |
| P5 OpenAI budget | gpt-6-luna | gpt-6.1-terra | gpt-6-luna | USD 0.019 | USD 0.067 | USD 0.16 | USD 43 |
| P6 Mixed (small researcher) | Haiku 5.5 | research Haiku 5.5, write Sonnet 5.5 | gpt-6-luna (other provider) | USD 0.040 | USD 0.052 | USD 0.12 | USD 46 |
| P7 All small | Haiku 5.5 | Haiku 5.5 | Haiku 5.5 | USD 0.004 | USD 0.009 | USD 0.02 | USD 7 |

Reading the table:

- Every preset stays under the USD 0.50 per-run cap (D-41) even in the worst case. The cap fires only on bugs or loops.
- The Claude estimate (USD 0.13) is higher than `expected-performance.md` (USD 0.09) because of the 1.3x tokenizer and cache-write charges.
- The research loop is 55 to 65 percent of detailed-run cost on mid-tier presets. Moving it to a small model (P6) halves detailed cost; P7 cuts cost about 15x. Whether quality holds is the most valuable eval question (`optimizations.md` item 1).
- Embeddings are under 1 percent of run cost with any candidate model (`embeddings-benchmark-plan.md`).
- Tavily fallback searches (D-63) add a per-search fee; track them in the cost ledger (`cost-guardrails.md` 4).

Worked example (P1 detailed, generic tokens x1.3): research loop reads 35k cached tokens (USD 0.0035), writes 15.6k to cache (USD 0.039), sends 7.8k uncached (USD 0.016) and generates 2k output (USD 0.020) = USD 0.078; writer 14.3k in + 1.7k out = USD 0.046; analyze, decompose, judge on Haiku = USD 0.002; embeddings USD 0.0007. Total about USD 0.13.

## 4. Provisional latency targets (to validate, not commitments)

Definitions: latencies are measured from admission (`run.started`) to `run.finished`, excluding queue wait and clarification wait (A12 in `expected-performance.md`). Queue wait is reported separately.

| Metric | Provisional p50 | Provisional p95 | Basis | Validated by |
|---|---|---|---|---|
| Fast run active time | 15 s | 35 s | section 2.1 estimates | smoke eval live run (20 cases x preset), then production week 1 |
| Detailed run active time, no revision | 40 s | 75 s | section 2.2 | same |
| Detailed run active time, all | 45 s | 100 s | `expected-performance.md` Decisions 1(a) | same |
| Time to first progress event after admission | 1 s | 2 s | one DB write + NOTIFY | load test S1 |
| Submit API (`POST /v1/runs`) | 80 ms | 300 ms | one transaction | load test S1 |
| Event delivery lag (commit to browser) | 200 ms | 1 s | ADR-006 | load test S5 |
| Queue wait at global cap (not an SLO) | report only | report only | depends on load | dashboards |
| Notification: finish to browser toast | 1 s | 3 s | ADR-007 | load test S1 |
| Notification: finish to email accepted by SMTP (no tab) | 35 s | 2 min | 30 s ACK window + SMTP | integration test |

Rules for turning these into SLOs after the baseline (D-42):

1. Run the live smoke suite per preset (EVAL-1). Set each target to the measured p50/p95 plus 20 percent headroom, rounded.
2. Watch one week of production. If production p95 exceeds the eval-derived target by more than 25 percent, investigate before committing.
3. SLO window: 28 days; objective "95 percent of runs under the p95 target". Error budget burn alerts in `load-and-observability.md` 5.

## 5. Capacity model

### 5.1 Demand per run (estimates)

| Quantity | Fast | Detailed | Source |
|---|---|---|---|
| Active time (p50) | 15 s | 45 s | section 4 |
| Wikimedia requests, 30 percent reuse | about 3 | about 6 | `concurrency-and-budgets.md` 7.2 |
| LLM calls | 2 to 3 | 7 to 11 | section 2 |
| Mid-tier uncached input + cache writes (Claude ITPM counts these) | 12k | 38k | section 3 method |
| Mid-tier output tokens incl. reasoning | 1.4k to 2k | 3.5k to 5k | section 2 |
| Embedding tokens (new articles only) | 0 to 48k | 0 to 48k | A1 |
| CPU seconds (parse, chunk, tokenize) | 0.5 to 3 | 1 to 5 | `09-sources/extraction.md` |
| Postgres connections held at once | about 2 | about 2 | `concurrency-and-budgets.md` 9 |

### 5.2 Throughput at global caps 10 and 50

Mix assumption: 50 percent fast, 50 percent detailed; average active time 30 s.

| Resource | Cap 10 | Cap 50 | Bottleneck? |
|---|---|---|---|
| Runs per minute the slots allow (cap / 0.5 min) | about 20 | about 100 | |
| Wikimedia requests per minute needed (4.5 per run) | about 90 | about 450 | **Yes at cap 50.** Limiter is 150/min (D-40), so about 33 runs/min max without fallback |
| Same, with Tavily taking all searches (D-63) | about 60 Wikimedia | about 300 Wikimedia | Still over 150/min: fetches alone cap about 75 runs/min at 2 fetches per run |
| Wikimedia concurrency (3 permits, about 1 s per request) | 1.5 permits busy | saturated | 3 permits x 60 s = 180 req/min ceiling, close to the rate limit |
| Effective runs per minute at cap 50 | | **about 33 to 50** | Limiter-bound; runs show "waiting for Wikipedia" (D-40, D-63) |
| Mid-tier ITPM, P1 Claude (25k per run average) | 0.5M | 0.8M at 33 runs/min, 2.5M if the limiter were lifted | Anthropic Start tier Sonnet 5.5: 2M ITPM, 400k OTPM, 4,000 RPM ([rate limits](https://platform.claude.com/docs/en/api/rate-limits)). Start tier is enough at cap 10; Build tier (5M) needed if Wikimedia limits rise |
| Mid-tier TPM, P4 OpenAI (about 45k total tokens per run, cached tokens count) | 0.9M | 1.5M at 33 runs/min | gpt-6.2-sol Build tier is 1M TPM ([model page](https://developers.openai.com/api/docs/models/gpt-6.2-sol)). **Build tier is borderline at cap 10; Launch (4M) needed at cap 50** |
| Gemini spend-rate limit (rolling 10 min), P2 | about USD 7 per 10 min before 2027-01-01, about USD 13 after | about USD 21 per 10 min (at 33 runs/min) | **Tier 1 allows USD 10 per 10 min** ([Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits)). Tier 2 (USD 200) needed for P2/P3 at cap 10 after the price change, and at cap 50 |
| Provider monthly spend caps | P1 at 20 runs/min all day would be far above | | Anthropic Start tier: USD 500/month, Build USD 1,000/month ([rate limits](https://platform.claude.com/docs/en/api/rate-limits)). Set `GLOBAL_DAILY_SPEND_CAP_USD` below provider cap / 31 (`cost-guardrails.md` 3) |
| Ramp limits | | | Anthropic may 429 a sudden jump in usage even under ITPM ("ramp limit"); stagger the cap increase from 10 to 50 over days |
| Postgres connections | 59 (app only; 77 if Langfuse shares host Postgres) | 134 (app only; `max_connections >= 200` with existing site) | `07-deployment/topology.md` 7.4; `concurrency-and-budgets.md` 9 |
| Worker processes | 1 (25 runs each) | 2 to 3 | overview 5.1 |
| CPU (VPS, incl. Langfuse + Postgres + existing site) | 8 vCPU | 12 to 16 vCPU | `07-deployment/topology.md` 7.2 |
| RAM (VPS, incl. Langfuse ~6 GB + Postgres 3-8 GB) | 16 GB (24 GB preferred) | 32 GB (or move Langfuse off-box) | see 5.3 and `07-deployment/topology.md` 7.2 |
| Collection size (7-day TTL) | about 1.5k articles, 45k chunks | about 5k articles, 150k chunks, 3 to 4 GB with `vector(1536)` (~1.5 to 2 GB with `halfvec`) | `persistence-and-recovery.md` 8; `embeddings-benchmark-plan.md` 4 |

```mermaid
flowchart LR
  S["Run slots<br/>cap 10: ~20 runs/min<br/>cap 50: ~100 runs/min"] --> W{"Wikimedia limiter<br/>150 req/min, 3 concurrent"}
  W -->|"cap 10: ~90 req/min OK"| L["LLM provider limits<br/>check tier per preset"]
  W -->|"cap 50: ~450 req/min needed<br/>-> ~33 runs/min effective"| Q["'Waiting for Wikipedia'<br/>Tavily for searches (D-63)"]
  Q --> L
  L --> D["Postgres<br/>77 to 120 connections"]
```

Conclusion: **at cap 10 the service is comfortable on every resource except OpenAI Build tier TPM and the Gemini Tier 1 spend-rate limit (both only at sustained full load). At cap 50 the Wikimedia limiter is the binding constraint** (33 to 50 effective runs/min), and raising the cap beyond about 25 buys queue position changes but little throughput until Wikimedia limits rise (authenticated access, D-40).

### 5.3 VPS sizing (reconciled with `07-deployment/topology.md` 7.2)

Langfuse's official Docker Compose guide requires substantially more RAM (ClickHouse + web + worker + Redis + MinIO + its own Postgres) than the initial 2 to 4 GB assumption in ADR-008. Sizing below matches `07-deployment/topology.md` 7.2-7.3 (plus optional Prometheus/Grafana ~600 MB if co-located):

| Component | Cap 10 | Cap 50 |
|---|---|---|
| api (1 / 2 replicas) | 1.0 vCPU, 768 MB | 2.0 vCPU, 1.5 GB |
| worker (1 / 2-3 replicas) | 2.0 vCPU, 2 GB | 4.0-6.0 vCPU, 5-7.5 GB |
| Existing Postgres (app share: `shared_buffers` + HNSW page cache) | 1-2 vCPU, 3-4 GB | 2-4 vCPU, 6-8 GB |
| Langfuse stack (web, worker, ClickHouse, Redis, MinIO, Langfuse Postgres) | 2.5 vCPU, 6 GB | 4.5 vCPU, 8.5 GB |
| Prometheus + Grafana (optional on-box) | 0.2 vCPU, 600 MB | 0.3 vCPU, 800 MB |
| OS, Docker, user's existing site | 0.5 vCPU, 1.5 GB | 1.0 vCPU, 2 GB |
| **Recommended VPS** | **8 vCPU, 16 GB RAM (24 GB preferred), 160 GB SSD** | **12-16 vCPU, 32 GB RAM, 320 GB SSD** (or move Langfuse off-box and use 8 vCPU / 24 GB) |

## 6. Measurement plan

| Step | When | What | Output |
|---|---|---|---|
| M1 | First vertical slice | Instrument OBS-2 metrics and `llm_usage` with all token fields (`cost-guardrails.md` 5) | Per-stage tokens, latency, cost |
| M2 | Smoke eval baseline | 20 smoke cases x presets P1 to P5 (live mode, D-59), 3 repetitions | Per-stage p50/p95 latency and cost per preset; replaces sections 2 to 4 estimates |
| M3 | Same | Provider speed probe: 50 calls per model with fixed 2k-in / 500-out prompt, recording TTFT and output tokens/s | Model speed table (A4, A5 replaced) |
| M4 | Before launch | Load test plan `load-and-observability.md` (mocked) | Capacity confirmation for cap 10 |
| M5 | Launch week | Production dashboards; compare with M2 | Commit SLOs (section 4 rules) |
| M6 | Before raising cap above 10 | Load test with live Wikimedia at low rate + provider tier check | Go/no-go for cap 25, then 50 |

## Open questions

1. What provider tiers does the operator's account hold today on Anthropic, OpenAI and Google (RPM/TPM, monthly spend caps, Gemini spend-rate tier)? They decide whether cap 10 works on P4 and P2.
2. Is the Wikimedia limiter 150/min (D-40) or 120/min (`09-sources/recommendation.md` section 3)? The architecture uses 150; the sources doc recommends 120. At 120/min the effective cap-50 throughput drops to about 27 runs/min.
3. Will the operator move to Gemini 4 (Hydrogen) before 2027-01-01, given Gemini 3.8 Flash doubles in price that day?
4. What share of runs will be fast versus detailed? The capacity model assumes 50/50.

## Decisions needed

1. **What latency targets go into the provisional dashboards before the eval baseline (D-42)?**
   - (a) Section 4 targets (fast p50 15 s / p95 35 s; detailed p50 45 s / p95 100 s), labelled provisional, alerting only on gross breaches (2x).
   - (b) No targets at all until M2.
   - (c) Tighter targets (detailed p95 60 s) to push for small models.
   - **Recommendation: (a).** Dashboards need reference lines; alerting at 2x catches broken runs without pretending to be an SLO.

2. **What launch VPS size (reconciled with `07-deployment/topology.md` Decision 2)?**
   - (a) 8 vCPU / 16 GB RAM (24 GB preferred) / 160 GB SSD for cap 10 with Langfuse on the same box; upgrade to 12-16 vCPU / 32 GB (or move Langfuse off-box) before cap 50.
   - (b) 4 vCPU / 8 GB RAM for cap 10 with Langfuse moved to a separate host or disabled.
   - (c) 12-16 vCPU / 32 GB from day one.
   - **Recommendation: (a).** Langfuse (especially ClickHouse) needs ~6 GB RAM with hard limits (`07-deployment/topology.md` 7.2); 8 GB total would starve Postgres's HNSW page cache.

3. **When may the operator raise `GLOBAL_MAX_ACTIVE_RUNS` above 10?**
   - (a) Only after M6 passes and the provider tier for every model in both presets supports the cap-50 row of section 5.2.
   - (b) Whenever queue wait p95 exceeds 2 minutes.
   - (c) Fixed schedule (cap 25 after 2 weeks).
   - **Recommendation: (a).** Raising the cap without provider headroom converts queueing into 429s and fallbacks (D-68), which cost more and are less predictable.
