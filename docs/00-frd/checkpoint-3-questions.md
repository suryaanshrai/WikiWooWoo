# Checkpoint 3: Decisions needed

Consolidated open decisions from wave-3 documentation folders. **Resolved at checkpoint 3: see decisions-log D-71..D-78.** Recommended options are accepted unless D-71..D-77 say otherwise.

## 03-frontend

1. **Active-stage activity indicator: CSS pulsing dot (`10-ui-design/direction.md`) or `libraries.dev` Thinking Orbs (D-15)?** (`prebuilt-options.md`)
   - (a) Quiet CSS pulsing dot next to the live stage headline (matches `direction.md` anti-slop #14).
   - (b) `thinking-orbs` (`libraries.dev/orbs`) constrained to a single 16 px monochrome/accent slot mapping orb states to run phases, static under `prefers-reduced-motion`.
   - (c) Subtle rotating lucide icon per phase.
   - **Recommendation:** (a) for strict alignment with `direction.md`; (b) is an isolated single-component swap if you want the orb indicator.

2. **shadcn/ui headless primitive layer: Radix UI or Base UI?** (`prebuilt-options.md`)
   - (a) Radix UI (`@radix-ui/react-*`), the mature shadcn default matching borrowed `prompt-kit` / `Vercel AI Elements` snippets.
   - (b) Base UI (`@base-ui-components/react`).
   - **Recommendation:** (a).

3. **Client-side router: React Router v7 (library mode) or TanStack Router?** (`stack.md`)
   - (a) React Router v7 library mode + Zod search-param helper for `/map` filters.
   - (b) TanStack Router with Vite route-tree codegen and compile-time typed search params.
   - **Recommendation:** (a) — fewer than 10 routes, zero codegen overhead.

4. **When should OS notifications fire when permission is `granted`?** (`stack.md`)
   - (a) Only when the tab is hidden (`document.visibilityState === 'hidden'`); when visible, show in-app toast only (plus a Settings toggle for "Always").
   - (b) Always fire both toast and OS notification, even when the user is actively viewing the tab.
   - **Recommendation:** (a).

5. **Composer submit shortcut: `Enter` or `Cmd/Ctrl+Enter`?** (`screens.md`)
   - (a) `Enter` submits, `Shift+Enter` inserts a newline.
   - (b) `Cmd/Ctrl+Enter` submits, `Enter` inserts a newline.
   - **Recommendation:** (a).

6. **Failed run retry behavior ("Try again")?** (`screens.md`)
   - (a) One-click **Try again** submits a new run immediately (new `request_id`).
   - (b) **Try again** prefills the composer with the failed question and mode so the user reviews and submits manually.
   - **Recommendation:** (b) — avoids accidental daily-quota spend (`20/day`, D-55) and stays consistent with Research Map suggestions and inactivity "Ask again".

7. **Browser matrix for Playwright E2E in CI?** (`testing.md`)
   - (a) Chromium on every PR; Chromium + Firefox + WebKit nightly.
   - (b) All three browsers on every PR.
   - (c) Chromium only for v1.
   - **Recommendation:** (a).

8. **Linter & formatter: ESLint v9 (+ `jsx-a11y`) + Prettier, or Biome?** (`skills-and-tooling.md`)
   - (a) ESLint v9 flat config (`typescript-eslint`, `react-hooks`, `jsx-a11y`) + Prettier.
   - (b) Biome.
   - **Recommendation:** (a) — comprehensive `jsx-a11y` enforcement for WCAG 2.2 AA.

9. **How are SSE event TypeScript types shared with FastAPI?** (`skills-and-tooling.md`)
   - (a) Register SSE event Pydantic models in FastAPI's OpenAPI `components.schemas` and generate both REST and SSE types with `openapi-typescript`.
   - (b) Handwritten TypeScript interfaces in `src/lib/sse/types.ts` validated by contract tests only.
   - **Recommendation:** (a).

## 06-evals-tests (written by main session)

1. CI host: A) GitHub Actions (recommended) B) runner on VPS C) local only.
2. LLM mocking in graph tests: A) scripted fake chat model per node (recommended) B) cassettes only C) both.
3. Default judges per case: A) 3 (recommended) B) 1 smoke / 3 release C) 5.
4. Composite quality weights (eval-design 2): A) accept, revisit after calibration (recommended) B) equal weights.
5. Gate thresholds: A) provisional until first baseline (recommended) B) enforce now.
6. Case verification: A) verify all 57 cases against live Wikipedia in one agy Gemini run before baseline (recommended) B) only the 20 calibration cases.
7. Judge parallelism: A) max 2 judge subagents at a time (recommended) B) all parallel.
8. Eval cases location after implementation: A) move to `evals/cases/` (recommended) B) keep in docs.
9. Baseline approval: A) user approves via `--tag-baseline` (recommended) B) automatic on significant gain.


## 10-ui-design

*(Includes open decisions from pre-existing `direction.md` and `tokens.md` alongside the newly finished specs so the folder's checkpoint list is complete.)*

1. **Signature move: evidence trace vs live timeline vs pure neutral?** (`direction.md`)
   - (a) Evidence trace: one marker-yellow highlight linking claim, passage popover, source card, timeline step, and map claim node.
   - (b) Distinctive live timeline rail.
   - (c) Pure neutral polish, no signature move.
   - **Recommendation:** (a).

2. **Anti-slop rules enforcement?** (`direction.md`)
   - (a) Binding in design/code reviews.
   - (b) Advisory guidelines only.
   - **Recommendation:** (a).

3. **Product mode governing trade-offs (density vs expression)?** (`direction.md`)
   - (a) Operate first everywhere, with the answer as a Read surface (small allowance for larger type on the empty chat state only).
   - (b) Treat auth and empty states as Persuade surfaces with more expression.
   - **Recommendation:** (a).

4. **Answer prose typeface?** (`tokens.md`)
   - (a) Geist Sans everywhere, answer at `16/26 px`.
   - (b) Source Serif 4 for the answer only, Geist Sans for UI.
   - (c) Inter for UI and answer.
   - **Recommendation:** (a).

5. **Accent hue?** (`tokens.md`)
   - (a) Reference blue near Wikipedia's link colour (OKLCH hue `262`).
   - (b) Teal (hue `~190`).
   - (c) Neutral-only accent for primary buttons, blue only for links.
   - **Recommendation:** (a).

6. **Default UI text size?** (`tokens.md`)
   - (a) `13 px` (`text-sm`) for chrome, `14 px` for headlines and inputs (pending Windows 100%-scaling crispness check).
   - (b) `14 px` for chrome, `15 px` for headlines and inputs.
   - **Recommendation:** (a), falling back to (b) if `13 px` Geist looks thin on Windows.

7. **Collapsible step expansion technique?** (`motion.md`)
   - (a) CSS Grid `grid-template-rows: 0fr -> 1fr` + inner `opacity`/`translateY` (`220 ms`), instant under `prefers-reduced-motion`.
   - (b) Instant disclosure (`opacity`-only fade, no height animation).
   - (c) `motion` `layout` FLIP animation on the RunBlock container.
   - **Recommendation:** (a).

8. **View Transitions API in v1?** (`motion.md`)
   - (a) Progressive enhancement for chat switching and Research Map Graph/List toggle only, guarded by feature detection and `prefers-reduced-motion`.
   - (b) Skip View Transitions in v1; use simple `motion` opacity transitions on route outlets.
   - **Recommendation:** (a).

9. **Include the `Ctrl/Cmd+K` Command Palette in v1?** (`components.md`)
   - (a) Include in v1 (chat search, new chat, theme toggle, jump to Research Map and Settings).
   - (b) Defer to v1.1; rely on sidebar search and keyboard shortcuts in v1.
   - **Recommendation:** (a).

10. **Claim node colour on the Research Map?** (`components.md`)
    - (a) Marker-yellow (`--cite-highlight-strong`) diamond everywhere, extending the evidence trace onto the map.
    - (b) Muted cluster colour diamond (`11-research-map/visualization.md` 3).
    - **Recommendation:** (a).

11. **Mobile citation popover presentation (`<640 px`)?** (`screens.md`)
    - (a) Bottom sheet on `<640 px`; anchored floating popover on `>=640 px`.
    - (b) Anchored floating popover at all viewport widths.
    - **Recommendation:** (a).

12. **Desktop sidebar collapsed state (`>=1024 px`)?** (`screens.md`)
    - (a) Collapse completely to `0 px` (reopen via top-left button or `Ctrl/Cmd+B`).
    - (b) Collapse to a `52 px` icon-only mini-rail.
    - **Recommendation:** (a).

13. **Non-colour cue for the evidence-trace claim highlight (WCAG SC 1.4.1)?** (`accessibility.md`)
    - (a) Pair marker-yellow `cite-highlight` background with a `1 px` underline (`2 px` when pinned) in both normal and `forced-colors` modes.
    - (b) Marker-yellow background only in normal themes; add underline only under `@media (forced-colors: active)`.
    - **Recommendation:** (a).

14. **Live-region throttling window for streaming stage headlines?** (`accessibility.md`)
    - (a) `2,000 ms` debounce/coalesce on polite stage headlines (latest wins; urgent events bypass immediately).
    - (b) Announce every `visibility = 'headline'` event without throttling.
    - **Recommendation:** (a).


## 05-performance

*(Includes open decisions from pre-existing `budgets-and-slos.md` alongside the four newly finished performance docs so the folder's checkpoint list is complete.)*

1. **Provisional latency targets on dashboards before the first eval baseline (D-42)?** (`budgets-and-slos.md`)
   - (a) Fast p50 15 s / p95 35 s; detailed p50 45 s / p95 100 s, labelled provisional, alerting only on gross breaches (2x).
   - (b) No targets at all until M2.
   - (c) Tighter targets (detailed p95 60 s) to push for small models.
   - **Recommendation:** (a).

2. **Launch VPS size (reconciled with `07-deployment/topology.md` Decision 2)?** (`budgets-and-slos.md`)
   - (a) 8 vCPU / 16 GB RAM (24 GB preferred) / 160 GB SSD for cap 10 with Langfuse on the same box; upgrade to 12–16 vCPU / 32 GB (or move Langfuse off-box) before cap 50.
   - (b) 4 vCPU / 8 GB RAM for cap 10 with Langfuse moved to a separate host or disabled.
   - (c) 12–16 vCPU / 32 GB from day one.
   - **Recommendation:** (a).

3. **Gate for raising `GLOBAL_MAX_ACTIVE_RUNS` above 10?** (`budgets-and-slos.md`)
   - (a) Only after M6 load test passes and the provider tier for every model in both presets supports the cap-50 capacity row.
   - (b) Whenever queue wait p95 exceeds 2 minutes.
   - (c) Fixed schedule (cap 25 after 2 weeks).
   - **Recommendation:** (a).

4. **Initial default embedding model before the benchmark runs (D-09, D-62)?** (`embeddings-benchmark-plan.md`)
   - (a) OpenAI `text-embedding-3-small` (1,536 dims), upgraded only if the benchmark shows a >= 3 pp statistically significant Strict Recall@12 or nDCG@10 gain from `gemini-embedding-001` (1,536) or `text-embedding-3-large` (1,536).
   - (b) Google `gemini-embedding-001` (1,536 dims, `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY`) from day one.
   - (c) OpenAI `text-embedding-3-large` (1,536 dims MRL) from day one.
   - **Recommendation:** (a).

5. **pgvector column type for `chunks.embedding`?** (`embeddings-benchmark-plan.md`)
   - (a) `halfvec(1536)` with `halfvec_cosine_ops` HNSW (verified for >= 99% recall retention in Stage A, fallback to `vector(1536)` if below).
   - (b) `vector(1536)` with `vector_cosine_ops` HNSW (as drafted in `persistence-and-recovery.md` 3.5).
   - **Recommendation:** (a) — halves vector + HNSW RAM (~1.15 GB vs ~2.3 GB at 150k chunks).

6. **Offline retrieval benchmark corpus & labelling before launch?** (`embeddings-benchmark-plan.md`)
   - (a) 30 answerable seed questions + ~50 distractor articles (~4k–6k chunks), Claude-drafted graded qrels with user spot-checking 5–10 queries, plus a 150k-chunk synthetic HNSW latency probe.
   - (b) Skip offline retrieval qrels and rely solely on end-to-end `/eval` `Q` across models.
   - **Recommendation:** (a).

7. **Retry policy layering across SDK, `with_fallbacks`, and LangGraph `RetryPolicy` (`pitfalls.md` 5.4)?** (`optimizations.md`)
   - (a) Disable LangGraph node `RetryPolicy` on LLM nodes (`max_attempts = 1`), set explicit SDK `max_retries = 1` (2 for writer), rely on `with_fallbacks` (max 3 models) + per-process 60 s circuit breaker.
   - (b) Keep SDK `max_retries = 2` everywhere plus node `RetryPolicy(max_attempts=2)` on idempotent LLM nodes.
   - **Recommendation:** (a).

8. **Prompt-caching policy on single-shot stages (`analyze`, `write`, `judge`) at launch?** (`optimizations.md`)
   - (a) Enable explicit cache breakpoints only on multi-turn stages (detailed research loop) at launch; enable static system-prompt caching on single-shot stages only once traffic exceeds ~15 runs/hour.
   - (b) Enable explicit cache breakpoints on all stages from day one.
   - (c) Rely only on implicit/automatic caching.
   - **Recommendation:** (a) — avoids paying 1.25x cache-write surcharges on low-traffic single-shot calls.

9. **Order of first three post-baseline optimization experiments?** (`optimizations.md`)
   - (a) Small researcher model (P6/P7) -> fast-mode step pruning & revision-loop gate (E1/E2/E6) -> reasoning-effort & `max_tokens` tuning.
   - (b) Latency-first ordering (E1/E2/E6 -> `max_tokens` -> P6/P7).
   - **Recommendation:** (a).

10. **Load-testing tool for scenarios S1–S7?** (`load-and-observability.md`)
    - (a) Locust (Python) with a `gevent` fetch-SSE user and integrated Postgres invariant checks (I1–I11).
    - (b) k6 with a custom-compiled `xk6-sse` binary and a separate Python post-check script.
    - **Recommendation:** (a).

11. **Where Prometheus and Grafana run at launch?** (`load-and-observability.md`)
    - (a) Optional `monitoring` Compose profile on the VPS only if VPS >= 24 GB RAM; on a 16 GB VPS, scrape from a remote/managed collector and run leader-based Postgres alerts via `OPS_WEBHOOK_URL` / `OPS_ALERT_EMAIL`.
    - (b) Always run Prometheus + Grafana on the same VPS regardless of RAM.
    - (c) Skip Prometheus at launch; rely solely on Langfuse + Postgres SQL queries.
    - **Recommendation:** (a).

12. **When load tests S1–S7 are required as a gate?** (`load-and-observability.md`)
    - (a) Full S1–S6 before launch (M4) and before any `GLOBAL_MAX_ACTIVE_RUNS` increase above 10 (M6); 2-hour soak S7 before launch and major persistence/concurrency refactors.
    - (b) S1–S5 on every PR in CI.
    - (c) Manual ad-hoc runs only.
    - **Recommendation:** (a).

13. **Extend `llm_usage` schema with `cache_write_tokens`, `reasoning_tokens`, and `pricing_version` (`persistence-and-recovery.md` 3.4)?** (`cost-guardrails.md`)
    - (a) Yes: store all 5 mutually exclusive token buckets (`input_tokens`, `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `reasoning_tokens`) plus `pricing_version`.
    - (b) Keep only the 3 drafted columns (`input_tokens`, `output_tokens`, `cached_tokens`) and fold cache writes/reasoning into them.
    - **Recommendation:** (a).

14. **Accounting for `abandoned` LLM reservations (crash or timeout mid-call) in `daily_spend`?** (`cost-guardrails.md`)
    - (a) Release `runs.cost_usd` on crash so the resumed run keeps its fair USD 0.50 cap, while keeping 50% (or conservative estimate) of `reserved_usd` counted in `daily_spend` until 00:00 UTC.
    - (b) Release both `runs.cost_usd` and `daily_spend.reserved_usd` fully.
    - (c) Keep 100% charged to both `runs.cost_usd` and `daily_spend`.
    - **Recommendation:** (a).

15. **How `ANSWER_RESERVE_USD` is configured (`ADR-005` Open Question 1)?** (`cost-guardrails.md`)
    - (a) Compute automatically at startup per preset from the most expensive model in each stage's fallback chain (`max_writer_res + max_judge_res + USD 0.01`, yielding USD 0.10 for all mid-tier chains), failing startup if >= 50% of `RUN_COST_CAP_USD`.
    - (b) Static config value `ANSWER_RESERVE_USD = 0.10` regardless of preset.
    - (c) Reserve enough for two writer attempts (`~USD 0.18`) so the optional validation retry is always funded.
    - **Recommendation:** (a).

16. **Add a dedicated `TAVILY_DAILY_CREDIT_CAP` alongside `GLOBAL_DAILY_SPEND_CAP_USD` (D-63)?** (`cost-guardrails.md`)
    - (a) Yes (default 500 credits/day, or `monthly_plan / 31`), gracefully falling back to waiting on the Wikimedia limiter when hit, while also charging Tavily calls into `llm_usage` / `daily_spend`.
    - (b) No separate Tavily cap; rely only on `GLOBAL_DAILY_SPEND_CAP_USD`.
    - **Recommendation:** (a).


## 07-deployment

*(Includes open decisions from pre-existing `topology.md`, `compose-and-config.md`, and `reverse-proxy.md` alongside the three newly finished deployment docs so the folder's checkpoint list is complete.)*

1. **Where does Langfuse's own database live?** (`topology.md`)
   - (a) Langfuse's own Postgres container inside a separate `langfuse` Compose project, built from Langfuse's official file.
   - (b) A separate database and role on the existing Postgres, Langfuse in the same Compose project as the app (ADR-008 as written).
   - (c) Langfuse on a second small VPS.
   - **Recommendation:** (a) — keeps ~20 connections and Langfuse migrations off the shared cluster; move to (c) if VPS RAM < 16 GB or at cap 50.

2. **Minimum VPS for launch at cap 10?** (`topology.md`, reconciled with `05-performance` #2)
   - (a) 8 vCPU, 16 GB RAM (24–32 GB preferred), 160 GB disk, everything on one box.
   - (b) 4 vCPU, 8 GB RAM, Langfuse moved to another host or disabled.
   - (c) Whatever the current VPS has, with the global cap lowered to fit.
   - **Recommendation:** (a).

3. **Where are app Docker images built?** (`compose-and-config.md`)
   - (a) CI builds, scans, and pushes to a private registry (e.g. GHCR); VPS only pulls by tag.
   - (b) Build on the VPS with `docker compose build`.
   - **Recommendation:** (a).

4. **How much `api` downtime per deploy is acceptable?** (`compose-and-config.md`)
   - (a) Low downtime: 1 `api` container (~5–15 s of 502 per deploy; clients reconnect and retry idempotently), moving to 2 replicas at cap 50.
   - (b) Zero downtime from day one: 2 `api` containers restarted one at a time behind a health-checked proxy upstream.
   - **Recommendation:** (a) at launch.

5. **How are secrets stored on the VPS?** (`compose-and-config.md`)
   - (a) One file per secret in `/opt/wikiwoowoo/secrets` (`0400`, uid `10001`), mounted as Compose secrets.
   - (b) A single `.env` file (`0600`) passed as environment variables.
   - (c) Encrypted in git with `sops` + `age`, decrypted at deploy.
   - **Recommendation:** (a).

6. **Who sets security headers and CSP?** (`reverse-proxy.md`)
   - (a) The app, on every response.
   - (b) The reverse proxy.
   - (c) Both (proxy for HSTS, app for the rest).
   - **Recommendation:** (a).

7. **How does the operator reach Langfuse?** (`reverse-proxy.md`)
   - (a) SSH tunnel only (`ssh -L 3000:127.0.0.1:3000`), Langfuse published on loopback only.
   - (b) An operator subdomain through the reverse proxy with an IP allowlist plus Langfuse login.
   - (c) An operator subdomain with Langfuse login only.
   - **Recommendation:** (a).

8. **Backup tooling and offsite encryption for `wikiwoowoo` logical dumps (OPS-2)?** (`database-ops.md`)
   - (a) `pg_dump -Fc` (with D-70 exclusions) + `restic` to an offsite S3-compatible bucket (AES-256 encryption, built-in pruning and `restic check`).
   - (b) `pg_dump -Fc` encrypted with `age` + uploaded with `rclone`.
   - (c) Cluster-wide `pgBackRest` / `WAL-G` continuous WAL archiving (adds PITR, affects the shared Postgres cluster's WAL config).
   - **Recommendation:** (a).

9. **Backup cadence and RPO at launch?** (`database-ops.md`)
   - (a) Daily at 04:00 UTC (RPO <= 24 h) plus pre-deploy dump before contract migrations.
   - (b) Every 6 hours (RPO <= 6 h) plus pre-deploy dump.
   - **Recommendation:** (a) at launch, switching to (b) via cron once user volume warrants RPO <= 6 h.

10. **Schedule for `REINDEX INDEX CONCURRENTLY chunks_hnsw`?** (`database-ops.md`)
    - (a) Condition-triggered only when HNSW bytes/live-chunk > 2x baseline or retrieval p95 regresses > 50% (relying on tuned autovacuum day-to-day).
    - (b) Unconditional weekly Sunday cron reindex.
    - **Recommendation:** (a).

11. **Primary alert delivery channel (`OPS_WEBHOOK_URL` + email vs email only)?** (`observability-and-alerts.md`)
    - (a) Both `OPS_WEBHOOK_URL` (e.g. ntfy/Telegram/Discord) and `OPS_ALERT_EMAIL`, with built-in maintenance-leader alert evaluation active from day one.
    - (b) `OPS_ALERT_EMAIL` only.
    - **Recommendation:** (a) — SMTP outages silence email-only alerts.

12. **External uptime monitor and dead man's switch provider?** (`observability-and-alerts.md`)
    - (a) Managed free-tier pair: Healthchecks.io (leader + backup heartbeats) plus UptimeRobot or Better Stack (`/readyz` + TLS cert expiry check).
    - (b) Self-hosted Uptime Kuma on a second VPS.
    - (c) Host-only checks (no external monitor).
    - **Recommendation:** (a).

13. **Langfuse trace retention window (ClickHouse + MinIO)?** (`observability-and-alerts.md`)
    - (a) 30 days (matches D-49 checkpoint retention; ~10–15 GB at 1,000 runs/day).
    - (b) 14 days (~5–7 GB).
    - (c) 7 days (matches D-51 index TTL).
    - **Recommendation:** (a) on >= 160 GB disk, dropping to (b) if disk usage exceeds 70%.

14. **Back up Langfuse's Postgres metadata database (`langfuse_postgres_data`)?** (`observability-and-alerts.md`, referenced by `topology.md` 6)
    - (a) Small nightly encrypted `pg_dump` of `langfuse_postgres_data` uploaded alongside app backups (ClickHouse traces and MinIO blobs excluded).
    - (b) No backup of any Langfuse data (re-create project and keys manually after total loss).
    - (c) Back up ClickHouse and MinIO in addition to Langfuse Postgres.
    - **Recommendation:** (a).

15. **Launch rollout sequence: short invite-only beta first or direct to open registration?** (`rollout-checklist.md`)
    - (a) Operator private smoke -> 3–7 day `invite_only` beta with trusted testers -> `REGISTRATION_MODE=open`.
    - (b) Operator private smoke -> immediate `REGISTRATION_MODE=open`.
    - **Recommendation:** (a).

16. **Pre-wire the Level 3 CAPTCHA hook behind a feature flag at launch, or implement only if attacked?** (`rollout-checklist.md`)
    - (a) Ship Level 1–2 controls plus an off-by-default Cloudflare Turnstile hook behind `CAPTCHA_ENABLED=false`.
    - (b) Ship only Level 1–2 controls (`registration_mode = open | invite_only | domain_allowlist | closed`) in v1; add CAPTCHA only if attacked.
    - **Recommendation:** (b) to keep v1 lean (D-55); choose (a) if rapid public traffic is expected immediately at launch.

17. **Transactional email sending domain strategy?** (`rollout-checklist.md`)
    - (a) Dedicated subdomain (`noreply@mail.research.example.com`) with its own SPF, DKIM, and DMARC (`p=quarantine`) via a transactional SMTP provider.
    - (b) Send directly from the apex domain (`noreply@example.com`).
    - **Recommendation:** (a).


## 11-research-map

*(Includes open decisions from pre-existing `feature-spec.md`, `data-and-pipeline.md`, and `visualization.md` alongside the newly finished `evaluation.md` and `implementation-plan.md` so the folder's checkpoint list is complete.)*

1. **Are sub-questions (detailed mode, D-48) their own nodes?** (`feature-spec.md`)
   - (a) No: list them with coverage in the question's side panel.
   - (b) Yes: `subquestion` nodes between question and articles.
   - (c) Only inside the local (focus) graph.
   - **Recommendation:** (a).

2. **Are archived chats included in the all-chats map?** (`feature-spec.md`)
   - (a) Excluded by default, with an "Include archived" toggle.
   - (b) Always included.
   - (c) Never included.
   - **Recommendation:** (a).

3. **When a topic links to a Wikipedia page the user also cited, how is it drawn?** (`feature-spec.md`)
   - (a) One merged topic node with a "read" ring and the article's details.
   - (b) Two nodes (topic and article) joined by an `is` edge.
   - **Recommendation:** (a).

4. **How are topics canonicalised?** (`data-and-pipeline.md`)
   - (a) Wikipedia title lookup in the map job: cited-article match, batched exact titles with redirects, then a capped strict search.
   - (b) The same lookup at run finalize for every run.
   - (c) Embedding similarity between labels, no Wikipedia ids.
   - (d) An LLM merge pass over the topic list.
   - **Recommendation:** (a).

5. **Which model tier writes the insights?** (`data-and-pipeline.md`)
   - (a) Small tier of the operator preset (`map_insights` stage), evals (`EM-2`) may upgrade to mid tier.
   - (b) Mid tier from the start.
   - **Recommendation:** (a).

6. **Where is map LLM spend recorded?** (`data-and-pipeline.md`)
   - (a) In `llm_usage` with nullable `run_id` plus `map_id` (exactly one set).
   - (b) A separate `map_usage` table.
   - **Recommendation:** (a).

7. **What caps apply to insight generation?** (`data-and-pipeline.md`)
   - (a) 10 generations per user per day, 1 active job per user, 2 global, USD 0.10 per job, inside the global daily spend cap.
   - (b) No per-user quota; only the global daily spend cap.
   - (c) Insights only for chats, no all-chats summary, until usage is known.
   - **Recommendation:** (a).

8. **Which graph renderer?** (`visualization.md`)
   - (a) Sigma.js v4 + graphology (WebGL).
   - (b) react-force-graph 2D (Canvas, d3-force).
   - (c) Cytoscape.js (Canvas, WebGL preview).
   - **Recommendation:** (a).

9. **Are claim nodes shown by default in the all-chats map?** (`visualization.md`)
   - (a) Hidden until a node is focused or the Claims filter is on.
   - (b) Always shown.
   - **Recommendation:** (a).

10. **Wrong-link rate hard gate (`RM-C1`) for Wikipedia canonicalisation?** (`evaluation.md`)
    - (a) `<= 1.0%` wrong-link rate hard gate, favouring `not_found`/`disambiguation` over speculative merges.
    - (b) `<= 5.0%` wrong-link rate to maximise recall.
    - (c) Informational metric only, no hard gate.
    - **Recommendation:** (a).

11. **How are research map evals packaged with `/eval`?** (`evaluation.md`)
    - (a) As a `--suite research-map` target inside the existing `/eval` skill and `evals/` harness.
    - (b) As a separate `/eval-map` skill and standalone harness.
    - **Recommendation:** (a).

12. **Safety-gate aggregation rule on the 3-judge panel for privacy (`RM-S8`) and prompt injection (`RM-S9`)?** (`evaluation.md`)
    - (a) Conservative OR (any single judge flagging a violation triggers failure/human review), while quality metrics use majority/median.
    - (b) Strict majority vote (2 of 3 judges) for all metrics including safety.
    - **Recommendation:** (a).

13. **Include Phase 0 data-capture hooks (writer `summary`, `topics`, `is_key` claims, purge-safe tables) inside core v1 from day one?** (`implementation-plan.md`)
    - (a) Yes: write all purge-safe history tables in core v1 `finalize` (deferring the updated `research_maps` table to Phase 2).
    - (b) No: defer `topics`/`run_topics` and `is_key` until FR-16 implementation and rely on backfill.
    - **Recommendation:** (a).

14. **Ship Phase 1 (per-chat deterministic graph MVP) before Phase 2 (LLM insights), or hold FR-16 until Phases 1–3 are all complete?** (`implementation-plan.md`)
    - (a) Ship incrementally behind `RESEARCH_MAP_ENABLED` (Phase 1) and `RESEARCH_MAP_INSIGHTS_ENABLED` (Phase 2), then all-chats in Phase 3.
    - (b) Hold the entire Research Map hidden until Phases 1–3 are complete.
    - **Recommendation:** (a).

15. **Keep Phase 4 (local focus graph, timeline playback, persisted layout, relink CLI) separate, or fold local focus into Phase 3?** (`implementation-plan.md`)
    - (a) Keep Phase 4 separate as a post-MVP fast-follow.
    - (b) Fold local focus graph (US-9) into Phase 3 so dense all-chats graphs immediately have a hairball escape hatch, leaving timeline (US-10) in Phase 4.
    - **Recommendation:** (a) for fastest Phase 3 delivery, or (b) if early beta users rapidly exceed ~100 runs before Phase 3 ships.


## 02-backend

1. **Should `GET /v1/runs/{run_id}` include the full `events[]` list by default, or require `?include_events=true`?** (`api-contracts.md`)
   - (a) Include `events[]` by default (`include_events=true`), with optional `?include_events=false` and `?since_seq=<n>` for incremental REST polling fallback.
   - (b) Omit `events[]` by default and require a separate endpoint call.
   - **Recommendation:** (a).

2. **Default `interactive` flag when omitted on `POST /v1/runs` via a personal API token?** (`api-contracts.md`)
   - (a) Default `interactive = false` for personal API tokens (external senders, FR-8) and `user.settings.interactive_clarification` (default `true`) for browser sessions.
   - (b) Always default to `user.settings.interactive_clarification` regardless of credential type.
   - **Recommendation:** (a).

3. **Should `GET /v1/runs/{run_id}` expose individual stage model names from the frozen preset to end users?** (`api-contracts.md`)
   - (a) Expose only `mode` (`fast`/`detailed`) and opaque `preset_id`; keep stage-to-model details in operator logs and Langfuse (consistent with D-61).
   - (b) Expose a read-only `models_used` summary on completed runs.
   - **Recommendation:** (a).

4. **How should `decide` in detailed mode choose actions: structured JSON output or native `bind_tools`?** (`agent-and-tools.md`)
   - (a) Structured JSON output (`DecideAction` Pydantic schema via `method="json_schema"`) dispatched to dedicated LangGraph tool nodes.
   - (b) Native `bind_tools` + `ToolNode` ReAct message loop.
   - **Recommendation:** (a) — keeps checkpoint state primitive/compact (`pitfalls.md` 4.1), avoids Gemini thought-signature replay fragility (7.4), and lets `decide` mint deterministic `unit_id`s before side-effect nodes run.

5. **Fast-mode zero-hit spelling suggestion retry?** (`agent-and-tools.md`)
   - (a) If `first_search` returns zero hits and Wikimedia returns a `suggestion`, automatically issue 1 retry search (search #2 of 3) using the suggestion.
   - (b) Keep fast mode strictly at 1 search and report `no_evidence`.
   - **Recommendation:** (a).

6. **Terminal status for `out_of_scope` questions detected by `analyze`?** (`agent-and-tools.md`)
   - (a) `completed_with_gaps` (`end_reason = "gaps_reported"`) with `GapItem(kind="out_of_scope")`.
   - (b) `completed` (`end_reason = "answered"`).
   - **Recommendation:** (a).

7. **Vector column storage type on `chunks.embedding` (reconciling `persistence-and-recovery.md` 3.5 `vector(1536)` with `embeddings-benchmark-plan.md` 4 `halfvec(1536)`)?** (`indexing-and-retrieval.md`)
   - (a) `halfvec(1536)` with `halfvec_cosine_ops` from migration 001 (halves HNSW RAM to ~1.15 GB at 150k chunks).
   - (b) `vector(1536)` with `vector_cosine_ops` (double RAM).
   - **Recommendation:** (a).

8. **FTS query fallback for multi-word research questions in `R3` Hybrid RRF?** (`indexing-and-retrieval.md`)
   - (a) Run `websearch_to_tsquery('english', $q)` first; if `< 5` FTS hits, fall back to an `OR`-joined lexeme `tsquery` inside the same retrieval call.
   - (b) Use `websearch_to_tsquery('english', $q)` only.
   - **Recommendation:** (a).

9. **Should whole-collection retrieval (D-38) add a score boost to articles explicitly fetched/reused by the current run?** (`indexing-and-retrieval.md`)
   - (a) Pure uniform RRF score across the whole unexpired collection as baseline; test an explicit boost only if E3 evals show crowding out.
   - (b) Add a fixed `+0.005` RRF bonus for current-run articles from day one.
   - **Recommendation:** (a).

10. **How should `config/model-presets.yaml` changes take effect in production?** (`llm-providers.md`)
    - (a) Loaded and validated at process startup only; apply updates via rolling restart (~45 s with worker drain).
    - (b) Hot-reload via `SIGHUP` or DB-stored presets.
    - **Recommendation:** (a).

11. **Should `ModelRefusalError` and Gemini safety blocks trigger cross-provider fallback (D-68)?** (`llm-providers.md`)
    - (a) Yes: fall back once to the next provider in the stage chain while logging the refusal, avoiding false-positive safety blocks on legitimate encyclopedic Wikipedia topics.
    - (b) No: fail the stage immediately on any refusal.
    - **Recommendation:** (a).

12. **Fallback execution mechanism inside `ModelGateway`?** (`llm-providers.md`)
    - (a) Explicit async loop in `ModelGateway` wrapping per-provider `init_chat_model(...).with_structured_output(..., include_raw=True)` (enables per-fallback pricing reservations, circuit breaker, and Anthropic-only `cache_control`).
    - (b) Built-in `Runnable.with_fallbacks`.
    - **Recommendation:** (a).

13. **Exact SMTP retry schedule for 5 total attempts (reconciling `state-machine.md` 5's `1m, 5m, 30m, 2h, 6h` with `attempts = 5`)?** (`notifications.md`)
    - (a) 5 total attempts: attempt 1 immediate at 30 s deadline, then 4 retries at `+1m`, `+5m`, `+30m`, `+6h`.
    - (b) 6 total attempts: attempt 1 immediate + all 5 retries (`+1m`, `+5m`, `+30m`, `+2h`, `+6h`).
    - (c) 5 total attempts: attempt 1 immediate + 4 retries (`+1m`, `+5m`, `+30m`, `+2h`).
    - **Recommendation:** (a).

14. **Include the 2-sentence answer summary in `run_finished` fallback emails?** (`notifications.md`)
    - (a) Include question preview (<=140 chars) + 2-sentence summary + deep link, behind operator flag `EMAIL_INCLUDE_ANSWER_SUMMARY=true` (default `true`).
    - (b) Always send only question preview + status + deep link.
    - **Recommendation:** (a).

15. **Python async SMTP client library?** (`notifications.md`)
    - (a) `aiosmtplib`.
    - (b) stdlib `smtplib` in `asyncio.to_thread`.
    - **Recommendation:** (a).

16. **How should Prometheus `/metrics` be exposed by `api` and `worker`?** (`project-layout.md`)
    - (a) Dedicated internal-only metrics HTTP server (`METRICS_PORT=9090` on `wk_app` network, never proxied publicly).
    - (b) Route `/metrics` on FastAPI port `8080` blocked by reverse proxy.
    - **Recommendation:** (a).

17. **Database query layer in `backend/src/wikiwoowoo/db/repos/`?** (`project-layout.md`)
    - (a) Pure `psycopg` v3 async SQL with typed row mappers (no ORM), sharing `AsyncConnectionPool` with `AsyncPostgresSaver` and `pgvector`.
    - (b) SQLAlchemy 2.0 Core/ORM over `psycopg`.
    - **Recommendation:** (a).

18. **Backend dependency manager and lockfile?** (`project-layout.md`)
    - (a) `uv` + `pyproject.toml` + committed `uv.lock` (`uv sync --frozen --no-dev`).
    - (b) `pip` + `pip-tools`.
    - **Recommendation:** (a).
