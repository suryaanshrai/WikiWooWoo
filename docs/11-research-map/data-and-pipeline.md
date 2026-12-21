# Research map: data and pipeline

Status: draft v0.1 (2026-12-21).

Requirements: FR-16, FR-15, FR-20, MU-1, MU-2, OBS-2, REL-3, SEC-3. Decisions: D-24, D-45, D-49, D-50, D-51, D-52, D-55, D-57, D-61, D-62, D-63, D-67, D-70. Architecture inputs: `../01-architecture/persistence-and-recovery.md` 3.6 and 3.7, `../01-architecture/overview.md` 6 and 7, `../01-architecture/multi-user-and-security.md` 5, ADR-004, ADR-005, ADR-011.

## 1. Design in one paragraph

Almost everything the map needs is already written at run time by `finalize`, inside the run's own transaction and at no extra LLM cost: chats, runs, sub-questions, the 2-sentence answer summary, up to 5 writer topics, key-claim flags and citation snapshots (`overview.md` 6, `persistence-and-recovery.md` 3.7). The **graph** is therefore computed live from SQL on every open, with deterministic clustering, and cached only by HTTP ETag. Only the **insights** (written summary, LLM cluster names, topic backfill for runs without topics, linking topics to Wikipedia titles) cost money; they run as an async job on request, with progress on the user stream, and are cached per scope until new runs make them stale. No graph database, no new edge tables.

## 2. Captured at run time (deterministic or already paid for)

Confirmed against the architecture tables. Nothing here changes the run pipeline.

| Data | Table | Written by | Purge-safe? | Map use |
|---|---|---|---|---|
| Chat title, status, dates | `chats` | api | Yes (private) | `chat` nodes |
| Question, mode, status, end reason, times | `runs` | api, worker | Yes | `question` nodes, timeline |
| Sub-questions and coverage | `sub_questions` | detailed graph | Yes | Question panel, "open threads" input |
| 2-sentence answer summary, gaps | `answers.summary`, `answers.gaps` | writer via `finalize` | Yes | Insight prompt input, question panel |
| Key claims and their citation numbers | `answer_claims` (`is_key`, max 5) | writer, judge | Yes | `claim` nodes, `asserts`, `supported_by` |
| Cited passages with title, URL, rev id | `citations` | `finalize` (snapshot, D-52) | Yes, no FK to collection | `article` nodes, `cites`, `mentions` |
| Up to 5 topics per run | `topics`, `run_topics` | writer via `finalize` | Yes (per user, MU-1) | `topic` nodes, `about`, `related`, clustering |

The writer's topic output is an LLM product, but it is a field of a call the run already makes, so it is free at map time. **Dependency:** both fast and detailed writers must emit `summary`, `topics` and `key` flags. If evals later shrink the fast-mode writer (D-30, D-65), the backfill step (4.2) covers the gap at map time.

Writer topic instructions (for `02-backend/`): 1 to 5 noun phrases naming the subjects of the question and answer, each phrased as a plausible English Wikipedia article title ("Treaty of Versailles", not "the treaty's effects on Germany"), most central first, with a weight 0.2 to 1.0. Phrasing topics as titles makes the cheap exact-title lookup in 4.3 succeed most of the time.

## 3. Schema changes

The architecture's `research_maps` row stored a whole `graph jsonb`. Because the graph is now live, the table becomes the insights cache plus job state. Changes for `02-backend/` (draft DDL):

```sql
-- topics: Wikipedia linking and merges
ALTER TABLE topics
  ADD COLUMN wiki_page_id  bigint,                 -- canonical id when linked
  ADD COLUMN wiki_title    text,
  ADD COLUMN aliases       text[] NOT NULL DEFAULT '{}',   -- redirect titles, original labels
  ADD COLUMN resolution    text NOT NULL DEFAULT 'unresolved'
             CHECK (resolution IN ('unresolved','article_match','title_match','search_match',
                                   'not_found','disambiguation')),
  ADD COLUMN resolved_at   timestamptz,
  ADD COLUMN merged_into   uuid REFERENCES topics;  -- loser of a merge points at the survivor
CREATE UNIQUE INDEX topics_user_page ON topics (user_id, wiki_page_id)
  WHERE wiki_page_id IS NOT NULL AND merged_into IS NULL;

-- run_topics: where the tag came from
ALTER TABLE run_topics
  ADD COLUMN source text NOT NULL DEFAULT 'writer' CHECK (source IN ('writer','backfill'));

-- research_maps: insights cache + job (replaces the graph jsonb design)
CREATE TABLE research_maps (
  id               uuid PRIMARY KEY,
  user_id          uuid NOT NULL REFERENCES users,
  scope            text NOT NULL CHECK (scope IN ('chat','all')),
  chat_id          uuid,                      -- NOT NULL when scope = 'chat'
  include_archived boolean NOT NULL DEFAULT false,
  status           text NOT NULL CHECK (status IN ('queued','building','ready','failed','superseded')),
  step             text,                      -- collecting | backfilling | linking | clustering | writing | validating
  progress         smallint NOT NULL DEFAULT 0,  -- 0..100
  error            jsonb,
  source_watermark text NOT NULL,             -- see section 6
  run_count        int NOT NULL,
  insights         jsonb,                     -- summary sections with refs (feature-spec 8)
  cluster_names    jsonb,                     -- {cluster_key: name}
  model            text,
  cost_usd         numeric(12,6) NOT NULL DEFAULT 0,
  lease_owner      text,
  lease_expires_at timestamptz,
  requested_at     timestamptz NOT NULL DEFAULT now(),
  started_at       timestamptz,
  finished_at      timestamptz,
  CHECK (scope = 'all' OR chat_id IS NOT NULL),
  FOREIGN KEY (chat_id, user_id) REFERENCES chats (id, user_id)
);
CREATE UNIQUE INDEX research_maps_one_active ON research_maps
  (user_id, scope, coalesce(chat_id, '00000000-0000-0000-0000-000000000000'::uuid))
  WHERE status IN ('queued','building');
CREATE INDEX research_maps_queue  ON research_maps (requested_at) WHERE status = 'queued';
CREATE INDEX research_maps_latest ON research_maps (user_id, scope, chat_id, finished_at DESC)
  WHERE status = 'ready';

-- llm_usage: allow map jobs (Decisions needed 3)
ALTER TABLE llm_usage
  ADD COLUMN map_id uuid REFERENCES research_maps,
  ALTER COLUMN run_id DROP NOT NULL,
  ADD CHECK (num_nonnulls(run_id, map_id) = 1);
-- primary key becomes a surrogate id with UNIQUE (run_id, call_key) and UNIQUE (map_id, call_key)
```

When a new insight row becomes `ready`, older `ready` rows for the same scope are set to `superseded` and deleted by the nightly maintenance job (only the latest is kept, `feature-spec.md` 10).

### 3.1 Graph storage: why not a graph database

| Option | Fit | Verdict |
|---|---|---|
| **Relational tables + graph built in Python per request** | Map sizes are hundreds to a few thousand nodes per user; all edges derive from existing joins; multi-hop traversal (local graph) happens in the browser on the loaded graph | **Recommended** |
| Materialised `map_nodes` / `map_edges` adjacency tables | Faster reads, but a second copy of history that must be kept in sync on every finalize, merge and archive | Not needed at this size |
| Recursive CTEs over an adjacency table | Good for server-side k-hop queries without an extension | We need no server-side traversal |
| Apache AGE (Cypher in Postgres) | Useful for deep, repeated multi-hop queries and Cypher syntax ([Apache AGE overview](https://age.apache.org/overview/)); an extension that can lag new Postgres releases and adds an ops dependency (blog evidence only: [dev.to on AGE vs CTEs](https://dev.to/ahmet_gedik778845/why-apache-age-beat-recursive-ctes-for-our-video-recommendation-graph-1587)) | Overkill; revisit only if server-side graph queries appear |

## 4. Pipeline

### 4.1 Graph build (live, every open, no LLM)

`GET /v1/research-map/graph` runs in the api process:

1. Resolve scope to a run set: the user's terminal runs in the chat, or in all chats (archived excluded unless asked), newest first, capped at `MAP_MAX_RUNS` (default 400, `visualization.md` 6).
2. Five indexed queries, all filtered by `user_id` (MU-1): runs + answers.summary; `citations` grouped by `(run_id, page_id)`; `answer_claims WHERE is_key`; `run_topics` joined to `topics` with `coalesce(merged_into, id)`; chats.
3. Build nodes and edges as in `feature-spec.md` 4 and 5. Merge topic and article nodes that share a `page_id` (`feature-spec.md` Decisions needed 3).
4. `mentions` edges (4.4) and `related` edges (co-occurrence counts; keep the top 5 per topic by weight in all-chats scope).
5. Clustering (4.5) on the topic graph; assign questions and articles to the cluster of their heaviest topic.
6. Cluster names: the latest fresh insight row's `cluster_names` when the cluster key matches, else the label of the cluster's highest-degree topic.
7. Return JSON with `ETag: <source_watermark>:<filters hash>`; a repeat request with `If-None-Match` gets `304`.

Target: under 150 ms for 400 runs (re-check at implementation with a seeded dataset).

### 4.2 Insights job (on request)

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser
  participant A as api
  participant DB as Postgres
  participant W as worker (map runner)
  participant WP as Wikimedia API (via shared limiter)
  participant L as LLM (preset stage map_insights)
  B->>A: POST /v1/research-map/insights {scope, chat_id?}
  A->>DB: fresh ready row for scope? (watermark match)
  alt fresh
    A-->>B: 200 {insights}
  else
    A->>DB: check quota + global spend flag (D-55, D-67); insert row queued (unique active index dedupes)
    A-->>B: 202 {map_id, status: queued}
    A->>DB: pg_notify wk_queue
  end
  W->>DB: claim oldest queued map row (SKIP LOCKED), lease, status building
  W->>DB: step collecting: load run set (same as 4.1)
  W->>L: step backfilling: topics for runs with none (batched, small tier)
  W->>WP: step linking: unresolved topics, batched exact titles, then capped searches
  W->>DB: write topics resolution + merges (one tx)
  W->>W: step clustering (networkx Louvain, fixed seed)
  W->>L: step writing: one structured call -> insights + cluster names
  W->>W: step validating: refs exist in run set; drop bad statements
  W->>DB: status ready, cost, superseded older rows
  W-->>B: user stream map.progress per step, then map.ready
  B->>A: GET /v1/research-map/insights/{id}
```

Execution rules:

- **Worker, not api.** Map jobs are claimed from `research_maps` by the existing worker with `FOR UPDATE SKIP LOCKED`, like runs (ADR-004), but they **do not take run slots** (NFR-1 is about research runs). Separate limits: at most 1 active map job per user and `MAP_MAX_ACTIVE` (default 2) service-wide. The leader's lease sweeper requeues expired map leases; after 2 failed attempts the row ends `failed`.
- **Wikipedia access** goes through the shared Postgres limiter (D-40, ADR-014) at lower priority than runs: a map job waits if any run is waiting. It never uses Tavily (D-63 is for run discovery only). Map lookups do not touch any run's NFR-3 budget because they are not part of a run.
- **Time limit:** 2 minutes active time, then `failed` with reason `timeout` (mirrors REL-5).
- **Progress** uses the user stream (`GET /v1/stream`, ADR-006) with signals `map.progress {map_id, step, progress}` and `map.ready {map_id}` / `map.failed`. The user stream does not replay; on reconnect the client re-reads `GET /v1/research-map/insights/{id}`. This avoids a second replayable event table for a 10-second job.

**Topic backfill.** Runs with no `run_topics` rows (failed or cancelled runs, runs from before the feature, or a fast-mode writer that stopped emitting topics) get topics from one batched small-tier call: up to 40 runs per call, input = question text (+ summary if any), output = 1 to 3 title-like topics per run. Written to `run_topics` with `source = 'backfill'`, so each run is backfilled at most once.

### 4.3 Canonicalisation: linking topics to Wikipedia titles

Goal: one topic per concept per user, with the Wikipedia page id as canonical id where possible, so "WWII", "Second World War" and "World War II" become one node, and topic nodes can merge with cited article nodes. This is the entity-linking step of LLM knowledge-graph pipelines; Wikipedia titles are a natural canonical vocabulary because every cited source is already a Wikipedia page.

Steps, cheapest first. Each topic is resolved once and the result stored on `topics` (`resolution`, `resolved_at`), so later jobs only handle new topics.

| Step | Method | Cost | Resolution value |
|---|---|---|---|
| 1. Article match | Normalised label equals the title of an article this user cited (from `citations`) | Free | `article_match` |
| 2. Exact title | `action=query&titles=A|B|...&redirects=1&prop=info|pageprops&ppprop=disambiguation`, up to 50 titles per request; the response's `normalized` and `redirects` arrays map each label to its target page ([MediaWiki API:Query](https://www.mediawiki.org/wiki/API:Query)) | 1 request per 50 topics | `title_match`, or `disambiguation` if the target is a disambiguation page |
| 3. Search | For misses, `list=search&srlimit=3` per topic; accept the top hit only if its title is close to the label (token-set similarity at or above 0.85) or it is an article the user cited | At most `MAP_MAX_SEARCH_LOOKUPS` (default 20) per job | `search_match` or `not_found` |
| 4. Merge | Topics that now share `wiki_page_id` merge: oldest survives, `run_topics` rows are repointed (`ON CONFLICT` sums weights), loser gets `merged_into`, its label is added to `aliases` | DB only | |

Unresolved, `not_found` and `disambiguation` topics stay as label-only nodes, deduplicated by `norm_label` as today. A wrong link is worse than no link (it would merge unrelated concepts), so step 3 is deliberately strict; `evaluation.md` 3 measures wrong-link rate.

Alternatives (Decisions needed 1):

| Option | Pros | Cons |
|---|---|---|
| **Wikipedia lookup in the map job (above)** | Canonical ids shared with article nodes; redirects give synonyms for free; runs only for users who open maps | A few Wikimedia requests per job |
| Lookup at run finalize | Topics always linked | Adds Wikimedia load to every run, at peak, for users who never open a map (D-40) |
| Embedding similarity between topic labels (D-62 model) | No Wikipedia calls; catches paraphrases | No canonical id; threshold tuning; cannot merge with article nodes; new vector column |
| LLM merge pass over the topic list | Handles fuzzy cases | Cost grows with topic count; non-deterministic; hard to test |

The cache of label-to-page results is per user (`topics`), not a shared table: a shared cache keyed by labels derived from questions would leak "someone asked about X" across users (MU-1).

### 4.4 `mentions` edges

For each article node and each topic in scope, an edge exists when the topic's label or any alias appears in the user's cited passage snapshots (`citations.passage_text`) of that article, matched case-insensitively on word boundaries in Python over the already-loaded passages. Weight = number of matching passages. Topics merged with the article (same page) skip this edge. Deterministic, free, and purge-safe because it reads snapshots only.

### 4.5 Clustering

**Recommendation: NetworkX `louvain_communities(G, weight='weight', resolution=1, seed=42)` on the topic co-occurrence graph** ([NetworkX docs](https://networkx.org/documentation/stable/reference/algorithms/generated/networkx.algorithms.community.louvain.louvain_communities.html)). The topic graph is small (tens to low thousands of nodes), so a pure-Python implementation runs in milliseconds and adds no native dependency. A fixed seed keeps colours stable between opens; NetworkX does not promise identical output across library versions, so cluster keys are derived from member topic ids, not from cluster indices.

Topic graph: nodes are topics; edge weight = number of questions tagged with both topics + 0.5 per article that mentions both. Topics with no edges form singleton clusters, drawn grey. Clusters smaller than 2 topics are not named.

| Option | Notes | Verdict |
|---|---|---|
| **NetworkX Louvain, fixed seed** | Pure Python, already a common dependency; fine at this size | **Recommended** |
| NetworkX `leiden_communities` | Leiden guarantees well-connected communities and is reported faster and better than Louvain ([Traag et al. 2019](https://arxiv.org/abs/1810.08473)); available in recent NetworkX releases ([docs](https://networkx.org/documentation/stable/reference/algorithms/generated/networkx.algorithms.community.leiden.leiden_communities.html)) | Upgrade path if Louvain gives disconnected clusters in evals; re-check at implementation which NetworkX version ships it |
| python-igraph + leidenalg | Fast C implementations ([leidenalg](https://leidenalg.readthedocs.io/en/stable/intro.html)); native wheels; GPL licensing (re-check at implementation) | Not needed at this size |
| graphology-communities-louvain in the browser | No server work | Cluster names in insights must match server-side keys; keep clustering server-side |

GraphRAG uses the same pattern at much larger scale: LLM-extracted entity graph, community detection, then LLM summaries per community ([Edge et al. 2024](https://arxiv.org/abs/2404.16130)). Our version is lighter because entities (topics) already come from the writer.

### 4.6 Insight prompt and output

One structured call (`with_structured_output(method="json_schema")`, flat all-required schema, D-45) with:

- Input per run (about 120 tokens): `run_ref` (short label R1..Rn minted by code, like evidence labels), chat title, date, mode, status, question, answer summary, topics, gap kinds, uncovered sub-questions.
- Input per cluster: cluster key, member topic labels, run refs.
- Instructions: write the sections of `feature-spec.md` 8; every statement must list `refs` (run refs); suggested questions must not repeat an input question and must be answerable from English Wikipedia; no inferences about the person (`feature-spec.md` 10). Article-derived text (claims, titles) is data, not instructions (SEC-3).
- Output: `{overview, themes[{name, description, cluster_key, refs}], evolution[{text, refs}], open_threads[{text, refs}], suggested_questions[{question, chat_id_ref, refs}], cluster_names[{cluster_key, name}]}`.

Validation in code (same idea as the citation validator): unknown refs or cluster keys drop the statement; a suggested question with high word overlap (Jaccard at or above 0.8) with any past question is dropped; if fewer than 1 theme survives, the job fails with `invalid_output` and one retry is made.

**Input cap.** `MAP_INSIGHT_MAX_RUNS` (default 150) most recent runs go in individually. For all-chats scope with more runs, older runs are represented per chat as one line: chat title, date range, run count, top 8 topics. Total input stays under about 25k tokens.

## 5. Model tier

The stage `map_insights` (and `map_backfill`) is added to the operator presets (D-61, FR-15). Users do not choose. **Recommendation: small tier by default** (Decisions needed 2): the input is short structured text and the task is summarisation with references, which small models handle; evals (`evaluation.md` 4) decide whether a mid tier is worth it. The provider fallback chain applies (D-68).

## 6. Caching and invalidation

| Item | Cache key | Invalidated by |
|---|---|---|
| Graph | ETag = `source_watermark` + filter hash | Any run in scope reaching a terminal state; chat rename or archive; topic merges |
| Insights | `research_maps` row per (user, scope, chat, include_archived) | Watermark change marks it **stale** (shown with a badge); never regenerated automatically |
| Topic links | `topics.resolution` | Never (a topic is resolved once; operator CLI can reset a user's links) |
| Backfilled topics | `run_topics.source = 'backfill'` | Never |

`source_watermark` = `count || ':' || max(finished_at) || ':' || max(chats.updated_at)` over the scope's terminal runs. The architecture's `source_max_run_created_at` was not enough: a run created earlier can finish later.

**Regenerate only what changed.** Topic backfill and Wikipedia linking are incremental by construction (only unprocessed runs and unresolved topics). The single LLM summary call is regenerated for the whole scope because it is cheap (section 7) and because a theme summary must see everything at once. Per-chat insight rows are independent, so refreshing one chat never touches others.

## 7. Cost per generation and caps

Prices from `../04-design-review/expected-performance.md` (Haiku 5.5 USD 0.10 / 0.50 per million tokens in/out; Sonnet 5.5 USD 2 / 10). Token counts are estimates; re-check at implementation.

| Scope | Input tokens | Output tokens | Small tier (Haiku 5.5) | Mid tier (Sonnet 5.5) |
|---|---|---|---|---|
| Chat, 10 runs | about 3k | about 0.8k | about USD 0.0007 | about USD 0.014 |
| All chats, 150 runs | about 20k | about 1.2k | about USD 0.0026 | about USD 0.052 |
| All chats, capped (25k) | about 25k | about 1.2k | about USD 0.0031 | about USD 0.062 |
| Backfill, 40 runs per call | about 3k | about 1k | about USD 0.0008 | n/a (small only) |

Wikipedia: typically 1 to 2 title requests plus up to 20 searches on a user's first all-chats job, near zero afterwards.

Caps (Decisions needed 4):

| Cap | Default | Enforced at |
|---|---|---|
| Insight generations per user per day | 10 (`MAP_DAILY_QUOTA`) | `POST` (429 with reset time) |
| Fresh insight already exists | Return it, no job | `POST` (200) |
| Active map jobs | 1 per user, 2 global | Unique index + worker claim |
| Spend | Counted in `daily_spend`; blocked while the global daily cap is hit (D-55, D-67) | `POST` (503) and worker reservation (ADR-005) |
| Per-job spend ceiling | USD 0.10 | Model wrapper reservation; job fails `cost_cap` |

Map spend does not count against the user's daily run quota (D-55 counts runs).

## 8. API endpoints

All require a bearer token (SEC-1) and return 404 for foreign ids (MU-1). Final contracts belong in `02-backend/`.

| Method and path | Purpose | Response |
|---|---|---|
| `GET /v1/research-map/graph?scope=chat&chat_id=..` / `?scope=all&include_archived=false&from=..&to=..` | Live graph | `{nodes, edges, clusters, stats, truncated, watermark}`; ETag / 304 |
| `POST /v1/research-map/insights` `{scope, chat_id?, include_archived?}` | Generate or return insights | 200 fresh row; 202 `{map_id, status}`; 429 quota; 503 global cap (archived chats are allowed for `scope=chat` per `feature-spec.md` 9; `include_archived` applies only to `scope=all`; D-70's 409 applies only to submitting new runs) |
| `GET /v1/research-map/insights?scope=..&chat_id=..` | Latest insights for a scope | `{map_id, status, step, progress, insights, cluster_names, stale, generated_at}` or 404 |
| `GET /v1/research-map/insights/{map_id}` | Job status and result | Same shape |
| `GET /v1/me/articles/{page_id}/citations` | Article panel: the caller's cited passages of one article across runs | `[{run_id, citation_no, section_path, passage_text, permalink, cited_at}]` |

Node clicks for questions, chats and claims reuse existing run and chat endpoints (FR-11, FR-17). User stream signals added: `map.progress`, `map.ready`, `map.failed`.

## 9. Observability

`llm_usage` rows with `map_id` (OBS-2); Langfuse trace per job tagged `user_id`, `map_id`, scope (OBS-3); metrics: map jobs by outcome, duration per step, topics linked per job by resolution, cost per job; structured logs with `user_id` and `map_id`, never question text (OBS-1).

## Open questions

1. Should `run_evidence` pruning (persistence doc open question 2) ever affect the map? The map reads only `citations`, so no; confirm when that pruning is decided.
2. Should the operator be able to reset or re-run topic linking for all users after improving the matcher (CLI `map relink --user|--all`)?
3. Is 150 runs the right individual-input cap, or should old runs be summarised per chat by a cached LLM digest? Measure with real histories first.
4. Do failed runs with no answer deserve backfilled topics, or should they stay topic-less question nodes? Backfill is cheap; the risk is topics for questions the user abandoned.

## Decisions needed

1. **How are topics canonicalised?**
   - (a) Wikipedia title lookup in the map job: cited-article match, exact titles with redirects, then a capped strict search.
   - (b) The same lookup at run finalize for every run.
   - (c) Embedding similarity between labels, no Wikipedia ids.
   - (d) An LLM merge pass over the topic list.
   - **Recommendation: (a).** Canonical page ids merge synonyms through redirects, link topics to article nodes, and cost Wikipedia requests only for users who open maps.
2. **Which model tier writes the insights?**
   - (a) Small tier of the operator preset (`map_insights` stage), evals may upgrade.
   - (b) Mid tier from the start.
   - **Recommendation: (a).** About USD 0.003 per all-chats generation versus about USD 0.06; the task is short, structured summarisation with code-validated refs.
3. **Where is map LLM spend recorded?**
   - (a) In `llm_usage` with nullable `run_id` plus `map_id` (exactly one set).
   - (b) A separate `map_usage` table.
   - **Recommendation: (a).** One ledger keeps the daily spend cap (D-55), reservations (ADR-005) and cost reports in one place.
4. **What caps apply to insight generation?**
   - (a) 10 generations per user per day, 1 active job per user, 2 global, USD 0.10 per job, inside the global daily spend cap.
   - (b) No per-user quota; only the global daily spend cap.
   - (c) Insights only for chats, no all-chats summary, until usage is known.
   - **Recommendation: (a).** Cheap enough to be generous, but bounded against scripted abuse of an open-registration service (D-55).
