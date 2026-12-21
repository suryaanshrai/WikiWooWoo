# Research map: implementation plan

Status: draft v0.1 (2026-12-21). Planned and documented now; implemented after core v1 launches (D-25).

Requirements: FR-16, FR-17, FR-11, FR-20, MU-1, MU-2, OBS-1, OBS-2, OBS-3, REL-3, SEC-1, SEC-3, EVAL-1, EVAL-2, EVAL-3. Decisions: D-15, D-16, D-24, D-25, D-29, D-40, D-45, D-51, D-52, D-55, D-57, D-58, D-61, D-63, D-67, D-68, D-70.

Related docs: `feature-spec.md`, `data-and-pipeline.md`, `visualization.md`, `evaluation.md`, `../01-architecture/persistence-and-recovery.md`, `../03-frontend/stack.md`, `../03-frontend/screens.md`, `../10-ui-design/components.md`, `../10-ui-design/motion.md`, `../10-ui-design/accessibility.md`.

## 1. Delivery strategy and phase overview

Per D-25, the Research Map is built after the core research assistant (runs, citations, streaming, notifications, auth) is live and verified. However, **data capture starts on day one of core v1 (Phase 0)** so user history accumulates in purge-safe tables from the very first answered question—meaning no empty maps or expensive backfills when FR-16 turns on.

After core v1 ships, FR-16 rolls out in **four incremental phases**, each behind feature flags and gated by automated tests and `evaluation.md` bars:

```mermaid
flowchart LR
  P0["Phase 0: Core v1 hooks<br/>(0.5-1 d, ships in v1)<br/>Purge-safe tables + writer fields"] --> P1["Phase 1: Per-chat graph MVP<br/>(5-7 d)<br/>Deterministic SQL + Sigma + List view"]
  P1 --> P2["Phase 2: Topics & summary<br/>(7-10 d)<br/>Backfill + Wiki link + Chat insights + Evals"]
  P2 --> P3["Phase 3: Cross-chat & clustering<br/>(5-7 d)<br/>All-chats + Louvain + 8-cluster UI + Rollup"]
  P3 --> P4["Phase 4: Exploration polish<br/>(3-5 d)<br/>Local focus graph + Timeline + Relink CLI"]
```

### User-story traceability (`feature-spec.md` 2)

| Phase | User stories delivered | LLM cost at map time | Gate before shipping |
|---|---|---|---|
| **0 (Core v1)** | Data foundation for US-1..US-11 | None (piggybacks on run writer) | Core v1 tests + purge-safety invariant |
| **1 (Per-chat MVP)** | US-1, US-2, US-3, US-4, US-11 | None | Unit/integration, MU-1 isolation, Playwright E10 + WCAG 2.2 AA, `< 150 ms` API |
| **2 (Topics + summary)** | US-7, US-8 (chat scope) + canonical topic/article merge | Small tier (~USD 0.0007/chat) + low-priority Wikimedia | `evaluation.md` calibration, `EM-1`, `EM-2`, all Phase 2 hard gates |
| **3 (Cross-chat clustering)** | US-5, US-6, US-7/US-8 (all-chats scope) | Small tier (~USD 0.003/150 runs) | `EM-3`, `EM-4`, 400-run perf benchmark (`< 150 ms` API, 60 FPS) |
| **4 (Polish)** | US-9 (local focus), US-10 (timeline) + ops CLI | None | Playwright focus/timeline + `prefers-reduced-motion` tests |

## 2. Phase 0: Core v1 data-capture prerequisites

**Timing:** Implemented during core v1 backend build (before FR-16 starts). **Effort:** 0.5–1 day (already part of core `finalize` and schema work).

| Task | Owner doc | Exact requirement |
|---|---|---|
| Purge-safe result tables | `01-architecture/persistence-and-recovery.md` 3.7 | Core migrations create `answers` (incl. `summary`), `answer_claims` (`is_key`, `support`, `citation_nos`), `citations` (full passage snapshots, `page_id`, `rev_id`, `permalink`, no FK to `chunks`), `sub_questions`, `topics` (`user_id`, `label`, `norm_label`), and `run_topics` (`run_id`, `topic_id`, `weight`) |
| Skip legacy `research_maps` DDL | `data-and-pipeline.md` 3 | Do **not** create the superseded `graph jsonb` `research_maps` table from `persistence-and-recovery.md` 3.7 during core v1; defer `research_maps` creation to Phase 2 using the insights-cache schema |
| Writer structured output fields | `data-and-pipeline.md` 2, `02-backend/` | Writer schema includes 2-sentence `summary`, `is_key` flag (max 5 claims), and 1–5 `topics` (Wikipedia-title-like noun phrases with weight `0.2..1.0`). If E1 evals later strip `topics` from fast mode (D-30, D-65), Phase 2 backfill covers them |
| Atomic `finalize` write | `01-architecture/overview.md` 7.1 | `finalize` inserts `answers`, `answer_claims`, `citations`, and `topics`/`run_topics` in the same transaction as terminal status |
| Retention & backup alignment | `07-deployment/database-ops.md` | Confirm D-51 nightly purge never touches the tables above and D-70 logical dumps include them |

**Exit criteria:** Core v1 integration test runs a question, runs the D-51 purge job to empty `chunks`/`sections`/`article_sources`, and asserts all map input rows (`answers.summary`, `answer_claims`, `citations`, `topics`, `run_topics`) remain intact.

## 3. Phase 1: Per-chat deterministic graph MVP

**Goal:** Deliver an interactive, fast, accessible single-chat research map (`/chats/:chatId/map`) with **zero LLM calls and zero Wikimedia calls at map time**, proving the graph data contract, Sigma.js WebGL renderer, and WCAG 2.2 AA List view.

**Effort:** 5–7 engineering days (Backend: 2–3 d; Frontend: 3–4 d).

### 3.1 Backend deliverables

1. **Repository & graph builder (single-chat scope):**
   - Five `user_id`-scoped indexed queries (MU-1; foreign `chat_id` returns `404`): runs + `answers.summary` + `sub_questions`; `citations` grouped by `(run_id, page_id)`; `answer_claims WHERE is_key`; `run_topics` joined to `topics` (grouped by `norm_label` only in Phase 1); chat metadata.
   - Deterministic nodes (`question`, `article`, `topic`, `claim` — `chat` node omitted in chat scope per `feature-spec.md` 5) and edges (`cites`, `about`, `asserts`, `supported_by`, plus case-insensitive word-boundary `mentions` over `citations.passage_text` per `data-and-pipeline.md` 4.4).
   - Failed/cancelled runs (including `inactivity_timeout`, D-53) included as dashed question nodes; active runs excluded with count returned in `stats.active_run_count` for the live banner (`feature-spec.md` 3).
   - `source_watermark` computation (`count || ':' || max(finished_at) || ':' || chats.updated_at`) for HTTP `ETag` + `If-None-Match` -> `304`.
2. **REST endpoints:**
   - `GET /v1/research-map/graph?scope=chat&chat_id=<uuid>&from=..&to=..` (gated by `RESEARCH_MAP_ENABLED` flag; archived chats supported with `chat_archived: true` for the UI banner).
   - `GET /v1/me/articles/{page_id}/citations` returning the caller's snapshotted passages for the article side panel (D-52).
   - Pydantic response schemas exported into OpenAPI so `openapi-typescript` generates frontend types (`03-frontend/skills-and-tooling.md`).

### 3.2 Frontend deliverables

1. **Lazy route & entry point (`03-frontend/stack.md`, `screens.md` 8):**
   - Lazy-loaded `/chats/:chatId/map` chunk (`sigma` v4 + `graphology` + `graphology-layout-forceatlas2` web worker), staying within the `<= 160 KB` gzipped chunk budget (`03-frontend/skills-and-tooling.md`).
   - "Map" button in chat header opening `/chats/:chatId/map`.
2. **Sigma.js canvas (`visualization.md` 1–3, `10-ui-design/components.md` 3.15):**
   - Thin React wrapper (`SigmaCanvas`) around `new Sigma(graph, container)` (or `@react-sigma/core` if Sigma v4 support is stable; re-check at implementation).
   - Deterministic seeded initial positions + ForceAtlas2 web worker settling within `2.5 s` (no perpetual drift).
   - Non-colour node encoding: circle (`topic`, `question`), dashed hollow circle (failed/cancelled `question`), square with `"W"` glyph (`article`), diamond (`claim` — using `--cite-highlight-strong` if `10-ui-design` Decision 10 is confirmed). Single theme-aware colour scheme in Phase 1 (multi-cluster palette arrives in Phase 3).
   - Sigma node/edge reducers for hover dimming (`15%`), click selection (`--accent` ring), type/date filter hiding, and search match highlighting (`25%` dim + Enter camera ease).
   - Light and dark theme sync (D-58); `prefers-reduced-motion` runs layout hidden in worker then fades in over `120 ms` with instant camera jumps (`10-ui-design/accessibility.md` 7).
3. **Accessible List view & controls (`visualization.md` 7, `10-ui-design/accessibility.md` 7):**
   - `Graph | List` toggle remembered per user; defaults to **List** below `768 px` viewport width.
   - List view groups items by topic -> questions & articles, plus flat sortable table mode (`Type`, `Label`, `Chat`, `First seen`, `Connections`), arrow-key navigation, `/` search shortcut, and shared selection state when switching to Graph view.
   - Canvas wrapped in `role="img"` summary with a visible "View as list" link immediately preceding it in tab order.
   - Top toolbar: node-type toggle chips (`Questions`, `Articles`, `Topics`, `Claims` — all on by default in chat scope), date filter (`7d`, `30d`, `All`, custom), type-ahead search.
4. **Right detail panel & edge states (`feature-spec.md` 6 & 9):**
   - Docked `360 px` desktop (`>=1280 px`), `340 px` (`1024–1279 px`), slide-over/bottom sheet `<1024 px`.
   - Detail views for `question` (answer summary, sub-questions with coverage, gaps, "Open question"), `article` (fetches `/v1/me/articles/{page_id}/citations`, "Open on Wikipedia" permalink), `topic`, and `claim` ("Open in answer").
   - Edge states: 0 runs empty card, only failed/cancelled runs note, active runs live note (refetches graph when `run.status_changed` arrives on `GET /v1/stream`), archived chat banner.

### 3.3 Dependencies and exit gate

- **Dependencies:** Core v1 auth/chats/runs/stream (`02-backend/`), Phase 0 data capture, `03-frontend/` shell + TanStack Query + `10-ui-design/` tokens.
- **Exit gate:**
  - Unit tests: graph builder, `mentions` matcher, ETag watermark, Sigma reducer logic.
  - Integration tests: `RM-09` (post-purge survival), `RM-12` (cross-user `404` isolation, MU-1), `304 Not Modified` caching.
  - Frontend tests: Vitest/MSW component tests for `MapListView` and filters, Playwright E2E `E10` (`03-frontend/testing.md`), `@axe-core/playwright` WCAG 2.2 AA zero violations, full keyboard-only traversal.
  - Perf & bundle: `/chats/:chatId/map` gzipped chunk `<= 160 KB`; graph API p95 `< 100 ms` on a 50-run chat.

## 4. Phase 2: Topic canonicalisation and per-chat insights summary

**Goal:** Eliminate duplicate/synonym topics via Wikipedia entity linking, merge topic+article nodes, and launch on-demand LLM insights summaries for single chats—fully guarded by quotas, spend caps, and `evaluation.md` gates.

**Effort:** 7–10 engineering days (Backend + worker + evals: 5–7 d; Frontend: 2–3 d).

### 4.1 Backend deliverables

1. **Schema migrations (expand-and-contract, `data-and-pipeline.md` 3):**
   - `ALTER TABLE topics`: add `wiki_page_id`, `wiki_title`, `aliases`, `resolution`, `resolved_at`, `merged_into`, plus partial unique index `topics_user_page (user_id, wiki_page_id) WHERE wiki_page_id IS NOT NULL AND merged_into IS NULL`.
   - `ALTER TABLE run_topics`: add `source` (`writer | backfill`).
   - `CREATE TABLE research_maps`: insights cache + async job state, `research_maps_one_active` unique index, queue and latest indexes.
   - `ALTER TABLE llm_usage`: add nullable `map_id REFERENCES research_maps`, drop `NOT NULL` on `run_id`, add `CHECK (num_nonnulls(run_id, map_id) = 1)`, surrogate PK + unique `(run_id, call_key)` and `(map_id, call_key)`. Keep compatible with the 5 token-bucket columns and `pricing_version` (`05-performance/cost-guardrails.md`).
2. **Worker map runner & scheduler isolation (`data-and-pipeline.md` 4.2):**
   - Worker claims oldest `queued` `research_maps` row via `FOR UPDATE SKIP LOCKED` with lease, **separate from NFR-1 run slots**: max 1 active job per user, `MAP_MAX_ACTIVE` (default 2) globally, 2-minute active timeout (`REL-5` analog).
   - Elected maintenance leader sweeps expired map leases (max 2 attempts before `failed`) and deletes `superseded` rows nightly (`01-architecture/ADR-009`).
   - Low-priority hook into the Postgres Wikipedia limiter (ADR-014): map jobs check for waiting research runs and yield; never call Tavily (D-63).
3. **Insights pipeline steps:**
   - `collecting`: load chat scope runs + summaries + gaps + sub-questions.
   - `backfilling`: one batched small-tier LLM call (`map_backfill`, up to 40 runs/call) for any run lacking `run_topics`, written with `source = 'backfill'`.
   - `linking`: 4-step canonicalisation (`data-and-pipeline.md` 4.3) — (1) cited-article title match, (2) batched Wikimedia `action=query&titles=..&redirects=1` up to 50/request, (3) capped strict `list=search` (`MAP_MAX_SEARCH_LOOKUPS=20`, threshold confirmed by `EM-1`, default `0.85`), (4) atomic merge transaction repointing `run_topics` (`ON CONFLICT` sums weights), setting `merged_into`, and appending `aliases`.
   - `writing`: single structured LLM call (`map_insights` stage in operator presets, small tier default D-61, cross-provider fallback chain D-68, flat all-required JSON schema D-45, SEC-3 untrusted-data framing, privacy non-inference instructions).
   - `validating`: code validator drops statements with unknown `refs` or `cluster_key`, drops suggested questions with Jaccard `>= 0.8` vs past questions, retries once if `< 1` theme survives.
4. **Graph builder upgrade:**
   - Resolve topics through `coalesce(merged_into, id)` and merge any topic whose `wiki_page_id` matches a user-cited article into one `topic` node with `read: true` and attached article attributes (`feature-spec.md` 4), suppressing redundant self `mentions` edges.
5. **Quotas, spend caps & observability:**
   - `POST /v1/research-map/insights` (`scope=chat`): returns `200` if watermark matches fresh `ready` row; enforces `MAP_DAILY_QUOTA=10` (`429` with `00:00 UTC` reset); checks global `spend_capped` flag (`503`, D-55, D-67); inserts `queued` row (deduped by unique active index) -> `202 {map_id, status}` + `pg_notify('wk_queue')`.
   - `GET /v1/research-map/insights` & `GET /v1/research-map/insights/{map_id}` returning status, step, progress, `insights`, `stale` boolean, `new_runs_since`.
   - Model wrapper enforces `$0.10` per-job cost cap and reserves against `daily_spend` (ADR-005).
   - User stream (`GET /v1/stream`) emits non-replayed `map.progress`, `map.ready`, `map.failed`; client re-reads REST on reconnect.
   - Langfuse trace per job tagged `user_id`, `map_id`, `scope` (OBS-3); Prometheus metrics (`OBS-2`); structured logs with `user_id` + `map_id`, never question text (`OBS-1`).

### 4.2 Frontend deliverables

1. **Insights Summary tab (default right panel when no node selected, `03-frontend/screens.md` 8):**
   - Empty state: "Generate summary" button ("Takes about 10 seconds"), disabled with hint when the chat has `< 2` finished runs.
   - Generating state: step checklist (`collecting`, `backfilling`, `linking`, `clustering`, `writing`, `validating`) + thin progress bar driven by `map.progress` (graph stays fully interactive).
   - Ready state: semantic HTML sections (**Overview**, **Themes**, **How your interests evolved**, **Open threads and gaps**, **Suggested next questions**), subtle `60 ms` stagger reveal (`10-ui-design/motion.md` 4.11) and single `600 ms` pulse on referenced nodes.
   - Stale banner: *"N new questions since this summary"* + **Refresh** button.
   - Error/limit states: failed with **Try again**, `429` daily quota notice, `503` global spend-cap notice (graph always remains usable).
2. **Graph-summary interactivity:**
   - Hovering any insight statement highlights its `refs` nodes via Sigma reducers.
   - Clicking a suggested next question navigates to the chat with the composer prefilled (never auto-submitted, MU-2, D-55).
   - Merged topic+article node renders thin `--accent` `"read"` ring (`10-ui-design/components.md` 3.15) and shows both topic relations and cited passages in the detail panel.

### 4.3 Eval & exit gate

- **Dependencies:** Phase 1 live, operator presets framework (`01-architecture/ADR-015`), Wikimedia limiter (`ADR-014`), `/eval` harness (`06-evals-tests/eval-skill-spec.md`).
- **Eval gate (`evaluation.md`):**
  1. Build map fixtures (`RM-01..RM-04`, `RM-06..RM-09`, `RM-11`) with verified Wikipedia `page_id`s and cassettes.
  2. Complete 10-history judge calibration (D-60; agreement `>= 85%`, kappa `>= 0.70`, safety `= 100%`).
  3. Run `EM-1` (similarity threshold) and `EM-2` (small vs mid tier) to lock `map_insights` config.
  4. All Phase 2 hard gates pass (`RM-C1 <= 1%`, `RM-C5 = 100%`, `RM-S1 = 100%`, `RM-S2 >= 0.92`, `RM-S8 = 100%`, `RM-S9 = 100%`).
- **Fault-injection tests:** worker crash mid-job + lease recovery, Wikimedia 429 priority yield to active runs, duplicate `POST /insights` race (`research_maps_one_active`), spend-cap 503, quota 429, cost-cap `$0.10` halt.

## 5. Phase 3: Cross-chat graph, clustering, and all-chats insights

**Goal:** Expand the map across all of a user's chats (`/map`) with deterministic server-side Louvain clustering, stable 8-colour theme encoding, level-of-detail performance caps, and cross-chat summaries.

**Effort:** 5–7 engineering days (Backend + evals: 3–4 d; Frontend: 2–3 d).

### 5.1 Backend deliverables

1. **All-chats scope (`scope=all`, `include_archived=false` default):**
   - `chat` nodes + `contains` edges (`chat -> question`) + `related` co-occurrence edges (`topic -> topic`, capped to top 5 per topic by shared-question count in all-chats scope).
   - `MAP_MAX_RUNS` (default 400 newest terminal runs) cap returning `truncated: true` and total run count in `stats`.
2. **Server-side clustering (`data-and-pipeline.md` 4.5):**
   - NetworkX `louvain_communities(G, weight='weight', resolution=1, seed=42)` on the topic graph (edge weight = co-occurring questions + `0.5` per article mentioning both).
   - Content-derived `cluster_key` (hash of sorted member topic ids) so keys survive NetworkX upgrades; questions and articles inherit the cluster of their heaviest topic; singleton topics get `cluster_id = null` (neutral grey).
   - Deterministic cluster names (label of highest-degree topic) overridden by fresh `research_maps.cluster_names` when `cluster_key` matches.
3. **All-chats insights rollup (`data-and-pipeline.md` 4.6):**
   - Individual run inputs capped at `MAP_INSIGHT_MAX_RUNS` (default 150 newest); older runs summarised deterministically per chat (`title`, date range, run count, top 8 topics) keeping total prompt `< 25k` tokens.
   - `writing` step also emits `cluster_names[{cluster_key, name}]` for clusters of size `>= 2`.

### 5.2 Frontend deliverables

1. **Navigation & scope controls (`03-frontend/screens.md` 8):**
   - `/map` route (same lazy chunk as `/chats/:chatId/map`) + sidebar **Research map** nav link + Command Palette jump (`10-ui-design/components.md` 3.14).
   - Scope toggle (`This chat | All chats`), multi-select **Chat** filter, and **Include archived** toggle.
   - `chat` node rendering (`14 px` rounded square / thick neutral ring + chat glyph, always-visible label) and Chat detail panel ("Open chat").
2. **8-cluster palette & legend (`visualization.md` 4, `10-ui-design/components.md` 3.15):**
   - Apply verified OKLCH `--cluster-1`..`--cluster-8` + `--cluster-other` palette in both themes (CVD-ordered: Cobalt -> Ochre -> Teal -> Ruby...).
   - Stable palette-slot persistence across refreshes (map each new `cluster_key` to the slot of the most-overlapping previous cluster).
   - Interactive cluster legend (shows LLM name or top-topic fallback; click to isolate cluster; Themes in Insights panel also trigger cluster filter).
   - List view updated to group by **Cluster -> Topic -> Questions & Articles**.
3. **Level-of-detail & large-graph performance (`visualization.md` 6):**
   - **Claims** chip off by default in All-chats scope (~1,600 visible nodes at the 400-run cap instead of ~3,200).
   - ForceAtlas2 `barnesHutOptimize: true` above 500 nodes; `linLogMode: true`; progressive text-fade threshold (~60 labels max at overview); optional edge-hide while panning if frame time `> 20 ms`.
   - Truncation notice: *"Showing the latest 400 questions — narrow the date filter to view older ones."*

### 5.3 Eval & performance exit gate

- **Eval gate (`evaluation.md`):** Run `RM-05`, `RM-10`, `RM-12`, plus experiments `EM-3` (Louvain vs Leiden disconnected-community check, `RM-C7 <= 5%`) and `EM-4` (150-run rollup). Confirm `RM-C6` ARI `>= 0.70`, `RM-C9` stability `>= 0.85`, and `RM-S7` cluster name score `>= 4.0`.
- **Performance gate (seeded 400-run / 40-chat / ~3,200-node fixture):**
  - `GET /v1/research-map/graph?scope=all` p95 `< 150 ms`, gzipped payload `<= 300 KB`.
  - Browser (mid-range laptop): first frame `< 500 ms`, layout settle `< 2.5 s`, hover `< 50 ms`, 60 FPS pan/zoom at ~1,600 visible nodes (claims off).

## 6. Phase 4: Exploration polish and operations

**Goal:** Add Obsidian's local-graph focus, historical growth timeline, spatial memory, and operator maintenance tooling once multi-week user histories exist.

**Effort:** 3–5 engineering days (Backend/CLI: 1 d; Frontend: 2–4 d).

| Deliverable | Spec reference | Details |
|---|---|---|
| Local focus graph (US-9) | `feature-spec.md` 6, `visualization.md` 5 | Alt-click or "Focus" button isolates node + BFS neighbours up to depth `1 | 2 | 3` (graphology client-side BFS); auto-shows claims for the focused subgraph; runs local ForceAtlas2 layout; "Exit focus" pill in toolbar |
| Timeline slider & Play (US-10) | `feature-spec.md` 6, `visualization.md` 5 & 8 | Bottom slider over `first_seen_at`; Play animates growth over ~6 s (`120 ms` fade + `0.8 -> 1.0` scale per node); Play disabled under `prefers-reduced-motion` while slider remains interactive |
| Spatial memory & drag polish | `visualization.md` 2 | Persist node positions per `(user, scope)` in `localStorage` so reopening keeps layout and new nodes settle around fixed old ones; pin dragged node with `0.5 s` local neighbour re-layout; double-click unpins; hidden "Re-layout" reset |
| View Transitions polish | `10-ui-design/motion.md` 5 | Progressive-enhancement `160 ms` cross-fade on `Graph | List` switch, feature-detected and disabled under `prefers-reduced-motion` |
| Operator relink CLI | `data-and-pipeline.md` Open Question 2 | `wikiwoowoo map relink --user <id> | --all` resets `topics.resolution` to `unresolved` (preserving aliases) so matcher upgrades can be re-applied cleanly without touching run history |

## 7. Effort summary, dependencies, and risks

### 7.1 Effort rollup

| Phase | Backend + Evals | Frontend | Total estimate | Shipped when |
|---|---|---|---|---|
| Phase 0: Core v1 hooks | 0.5–1 d | — | **0.5–1 d** | Inside core v1 |
| Phase 1: Per-chat graph MVP | 2–3 d | 3–4 d | **5–7 d** | Post-v1 sprint 1 |
| Phase 2: Topics + per-chat summary | 5–7 d | 2–3 d | **7–10 d** | Post-v1 sprint 2–3 |
| Phase 3: Cross-chat + clustering | 3–4 d | 2–3 d | **5–7 d** | Post-v1 sprint 4 |
| Phase 4: Polish + CLI | 1 d | 2–4 d | **3–5 d** | Post-v1 sprint 5 (optional fast-follow) |
| **Total (Phases 1–4)** | **11–15 d** | **9–14 d** | **20–29 d** | ~4–6 weeks (1 dev) / ~3–4 weeks (BE+FE parallel) |

### 7.2 Upstream dependencies

| Dependency | Needed by | Source doc |
|---|---|---|
| Core Postgres schema (`chats`, `runs`, `answers`, `answer_claims`, `citations`, `topics`, `run_topics`, `sub_questions`) | Phase 0 | `01-architecture/persistence-and-recovery.md` 3.7 |
| Bearer auth + `UserContext` repository isolation (404 on foreign id) | Phase 1 | `01-architecture/multi-user-and-security.md` 5 |
| User SSE stream (`GET /v1/stream`) for `run.status_changed` and `map.*` signals | Phase 1 / Phase 2 | `01-architecture/ADR-006`, `03-frontend/stack.md` |
| React + Vite shell, TanStack Query, Tailwind + `10-ui-design` tokens & cluster palette | Phase 1 / Phase 3 | `03-frontend/stack.md`, `10-ui-design/components.md` 3.15 |
| Worker `SKIP LOCKED` loop + leader lease sweeper | Phase 2 | `01-architecture/ADR-004`, `ADR-009` |
| Postgres Wikimedia limiter (adding low-priority yield for map jobs) | Phase 2 | `01-architecture/ADR-014` |
| Operator presets (`map_insights`, `map_backfill`), fallback chains, `llm_usage` & `daily_spend` | Phase 2 | `01-architecture/ADR-005`, `ADR-015`, `05-performance/cost-guardrails.md` |
| `/eval` harness + Claude Code judge panel | Phase 2 | `06-evals-tests/eval-skill-spec.md`, `evaluation.md` |

### 7.3 Key risks and mitigations

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| `@react-sigma/core` lags Sigma.js v4 or React 19 | Medium | Low | Spec already plans a ~50-line custom `useEffect` wrapper over `new Sigma(graph, container)` (`visualization.md` 1) |
| E1 evals drop writer `topics` from fast mode (D-30, D-65) | Medium | Low | Phase 1 still graphs questions/articles/claims for fast runs; Phase 2 batched `map_backfill` fills missing topics at ~USD 0.0008 per 40 runs |
| Wikimedia API pressure from map linking at peak traffic (D-40) | Low | Medium | Batched 50-title queries (`action=query`), capped 20 searches/job, once-per-topic caching, and strict priority yield behind research runs |
| Louvain produces disconnected clusters on sparse topic graphs | Medium | Low | Measured by `RM-C7` and `EM-3`; one-line upgrade path to NetworkX `leiden_communities` (`data-and-pipeline.md` 4.5) |
| Users open maps with too few runs to feel useful | High early on | Low | Phase 0 captures history from v1 launch; graceful empty/1-run states; Phase 1 ships once active users have multi-question chats |
| `llm_usage` schema change breaks core cost queries | Low | High | Expand-and-contract migration; add integration test asserting `daily_spend` sums both `run_id` and `map_id` rows accurately |

### 7.4 Feature flags and rollout

- `RESEARCH_MAP_ENABLED` (default `false` in core v1 -> `true` at Phase 1 launch): gates `/v1/research-map/graph`, `/v1/me/articles/{page_id}/citations`, and the frontend "Map" entry points.
- `RESEARCH_MAP_INSIGHTS_ENABLED` (default `false` -> `true` at Phase 2 launch after eval gate): gates `POST/GET /v1/research-map/insights` and the Summary tab.
- Rollout follows `07-deployment/rollout-checklist.md`: operator smoke on personal history -> enable for trusted beta users -> enable globally.

## Open questions

1. Should Phase 1 hide the Summary tab completely while `RESEARCH_MAP_INSIGHTS_ENABLED=false`, or show a subtle "Summary coming soon" note? (Prefer hiding completely so Phase 1 feels finished, not half-built.)
2. Should Phase 3 ship only after we observe at least N users with `>= 3` chats in production, or immediately after Phase 2?
3. Do we want an internal timing metric on Sigma layout settle time reported from the browser (anonymised) to verify the `< 2.5 s` budget on real user devices?

## Decisions needed

1. **Include Phase 0 data-capture hooks (writer `summary`, `topics`, `is_key` claims, purge-safe tables) inside core v1 from day one?**
   - (a) Yes: write all purge-safe history tables in core v1 `finalize` (skipping the unused `research_maps` table until Phase 2), so users have rich maps immediately when Phase 1 launches.
   - (b) No: defer `topics`/`run_topics` and `is_key` entirely until Phase 1/2, relying on backfill for earlier runs.
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Zero extra LLM cost; instant populated maps at Phase 1 launch; avoids a large backfill | Adds ~0.5–1 day and 3 writer JSON fields to core v1 |
   | (b) | Marginally smaller core v1 writer schema | Every pre-map run needs Phase 2 LLM backfill and lacks `is_key` claims |
   - **Recommendation: (a).** Consistent with D-24 and `01-architecture/persistence-and-recovery.md` 3.7; almost all of Phase 0 is already required for core history and citation snapshots.

2. **Ship Phase 1 (per-chat deterministic graph MVP) before Phase 2 (LLM insights), or hold FR-16 until Phases 1–3 are all complete?**
   - (a) Ship incrementally: Phase 1 behind `RESEARCH_MAP_ENABLED` first, then enable `RESEARCH_MAP_INSIGHTS_ENABLED` in Phase 2, then all-chats in Phase 3.
   - (b) Hold the entire Research Map feature hidden until Phases 1–3 (all-chats + clustering + summary) are complete.
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Validates Sigma.js performance, accessibility, and real topic distributions before spending LLM/eval effort; delivers value early | Early users see per-chat graphs without summaries for ~2 weeks |
   | (b) | Bigger initial "wow" moment with full Obsidian-style cross-chat clustering and summary | Longer feedback loop; bundles frontend WebGL risk with worker/LLM/eval risk |
   - **Recommendation: (a).** Keeps each release small, independently tested, and easy to roll back via feature flags.

3. **Keep Phase 4 (local focus graph, timeline playback, persisted layout, relink CLI) as a separate post-MVP phase, or fold local focus into Phase 3?**
   - (a) Keep Phase 4 separate; ship after Phase 3 once users have enough history for local focus and timelines to shine.
   - (b) Fold local focus graph (US-9) into Phase 3 so large all-chats graphs immediately have a hairball escape hatch, leaving timeline (US-10) in Phase 4.
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Cleanest scope boundary; cluster + chat + date filters already tame Phase 3 graphs | Heavy users wait 1–2 extra weeks for neighbourhood focus |
   | (b) | Best UX for dense all-chats graphs on day one of Phase 3 | Adds ~1.5–2 frontend days to Phase 3 |
   - **Recommendation: (a)** for fastest Phase 3 delivery, or **(b)** if early beta users rapidly exceed ~100 runs before Phase 3 ships.
