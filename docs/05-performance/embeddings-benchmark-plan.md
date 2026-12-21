# Embeddings and retrieval benchmark plan

Status: draft v0.1 (2026-12-21). Owner: 05-performance.

Requirements: FR-2, FR-3, FR-4, FR-12, FR-13, FR-20, NFR-2, MU-2, EVAL-1, EVAL-2. Decisions: D-04, D-09, D-28, D-32, D-33, D-38, D-51, D-62, D-70.

Inputs: `budgets-and-slos.md` (prices, capacity), `../01-architecture/persistence-and-recovery.md` section 3.5 (schema, hybrid RRF SQL), `../06-evals-tests/eval-design.md` section 5 (experiments E3 and E7), `../09-sources/extraction.md` (sections, context prefix, truncation).

D-09 and D-62 fix **one operator-chosen embedding model** (Gemini or OpenAI) for the whole shared collection, with no cross-provider fallback at query or ingest time (vectors from different models live in incompatible spaces). D-28 fixes indexing as identical for fast and detailed modes; only retrieval and answering vary. This doc recommends a launch default today, defines the retrieval benchmark that validates or upgrades it alongside E3 (D-33) and E7 (D-32), and specifies the pgvector storage and model-swap procedures.

## 1. Launch default recommendation (D-09, D-62)

**Recommendation: start with OpenAI `text-embedding-3-small` at 1,536 dimensions, stored as `halfvec(1536)` in pgvector, and run the section 5 benchmark before launch to decide whether to upgrade to `gemini-embedding-001` (1,536 dims) or `text-embedding-3-large` (1,536 dims).**

Why this default now (before local benchmark numbers exist):

1. **Cost is negligible for every candidate.** Embedding 3 new articles (~36k tokens) costs USD 0.0007 on `text-embedding-3-small`, USD 0.0047 on `text-embedding-3-large`, and USD 0.0054 on `gemini-embedding-001` — well under 1% of a USD 0.04–0.13 run (`budgets-and-slos.md` section 3). Price does not force a weaker model; operational simplicity and retrieval quality decide.
2. **pgvector 2,000-dimension index cap.** pgvector's standard `vector` HNSW index caps at **2,000 dimensions** ([pgvector README](https://github.com/pgvector/pgvector)); 3,072-dim models (`text-embedding-3-large`, `gemini-embedding-001`, `gemini-embedding-2`) cannot use `vector(3072)` HNSW without either Matryoshka (MRL) truncation to <= 1,536 or `halfvec(3072)` (which raises the HNSW ceiling to 4,000 dims and cuts vector + HNSW RAM in half). Standardizing the column at **1,536 dimensions** lets every candidate be benchmarked and swapped without a schema rewrite.
3. **Provider risk isolation.** `budgets-and-slos.md` section 5.2 flags Google Gemini Tier 1's USD 10 per 10-minute rolling spend-rate cap. Running embeddings on OpenAI keeps article ingestion decoupled from Gemini chat spend-rate limits if a Gemini preset is active.
4. **API ergonomics and normalization safety.** OpenAI's `dimensions` parameter returns L2-normalized vectors directly and accepts large batches (up to 2,048 inputs / 300k tokens per call; our indexer batches up to 100 chunks per call per `concurrency-and-budgets.md` section 8). Gemini's MRL truncation below 3,072 dims requires explicit client-side L2 re-normalization before cosine distance, and `batchEmbedContents` historically caps at 100 texts per call (`re-check at implementation`).
5. **Hybrid retrieval cushions dense-vector differences.** Because D-33 fuses dense vectors with Postgres English FTS (`tsvector` over `context_prefix || ' ' || text`), exact Wikipedia entity names, dates, and section titles are carried by FTS while dense embeddings cover paraphrases and conceptual bridges. `text-embedding-3-small` is a low-risk baseline until our Wikipedia benchmark proves whether `gemini-embedding-001`'s asymmetric `RETRIEVAL_DOCUMENT`/`RETRIEVAL_QUERY` task types or `text-embedding-3-large` deliver a statistically significant end-to-end gain.

## 2. Candidate embedding models

Prices read 2026-12-21 (`budgets-and-slos.md` section 1); **re-check at implementation**.

| Model | Provider | USD / 1M tokens | Cost / 3 new articles (36k tok) | Default / MRL dims | Max input tokens | Asymmetric task type | Normalization on truncation | Published English MTEB avg (reference only) | Notes / source |
|---|---|---|---|---|---|---|---|---|---|
| **`text-embedding-3-small`** (launch default) | OpenAI | 0.02 | 0.0007 | 1536 (512, 768, 1536) | 8,191 | No | Normalized by API | ~62.3% | [OpenAI model page](https://developers.openai.com/api/docs/models/text-embedding-3-small) |
| `text-embedding-3-large` | OpenAI | 0.13 | 0.0047 | 3072 (256, 1024, 1536, 3072) | 8,191 | No | Normalized by API | ~64.6% | Higher semantic recall; 1536 MRL fits same column (`re-check at implementation`) |
| `gemini-embedding-001` | Google | 0.15 | 0.0054 | 3072 (768, 1536, 3072) | 2,048 (`re-check at implementation`) | **Yes**: `RETRIEVAL_DOCUMENT` (+ `title`) / `RETRIEVAL_QUERY` | **Client must L2-renormalize** when `output_dimensionality < 3072` | High retrieval MTEB (`re-check at implementation`) | [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing); strong candidate for Wikipedia Q&A |
| `gemini-embedding-2` | Google | 0.20 | 0.0072 | 3072 (truncatable) | `re-check at implementation` | Yes (`re-check at implementation`) | Client L2-renormalize if truncated (`re-check at implementation`) | `re-check at implementation` | Listed in `budgets-and-slos.md` section 1 |

Notes on input limits: D-32 caps every chunk at **512 tokens** (300–450 target + `context_prefix`), so every candidate's max input token limit has >= 4x headroom.

## 3. Retrieval strategies under test (D-33)

Every strategy runs over the **same unexpired shared collection** (`WHERE expires_at > now()`, D-38, D-51, FR-20) and returns `k` chunks (default `k = 12..16` for fast mode, `12..20` for detailed mode, capped in code per `budgets-and-slos.md` section 2.3).

| Strategy ID | Method | SQL / pipeline | Extra latency (est.) | Extra cost / query | Notes |
|---|---|---|---|---|---|
| **R1: Vector only** | Cosine similarity on `chunks.embedding` | `ORDER BY embedding <=> $qvec LIMIT $k` (HNSW + iterative scan) | 5–20 ms DB + 40–150 ms embed | USD 0.000001 | Weak on rare exact strings (codes, years, chemical/taxonomic names) |
| **R2: FTS only** | Postgres English `tsvector` + `websearch_to_tsquery` + `ts_rank_cd` | `WHERE tsv @@ q AND expires_at > now() ORDER BY ts_rank_cd(tsv, q) DESC LIMIT $k` (GIN index) | 5–25 ms DB, 0 ms embed | USD 0 | Zero semantic recall for paraphrases ("founder" vs "started the company") |
| **R3: Hybrid RRF (baseline, D-33)** | Top-40 vector + top-40 FTS fused by Reciprocal Rank Fusion `1/(60 + rank)` | Exact CTE in `persistence-and-recovery.md` section 3.5 | 15–40 ms DB + 40–150 ms embed | USD 0.000001 | Scale-free fusion (no brittle score normalization); captures both lexical and semantic hits |
| **R4: Hybrid RRF + neighbour expansion** | R3 top-`k` plus adjacent chunk (`ordinal - 1` or `ordinal + 1` in same `section_id`) when budget allows | One indexed lookup on `(page_id, rev_id, ordinal)` | +5 ms DB | USD 0 (slightly more writer input tokens) | Reduces split-fact misses at chunk boundaries without re-indexing |
| **R5: Hybrid RRF + LLM rerank (detailed candidate, D-33)** | R3 fetches top-25 candidates; small-tier model (e.g. Haiku 5.5 / `gpt-6-luna` / 3.1 Flash-Lite) scores or selects top-12..16 as structured JSON | 1 small-LLM call (~9k–11k in, ~250 out) per sub-question (batched or parallel) | +0.8–2.5 s | USD 0.001–0.003 per query (~USD 0.003–0.009 per 3-sub-question detailed run) | Candidate for **detailed mode only**; must pass E3 quality vs latency/cost bar |

```mermaid
flowchart LR
  Q["Query / sub-question"] --> EQ["Embed query<br/>(single collection model, D-62)"]
  Q --> FTS["Postgres FTS<br/>GIN on tsv, top 40<br/>(expires_at > now())"]
  EQ --> VEC["pgvector HNSW<br/>iterative_scan=relaxed_order<br/>top 40 (expires_at > now())"]
  VEC --> RRF["RRF fusion (k=60)<br/>top 25 candidates"]
  FTS --> RRF
  RRF -->|"fast mode / R3"| OUT["Top 12-16 passages<br/>snapshot -> run_evidence"]
  RRF -->|"detailed candidate / R5"| RR["Small-LLM reranker<br/>top 25 -> top 12-20"]
  RR --> OUT
```

## 4. Storage, dimensions, and pgvector HNSW sizing

`persistence-and-recovery.md` section 3.5 drafts `embedding vector(1536)` (~6.2 KB per chunk + ~6.2 KB in HNSW). Switching the column and HNSW index to **`halfvec(1536)`** (16-bit float, available since pgvector 0.7; pgvector 1.0 is our target per `07-deployment/topology.md`) halves memory footprint with typically < 0.5 percentage point recall impact ([pgvector README](https://github.com/pgvector/pgvector)).

| Storage type | Raw vector / chunk | Approx. HNSW index (`m=16`) / 150k chunks (cap 50, 7d TTL) | Approx. total vector + HNSW RAM (150k chunks) | Approx. at 400k chunks | Notes |
|---|---|---|---|---|---|
| `vector(1536)` | 6,152 B | ~1.4 GB | ~2.3 GB | ~6.1 GB | Baseline in `persistence-and-recovery.md` 3.5 |
| **`halfvec(1536)` (recommended)** | **3,080 B** | **~0.7 GB** | **~1.15 GB** | **~3.1 GB** | **Halves RAM cliff on 16 GB VPS**; benchmarked vs `vector(1536)` in section 5 |
| `halfvec(768)` (MRL) | 1,544 B | ~0.35 GB | ~0.58 GB | ~1.5 GB | Only if recall@10 drop vs 1536 is within CI |
| `halfvec(3072)` (full large/Gemini) | 6,152 B | ~1.4 GB | ~2.3 GB | ~6.1 GB | Same RAM as `vector(1536)`; only if 3072 beats 1536 significantly |

### HNSW and filtered-scan settings

| Parameter | Baseline | Candidate sweep | Why |
|---|---|---|---|
| `m` | 16 | 16, 24 | Default 16 fits 45k–150k chunks well; higher `m` increases RAM ~1.5x |
| `ef_construction` | 64 | 64, 128 | Build-time recall quality; articles insert in small batches (~30 chunks/article) |
| `hnsw.ef_search` (query time, `SET LOCAL`) | 64 | 40, 64, 100 | Default 40 can under-return with `LIMIT 40` + `expires_at > now()`; 64–100 improves Recall@40 at < 5 ms extra DB time |
| `hnsw.iterative_scan` | `relaxed_order` | `relaxed_order`, `strict_order` | Prevents under-filled results when expired chunks exist before nightly purge (D-51); on by default in pgvector 1.0 (`persistence-and-recovery.md` 3.5), set explicitly in code so pgvector 0.8 behaves identically |
| `maintenance_work_mem` | `512MB` (cap 10) / `1GB` (cap 50) | | Keeps HNSW graph build and optional weekly `REINDEX CONCURRENTLY` in memory |

## 5. Benchmark protocol (aligned with E3 & E7 in `eval-design.md`)

Run once after the first vertical slice (between M1 and M2 in `budgets-and-slos.md` section 6), and re-run whenever a new embedding model or chunker change is proposed.

### 5.1 Benchmark corpus and relevance judgements

1. **Corpus:** Take **30 answerable questions** from `docs/06-evals-tests/cases.draft.yaml` spanning single-fact, infobox, numeric/date precision, comparison, multi-hop, long-article, and recency tags. Seed a local Docker Postgres (`pgvector/pgvector`, D-05) with the **~90–120 English Wikipedia articles** those questions require plus **~50 distractor articles** (homonyms like Apple fruit/company, Mercury element/planet/car, and related sub-topics) so retrieval faces realistic noise (~4,000–6,000 chunks total). Freeze the Parsoid HTML revisions as cassettes (D-59) so every arm indexes the exact same text.
2. **Graded relevance labels (`qrels`):** Reuse the E3/E7 labelling workflow from `eval-design.md` section 5:
   - For each question (and each sub-question of composite questions, ~50–60 queries total), generate a pooled candidate set (union of top-20 from R1 across every embedding model + top-20 from R2 FTS).
   - Claude Code subagents draft graded relevance per `(query, chunk_id)`: `2` = directly states a required `key_fact`, `1` = useful supporting context, `0` = irrelevant or wrong entity.
   - The user spot-checks at least 5–10 queries (same calibration discipline as D-60) to verify no systematic bias toward lexical or dense matches.
   - Store frozen qrels in `evals/retrieval/qrels.v1.yaml` pinned to chunk `content_sha256` (or section + char span when comparing chunk sizes in E7).
3. **Scale latency probe:** Separately populate a synthetic **150,000-chunk** table (cap-50 7-day collection size) with 15% expired rows (`expires_at <= now()`) to measure HNSW query p50/p95, `REINDEX CONCURRENTLY` duration, and RSS/shared-buffer memory for `vector(1536)` vs `halfvec(1536)`.

### 5.2 Experimental matrix

Run in two stages to keep API spend under **USD 10 total**:

- **Stage A — Embedding model & precision sweep (offline retrieval, fixed R3 hybrid + R1 vector-only):**
  1. `text-embedding-3-small` (`vector(1536)` vs `halfvec(1536)`)
  2. `text-embedding-3-large` (`halfvec(1536)` vs `halfvec(3072)`)
  3. `gemini-embedding-001` (`halfvec(1536)` and `halfvec(768)`, with `RETRIEVAL_DOCUMENT` + `title` / `RETRIEVAL_QUERY` and L2 re-norm)
  4. `gemini-embedding-2` (`halfvec(1536)`, if GA and within rate limits at implementation time)
  - Also run chunk-size sweep (**E7**, D-32): target 300 / 400 / 450 tokens (max 512) with 1–2 sentence (~64 token) overlap on the winning model.
- **Stage B — Retrieval strategy sweep (E3, D-33) on the Stage A winner:**
  - Compare **R1** (vector), **R2** (FTS), **R3** (hybrid RRF), **R4** (hybrid + neighbour expansion), **R5** (hybrid + small-LLM rerank) on both offline retrieval metrics AND end-to-end `/eval` quality score `Q` (`eval-design.md` section 2, `--repeat 3`).

### 5.3 Metrics and exact formulas

All retrieval metrics are computed deterministically per query `q`, averaged across queries, with **paired bootstrap 95% CIs (10,000 resamples)** against the baseline (`text-embedding-3-small` + R3 Hybrid RRF):

| Metric | Formula / definition | Why it matters |
|---|---|---|
| **Recall@k** (`k = 5, 8, 12, 20`) | `|relevant(rel >= 1) in top-k| / |all relevant(rel >= 1) for q|`; also report **Strict Recall@k** (`rel == 2`, required `key_facts`) | Missing a `rel == 2` chunk makes it impossible for the writer to cite the answer (caps M5 correctness) |
| **MRR@10** | Mean of `1 / rank_first_rel2` (0 if none in top 10) | Measures how quickly the primary answer chunk surfaces (critical for fast mode's smaller passage cap) |
| **nDCG@10** | `DCG@10 / IDCG@10` where `DCG@10 = sum_{i=1..10} (2^{rel_i} - 1) / log2(i + 1)` | Rewards ranking `rel == 2` chunks above `rel == 1` and `0` (reduces "lost in the middle", `expected-performance.md` 6) |
| **Precision@12** | `|rel >= 1 in top-12| / 12` | High precision shrinks noise passages passed to the writer, lowering cost and hallucination risk |
| **Halfvec recall retention** | `Recall@12(halfvec) / Recall@12(vector)` | Verifies 16-bit quantization does not silently degrade retrieval |
| **Query latency (p50 / p95)** | End-to-end retrieval ms: query embedding API + Postgres SQL (+ reranker for R5) | Must stay within stage budget (`budgets-and-slos.md`: 5 s fast, 10 s detailed; target < 0.4 s without rerank) |
| **Ingest embed latency & cost** | Time and USD to embed one 30-chunk article (single batch) and one 200-chunk long article | Must stay within 30 s embed timeout (`concurrency-and-budgets.md` 10) |
| **End-to-end Q, M2, M5** | From `eval-design.md` section 2 on Stage B arms | Retrieval gains that do not move end-to-end groundedness/correctness are not worth added latency/cost |

### 5.4 Decision rules

1. **Embedding model selection (Stage A):**
   - Keep `text-embedding-3-small` (1,536) unless a contender beats it on **Strict Recall@12** or **nDCG@10** by **>= 3 percentage points** with a paired-bootstrap 95% CI excluding 0, AND passes ingest batch latency p95 < 3 s per 30-chunk article, AND the operator's account tier supports cap-50 ingest TPM (`~48k tokens x 33 runs/min ≈ 1.6M embedding TPM` worst case).
   - Keep `halfvec(1536)` over `vector(1536)` if `halfvec` retains **>= 99%** of `vector` Recall@12 and nDCG@10.
2. **Retrieval strategy selection (Stage B, matching E3 in `eval-design.md`):**
   - Fast mode: pick the cheapest/fastest of R1–R4 whose end-to-end `Q` is within CI of the best non-rerank arm (expected winner: **R3 Hybrid RRF**).
   - Detailed mode: enable **R5 (Hybrid RRF + LLM rerank)** only if end-to-end `Q` improves beyond the paired-bootstrap 95% CI vs R3, cost delta is **< 20%**, and p50 active latency increase is **<= 3 s** (`eval-design.md` E3). If R5 only helps multi-hop or flat-margin queries, consider conditional reranking (`optimizations.md` item 7).

## 6. Switching the embedding model later (D-51, D-62)

Because vectors from two embedding models cannot be mixed in one HNSW index (`ADR-015`), changing `EMBEDDING_MODEL` uses one of two operator procedures:

| Option | When to use | Downtime / impact |
|---|---|---|
| **(a) Collection reset (`wikiwoowoo collection reset`, FR-13, D-26) + env flip + restart** (recommended for v1) | Pre-launch or low-traffic maintenance window | Brief admission pause (~30 s); collection empties cleanly; history, citations and research maps are untouched (D-52); collection refills organically over the next days |
| **(b) Expand-and-contract dual column (`embedding_v2`) + 7-day TTL rollover** | Zero-downtime switch at high traffic | Double vector RAM during the 7-day overlap; requires dual-write code |

Recommendation: **(a)** for v1 — the shared collection is a 7-day cache (D-51), never the source of truth for past answers.

## Open questions

1. Does `gemini-embedding-2` expose `task_type` and MRL `output_dimensionality` on the stable Gemini API at implementation time, and what are its Tier 1/2 RPM/TPM limits (`re-check at implementation`)?
2. Should `context_prefix` (`Title > Section > Subsection`) be passed in Gemini's dedicated `title` field (when `task_type = RETRIEVAL_DOCUMENT`) instead of prepended to chunk text, or both? Benchmark both if Gemini wins Stage A.
3. Should RRF weights stay equal (`1/(60+r_vec) + 1/(60+r_fts)`) or favour dense retrieval slightly (e.g. `0.6 / 0.4`) on paraphrase-heavy questions? Check during Stage B without overfitting to 30 queries.

## Decisions needed

1. **Initial default embedding model before the benchmark runs (D-09, D-62)?**
   - (a) OpenAI `text-embedding-3-small` (1,536 dims), upgraded only if the section 5 benchmark shows a >= 3 pp statistically significant Strict Recall@12 or nDCG@10 gain from `gemini-embedding-001` (1,536) or `text-embedding-3-large` (1,536).
   - (b) Google `gemini-embedding-001` (1,536 dims, `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY`) from day one.
   - (c) OpenAI `text-embedding-3-large` (1,536 dims MRL) from day one.
   - **Recommendation: (a).** Lowest risk at launch, matches existing schema/cost estimates, isolates ingestion from Gemini Tier 1 spend-rate limits, and takes one `collection reset` to upgrade after Stage A runs.

2. **pgvector column type for `chunks.embedding`?**
   - (a) `halfvec(1536)` with `halfvec_cosine_ops` HNSW (verified for >= 99% recall retention in Stage A, fallback to `vector(1536)` if below).
   - (b) `vector(1536)` with `vector_cosine_ops` HNSW (as drafted in `persistence-and-recovery.md` 3.5).
   - **Recommendation: (a).** Halves vector + HNSW RAM (~1.15 GB vs ~2.3 GB at 150k chunks), directly protecting the 16 GB VPS memory budget (`07-deployment/topology.md` 7.2).

3. **Benchmark corpus & labelling scope before launch?**
   - (a) 30 answerable seed questions + ~50 distractor articles (~4k–6k chunks), Claude-drafted graded qrels with user spot-checking 5–10 queries, plus a 150k-chunk synthetic HNSW latency probe.
   - (b) Skip offline retrieval qrels and rely solely on end-to-end `/eval` `Q` across models.
   - **Recommendation: (a).** End-to-end `Q` confounds retrieval misses with LLM writer errors; offline qrels pinpoint whether misses come from embedding, chunking, or fusion for under USD 10.
