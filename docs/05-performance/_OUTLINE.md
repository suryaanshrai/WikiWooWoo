# Outline of 05-performance/ (generated; do not edit)

Read slices with offset = L-number.

## `budgets-and-slos.md` (215 lines)
- L11 1. Price reference (published, read 2026-12-21, re-check at implementation)
- L38 2. Per-stage budgets per mode
  - L42 2.1 Fast mode (D-27, D-30, D-65)
  - L57 2.2 Detailed mode (D-27, D-31, D-35, D-48)
  - L73 2.3 Why the caps matter
- L79 3. Cost per run per candidate preset (estimates)
- L104 4. Provisional latency targets (to validate, not commitments)
- L126 5. Capacity model
  - L128 5.1 Demand per run (estimates)
  - L141 5.2 Throughput at global caps 10 and 50
  - L174 5.3 VPS sizing (reconciled with `07-deployment/topology.md` 7.2, D-71..D-74)
- L188 6. Measurement plan
- L199 Open questions
- L206 Decisions needed

## `cost-guardrails.md` (223 lines)
- L9 1. Defence-in-depth cost layers
- L23 2. Per-run cost cap and `max_tokens`-bounded reservations (D-41, ADR-005)
  - L25 2.1 Pre-call reservation formula (`budgets-and-slos.md` 2.3)
  - L43 2.2 Exact `ANSWER_RESERVE_USD` per preset and fallback chain (resolves ADR-005 Open Question 1)
- L69 3. Global daily spend cap and per-user quotas (D-55, D-67, D-70)
  - L71 3.1 Sizing `GLOBAL_DAILY_SPEND_CAP_USD` (`budgets-and-slos.md` 5.2)
  - L86 3.2 Behaviour when the global daily cap trips (D-67)
  - L98 3.3 Per-user daily run quota (D-55, MU-2, D-70)
- L105 4. Non-LLM external costs: embeddings and Tavily fallback (`budgets-and-slos.md` 3, D-63)
  - L107 4.1 Embeddings
  - L112 4.2 Tavily discovery fallback (D-63)
- L125 5. Token accounting accuracy and `llm_usage` instrumentation (`budgets-and-slos.md` 6 M1)
  - L127 5.1 Schema gap to close in `llm_usage`
  - L151 5.2 Provider `usage_metadata` normalization (avoid double-counting)
  - L163 5.3 Versioned pricing config (`pricing.yaml`)
  - L185 5.4 Weekly billing reconciliation
- L192 6. Cost alerts and abuse response
- L205 Open questions
- L211 Decisions needed

## `embeddings-benchmark-plan.md` (158 lines)
- L11 1. Launch default recommendation (D-09, D-62)
- L23 2. Candidate embedding models
- L36 3. Retrieval strategies under test (D-33)
- L60 4. Storage, dimensions, and pgvector HNSW sizing
  - L71 HNSW and filtered-scan settings
- L81 5. Benchmark protocol (aligned with E3 & E7 in `eval-design.md`)
  - L85 5.1 Benchmark corpus and relevance judgements
  - L95 5.2 Experimental matrix
  - L108 5.3 Metrics and exact formulas
  - L123 5.4 Decision rules
- L132 6. Switching the embedding model later (D-51, D-62)
- L143 Open questions
- L149 Decisions needed

## `load-and-observability.md` (210 lines)
- L9 1. Load testing tool and harness
  - L11 1.1 Tool choice: Locust (recommended)
  - L21 1.2 Stubbed external dependencies (zero cost, zero Wikipedia load)
- L42 2. Load test scenarios (S1–S7)
- L56 3. Metrics catalogue (OBS-2, OPS-3)
  - L62 3.1 API, streaming & auth
  - L75 3.2 Run lifecycle, queue & budgets (OBS-2)
  - L91 3.3 LLM, embeddings, Wikipedia & Tavily
  - L112 3.4 Postgres, notifications & maintenance
- L124 4. Dashboards (Grafana — optional remote collector, D-73)
- L136 5. Alerts (OPS-3, SLO error-budget burn)
  - L140 5.1 SLO burn-rate alerts (after M5 commits SLOs; `budgets-and-slos.md` section 4)
  - L150 5.2 Operational, reliability & cost alerts
- L169 6. Structured logging and trace correlation (OBS-1, OBS-3, SEC-4)
  - L173 6.1 Required fields
  - L191 6.2 Strict redaction rules (SEC-4, MU-1)
- L197 Open questions
- L201 Decisions needed

## `optimizations.md` (115 lines)
- L9 1. Optimization discipline (measure before tuning)
- L16 2. Ranked optimization backlog
- L35 3. Deep dives on the top items
  - L37 3.1 Item 1: Small-tier model for detailed research loop (P6 / P7)
  - L45 3.2 Item 2: Prompt-caching prefix discipline and write-vs-read breakeven
  - L56 3.3 Item 5: Retry-multiplication budget (`pitfalls.md` 5.4)
  - L74 3.4 Item 8: Reasoning-effort and `max_tokens` tuning
  - L81 3.5 Item 9: Unlocking cap-50 throughput via Wikimedia auth (D-40)
- L89 4. Anti-optimizations (explicitly rejected for v1)
- L100 Open questions
- L106 Decisions needed

