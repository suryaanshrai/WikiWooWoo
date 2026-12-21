# Indexing and retrieval pipeline

Status: draft v0.1 (2026-12-21). Owner: backend (`docs/02-backend/`).

Requirements: FR-2, FR-3, FR-4, FR-12, FR-13, FR-20, NFR-2, NFR-3, NFR-4, REL-2, REL-3, SEC-3, MU-1. Decisions: D-04, D-09, D-13, D-26, D-28, D-32, D-33, D-34, D-38, D-43, D-50, D-51 (overrides D-23), D-52, D-62, D-70.

Inputs: `../01-architecture/persistence-and-recovery.md` 3.5, 3.6, 6.1 & 7, `concurrency-and-budgets.md` 4, `adr/ADR-010-ingestion-claim-lease.md`, `adr/ADR-011-index-ttl-and-snapshots.md`, `../09-sources/recommendation.md` 5–7, `../09-sources/extraction.md`, `../05-performance/embeddings-benchmark-plan.md` 1–4, `../07-deployment/database-ops.md` 3.3 & 4.2.

## 1. End-to-end ingestion pipeline (D-28)

Indexing is **identical for fast and detailed modes** (D-28): every fetched article is extracted, chunked, embedded with the single collection embedding model (D-62), and stored in the shared Postgres collection (D-13) with a 7-day TTL (`INDEX_TTL`, D-51).

```mermaid
flowchart LR
  IN["fetch_article(page_id, rev_id)"] --> REUSE{"articles.status = ready<br/>AND expires_at > now()?"}
  REUSE -->|"Yes (FR-12)"| LINK["Link run_articles(reused)<br/>0 fetch budget"]
  REUSE -->|"No"| CLAIM{"Claim row<br/>ON CONFLICT DO UPDATE<br/>(120 s lease, ADR-010)"}
  CLAIM -->|"Lost race"| WAIT["Wait on LISTEN wk_article<br/>+ 2 s poll (max 60 s)"]
  WAIT -->|"ready"| LINK
  CLAIM -->|"Won claim"| BUD["Reserve fetch unit<br/>in budget_ledger (NFR-3)"]
  BUD --> DL["GET /v1/revision/{rev_id}/html<br/>(TextExtracts fallback in same unit)"]
  DL --> EXT["selectolax parse in asyncio.to_thread<br/>sections + anchors + infobox + tables + math<br/>strip NUL bytes, cap 200k chars"]
  EXT --> CHK["Section-first chunker (D-32)<br/>300-450 tokens, max 512, 1-2 sent overlap<br/>cap 400 chunks"]
  CHK --> EMB["Embed batches <=100<br/>text-embedding-3-small (1536d, D-62)"]
  EMB --> TX["Single atomic Postgres tx:<br/>replace sections/chunks/article_sources,<br/>status=ready, expires_at=now()+7d,<br/>run_articles(added), pg_notify(wk_article)"]
```

## 2. Extraction and chunking specification (D-32, D-50, `09-sources/extraction.md`)

### 2.1 Parsoid extraction rules (CPU-bound -> `asyncio.to_thread`)

1. **Verify identity before storing:** Response header `content-revision-id == rev_id` and `<meta property="mw:pageId"> == page_id`. If `<meta property="mw:PageProp/disambiguation">` is found, abort without storing and settle fetch as `failed / disambiguation` (`extraction.md` 8).
2. **Sanitize:** Strip `\x00` (U+0000) everywhere before Postgres or LangGraph ever sees the text (`pitfalls.md` 3.8); normalize Unicode NFC.
3. **Keep vs drop (`extraction.md` 3, D-50):**
   - Keep: Lead (`path=[Title]`, `anchor=None`), body prose (`p`, `blockquote`, `dl`), lists (`ul`, `ol`), Infobox as its own pseudo-section (`path=[Title, "Infobox"]`, `Label: value` lines), `table.wikitable` linearised row-by-row (`Header1: v1; Header2: v2`, max 50 rows per table), math (`$TeX$` from `data-mw.body.extsrc`), `pre`/`code`.
   - Drop: footnote markers (`sup.reference`, `.mw-ref`), References/Notes/Sources/Bibliography/Further reading/External links/See also sections and subsections, navboxes, sidebars, banners, figures/captions, `.shortdescription`, `.geo`, `.gallery`.
   - Extract `.hatnote` into `articles.hatnotes` metadata and remove from body prose.
4. **Anchors:** Preserve exact Parsoid heading `id` (`anchor_verified = true`, deep link `canonical_url + "#" + quote(anchor)`). For TextExtracts fallback, derive approximate anchor and set `anchor_verified = false` (citations link to article top + section path text).
5. **Truncation:** Keep sections in document order up to `MAX_ARTICLE_TEXT_CHARS = 200_000`; set `articles.truncated = true` and emit `article.truncated`.
6. **Raw HTML archive (D-43, D-51):** Gzip raw Parsoid HTML (`gzip.compress(raw_bytes, compresslevel=6)`) into `article_sources` so extraction/chunking upgrades can re-index unexpired articles offline without re-fetching; deleted automatically on 7-day expiry.

### 2.2 Section-first token chunking (D-32)

Implemented in `wikiwoowoo/indexing/chunker.py` (run inside `asyncio.to_thread` alongside extraction), strictly preserving section boundaries so every chunk maps to a single verified section anchor (FR-4):

| Parameter | Value | Rule |
|---|---|---|
| Tokenizer | `tiktoken` (`cl100k_base`) | Matches OpenAI embedding tokenizer; close approximation for Gemini (`pitfalls.md` 9.6) |
| Target chunk size | **300–450 tokens** (`CHUNK_TARGET_MIN=300`, `CHUNK_TARGET_MAX=450`) | D-32 |
| Hard maximum | **512 tokens** (`CHUNK_HARD_MAX=512`), including `context_prefix` | D-32; never exceeded even for long unpunctuated lists/tables |
| Overlap | **1–2 trailing sentences** (clamped to **40–70 tokens**), strictly **within the same section** | Never crosses section boundaries (`pitfalls.md` 9.4) |
| Context prefix | `" > ".join(section.path)` (e.g. `"United States > History > Indigenous peoples"`) | Stored in `chunks.context_prefix`; prepended to embedding input (`f"{context_prefix}\n\n{text}"`) and included in generated `tsv` column, while `chunks.text` stays clean for citation snapshots |
| Tiny sections | Sections `< 40` tokens are kept as their own chunk (never merged across different anchors) unless empty (`text.strip() == ""`), which is skipped | Keeps citation anchors exact |
| Max chunks per article | **400** (`MAX_CHUNKS_PER_ARTICLE`) | Caps worst-case embedding cost (`extraction.md` 5, `cost-guardrails.md` 4.1); sets `truncated = true` if hit |

**Splitting algorithm per section:**
1. Split section `text` into paragraphs (`\n\n`).
2. Pack consecutive paragraphs into the current chunk while `tokens(prefix) + tokens(chunk) <= 450`.
3. If a single paragraph exceeds `450` tokens, split on sentence boundaries (regex/blingfire-free rule handling abbreviations like `U.S.`, `Dr.`, decimals, and newlines for list/table rows); if a single sentence/row still exceeds `512 - tokens(prefix)`, fall back to `RecursiveCharacterTextSplitter.from_tiktoken_encoder("cl100k_base", chunk_size=450 - prefix_tokens, chunk_overlap=50)`.
4. When starting the next chunk inside the same section, prepend the last 1–2 sentences (<= 70 tokens) of the previous chunk.
5. Assign sequential `ordinal = 0, 1, 2, ...` across the entire article (enabling fast neighbour expansion on `(page_id, rev_id, ordinal)`).

## 3. Embeddings and pgvector storage (D-62, `embeddings-benchmark-plan.md` 4)

### 3.1 Storage format: `halfvec(1536)`

Aligned with `../05-performance/embeddings-benchmark-plan.md` sections 1 & 4, we store embeddings as **`halfvec(1536)`** rather than `vector(1536)` (superseding the initial draft type in `persistence-and-recovery.md` 3.5):
- Halves vector column + HNSW index RAM (~1.15 GB vs ~2.3 GB at 150k chunks on a 16 GB VPS) with < 0.5 percentage point recall difference ([pgvector README](https://github.com/pgvector/pgvector)).
- Standardizes on **1,536 dimensions** so OpenAI `text-embedding-3-small` (launch default), OpenAI `text-embedding-3-large` (1536 MRL), and Google `gemini-embedding-001` (1536 MRL + client L2 re-normalization) all fit the exact same column and index without DDL changes.

### 3.2 DDL sketch for collection tables

```sql
-- Extension created in migration 001 (requires pgvector >= 0.8 / 1.0 for halfvec + iterative_scan)
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE chunks (
  id             bigserial PRIMARY KEY,
  page_id        bigint NOT NULL REFERENCES articles ON DELETE CASCADE,
  rev_id         bigint NOT NULL,
  section_id     bigint NOT NULL REFERENCES sections ON DELETE CASCADE,
  ordinal        int NOT NULL,
  context_prefix text NOT NULL,
  text           text NOT NULL,
  token_count    smallint NOT NULL CHECK (token_count BETWEEN 1 AND 512),
  embedding      halfvec(1536) NOT NULL,
  tsv            tsvector GENERATED ALWAYS AS (
                   setweight(to_tsvector('english', context_prefix), 'A') ||
                   setweight(to_tsvector('english', text), 'B')
                 ) STORED,
  expires_at     timestamptz NOT NULL,
  UNIQUE (page_id, rev_id, ordinal)
);

-- HNSW cosine index on halfvec(1536); tuned per embeddings-benchmark-plan.md 4 & database-ops.md 3.3
CREATE INDEX chunks_hnsw
  ON chunks USING hnsw (embedding halfvec_cosine_ops)
  WITH (m = 16, ef_construction = 64);

CREATE INDEX chunks_fts ON chunks USING gin (tsv);
CREATE INDEX chunks_exp ON chunks (expires_at);
CREATE INDEX chunks_page_ord ON chunks (page_id, rev_id, ordinal);
```

Weighting `context_prefix` as `'A'` and body `text` as `'B'` boosts matches on article title and section headings in `ts_rank_cd` at zero runtime cost.

## 4. Claim-row deduplication and waiting protocol (NFR-2, ADR-010)

When two runs concurrently need the same unindexed or expired `page_id`, ingestion runs **exactly once** without holding a Postgres transaction open during network I/O (`concurrency-and-budgets.md` 4.1):

1. **Fast reuse check:**
   ```sql
   SELECT status, rev_id, title, canonical_url, ingested_at, expires_at
   FROM articles
   WHERE page_id = $page_id
   FOR SHARE;  -- paired with run_articles insert inside one short tx so purge cannot race (4.4)
   ```
   If `status = 'ready' AND expires_at > now()`: insert `run_articles(relation='reused')`, commit, emit `article.reused` (0 fetch budget).
2. **Claim attempt (short tx, committed before HTTP):**
   ```sql
   INSERT INTO articles (page_id, title, canonical_url, status, ingest_owner_run, ingest_lease_expires_at)
   VALUES ($page_id, $title, $url, 'ingesting', $run_id, now() + interval '120 seconds')
   ON CONFLICT (page_id) DO UPDATE
     SET status = 'ingesting',
         ingest_owner_run = $run_id,
         ingest_lease_expires_at = now() + interval '120 seconds',
         last_error = NULL
     WHERE articles.status IN ('failed', 'purged')
        OR (articles.status = 'ready' AND articles.expires_at <= now())
        OR (articles.status = 'ingesting' AND articles.ingest_lease_expires_at < now())
   RETURNING page_id;
   ```
3. **If claim won:**
   - Start a background heartbeat task refreshing `ingest_lease_expires_at = now() + interval '120 seconds'` every 30 s while downloading/extracting/embedding.
   - Reserve the fetch unit in `budget_ledger`, download, extract, chunk, embed.
   - **Atomic publish tx (`statement_timeout = 30s`):**
     ```sql
     BEGIN;
     SELECT 1 FROM articles WHERE page_id = $p AND ingest_owner_run = $run_id FOR UPDATE;
     -- Abort if ownership lost (e.g. lease expired during GC pause)
     DELETE FROM chunks WHERE page_id = $p;
     DELETE FROM sections WHERE page_id = $p;
     INSERT INTO sections (...) VALUES (...);
     INSERT INTO chunks (...) VALUES (...);
     INSERT INTO article_sources (page_id, rev_id, raw_html_gz, raw_bytes, fetched_at)
       VALUES (...) ON CONFLICT (page_id) DO UPDATE SET ...;
     UPDATE articles
       SET status = 'ready', title = $title, canonical_url = $url, rev_id = $rev_id,
           rev_timestamp = $rev_ts, description = $desc, hatnotes = $hatnotes,
           extraction_source = $src, extractor_version = $ver, content_sha256 = $sha,
           truncated = $trunc, embedding_model = $emb_model, chunk_count = $cnt,
           ingest_owner_run = NULL, ingest_lease_expires_at = NULL,
           ingested_at = now(), expires_at = now() + $INDEX_TTL, purged_at = NULL
       WHERE page_id = $p;
     INSERT INTO run_articles (run_id, page_id, relation, title, url, rev_id)
       VALUES ($run_id, $p, 'added', $title, $url, $rev_id) ON CONFLICT DO NOTHING;
     SELECT pg_notify('wk_article', $p::text);
     COMMIT;
     ```
   - On failure: update `articles SET status='failed', ingest_owner_run=NULL, last_error=$reason` + `pg_notify('wk_article', $p::text)` so waiters unblock immediately.
4. **If claim lost (another run is ingesting):**
   - Do **not** spend a fetch unit. Emit `article.waiting`.
   - Wait on `LISTEN wk_article` (with 2 s poll fallback) up to **60 s**.
   - On `ready`: take `FOR SHARE` + insert `run_articles(relation='reused')`, emit `article.reused` (0 budget).
   - On `failed`: if `last_error` is definitive (`not_found`, `disambiguation`, `too_large`, D-34), report the same failure without spending budget; if transient (`timeout`, `upstream_error`), attempt step 2 with this run's own fetch budget.
   - On 60 s timeout: return `fetch.failed` (`reason='waiting_timeout'`, 0 fetch budget spent).

## 5. 7-day TTL, nightly purge, and reset (FR-13, FR-20, D-26, D-51, D-70)

- **Hard read filter (FR-20):** Every reuse check and every retrieval query includes `WHERE expires_at > now()`. Expired content is invisible the instant 7 days elapse, even hours before the purge job runs. Reuse does **not** extend `expires_at` (D-70).
- **Nightly + startup purge job (maintenance leader, 03:00 UTC + leader start):** Loops in batches of 100 (`statement_timeout = 30s`) until zero eligible rows remain (`persistence-and-recovery.md` 6.1):
  ```sql
  BEGIN;
  WITH victims AS (
    SELECT a.page_id
    FROM articles a
    WHERE a.status = 'ready'
      AND a.expires_at < now()
      AND NOT EXISTS (
        SELECT 1 FROM run_articles ra
        JOIN runs r ON r.id = ra.run_id
        WHERE ra.page_id = a.page_id
          AND r.status IN ('queued', 'running', 'awaiting_clarification')
      )
    ORDER BY a.expires_at
    LIMIT 100
    FOR UPDATE OF a SKIP LOCKED
  )
  -- Delete chunks, sections, article_sources for victims;
  -- UPDATE articles SET status='purged', purged_at=now(), chunk_count=0 WHERE page_id IN (SELECT page_id FROM victims);
  COMMIT;
  ```
- **Slim tombstone kept (D-51):** `articles` retains `page_id`, `title`, `canonical_url`, `rev_id`, `ingested_at`, `purged_at`, `status='purged'`. All user history (`run_articles`, `run_evidence`, `citations`, `answers`) has no FK to collection tables and survives purge and collection reset untouched (D-52).
- **Single-article purge CLI (D-70):** `wikiwoowoo article purge <page_id>` runs the same active-run-safe deletion for one row (remedy for vandalized articles, T8).
- **Full collection reset CLI (FR-13, D-26):** `wikiwoowoo collection reset [--wait N] [--force] [--yes]` pauses admission via `service_flags.admission_paused`, refuses if runs are `running` unless `--force`, runs `TRUNCATE chunks, sections, article_sources, articles`, and resumes admission.
- **HNSW maintenance (`database-ops.md` 3.3):** Autovacuum (with lowered `autovacuum_vacuum_scale_factor = 0.05` on `chunks`) cleans dead tuples after nightly purges; optional weekly `REINDEX INDEX CONCURRENTLY chunks_hnsw` runs via CLI/cron only if Recall@10 probe drifts.

## 6. Pluggable retrieval strategies (D-33, D-38, `embeddings-benchmark-plan.md` 3)

Retrieval runs behind a small `Retriever` protocol (`wikiwoowoo/retrieval/strategies.py`), selected independently per mode via `RETRIEVAL_STRATEGY_FAST` (default `R3`) and `RETRIEVAL_STRATEGY_DETAILED` (default `R3`; candidate `R4`/`R5` chosen by eval E3):

```python
class Retriever(Protocol):
    async def retrieve(
        self,
        conn: AsyncConnection,
        query: str,
        k: int,
        boost_page_ids: list[int] | None = None,
    ) -> list[RetrievedChunk]: ...
```

| ID | Strategy | Implementation | Default mode |
|---|---|---|---|
| `R1` | Vector only | HNSW cosine over `chunks WHERE expires_at > now()`, top `k` | Eval arm |
| `R2` | FTS only | GIN `tsv @@ websearch_to_tsquery('english', $q) AND expires_at > now()`, `ts_rank_cd`, top `k` | Eval arm |
| **`R3`** | **Hybrid RRF (baseline, D-33)** | Top-40 vector + top-40 FTS fused by `sum(1.0 / (60 + rank))` | **Fast & Detailed launch default** |
| `R4` | Hybrid RRF + neighbour expansion | `R3` top `k`, then fetch `ordinal - 1` / `ordinal + 1` in the same `section_id` for top-4 hits (up to prompt passage cap) | Detailed candidate |
| `R5` | Hybrid RRF + small-LLM rerank | `R3` top-25 candidates -> 1 small-LLM structured call (`stage='rerank'`) selecting top `k` (`12..20`) | Detailed candidate (eval-gated, D-33) |

### 6.1 Exact Hybrid RRF SQL (`R3`) with pgvector iterative scan

Every retrieval query runs inside a short read transaction that sets HNSW session parameters locally (`SET LOCAL` stays scoped to the transaction and never leaks across pooled connections):

```sql
BEGIN READ ONLY;
SET LOCAL hnsw.ef_search = 64;
SET LOCAL hnsw.iterative_scan = 'relaxed_order';  -- prevents under-filled LIMIT with expires_at filter

WITH vec AS (
  SELECT id, row_number() OVER (ORDER BY dist) AS r
  FROM (
    SELECT id, embedding <=> $qvec::halfvec(1536) AS dist
    FROM chunks
    WHERE expires_at > now()
    ORDER BY dist
    LIMIT 40
  ) v
),
fts AS (
  SELECT id, row_number() OVER (ORDER BY score DESC) AS r
  FROM (
    SELECT c.id, ts_rank_cd(c.tsv, q) AS score
    FROM chunks c, websearch_to_tsquery('english', $qtext) q
    WHERE c.tsv @@ q
      AND c.expires_at > now()
    ORDER BY score DESC
    LIMIT 40
  ) f
),
fused AS (
  SELECT id, sum(1.0 / (60.0 + r)) AS rrf_score
  FROM (
    SELECT id, r FROM vec
    UNION ALL
    SELECT id, r FROM fts
  ) u
  GROUP BY id
  ORDER BY rrf_score DESC
  LIMIT $k
)
SELECT c.id AS chunk_id, c.page_id, c.rev_id, c.section_id, c.ordinal,
       c.context_prefix, c.text, c.token_count,
       a.title, a.canonical_url, s.path AS section_path, s.anchor, s.anchor_verified,
       f.rrf_score
FROM fused f
JOIN chunks c   ON c.id = f.id
JOIN articles a ON a.page_id = c.page_id
JOIN sections s ON s.id = c.section_id
ORDER BY f.rrf_score DESC;
COMMIT;
```

**Whole-collection search (D-38):** Retrieval intentionally searches the **entire unexpired shared collection** without restricting `WHERE page_id = ANY(...)`, so relevant articles ingested by earlier runs are discovered automatically. Any returned article not already linked to the run as `added` or `reused` is linked as `retrieved` (and shown as "from the shared collection" / "reused" if cited, MU-1 safe).

### 6.2 Neighbour expansion SQL (`R4`)

```sql
SELECT c.id AS chunk_id, c.page_id, c.rev_id, c.section_id, c.ordinal,
       c.context_prefix, c.text, c.token_count,
       a.title, a.canonical_url, s.path AS section_path, s.anchor, s.anchor_verified
FROM chunks c
JOIN articles a ON a.page_id = c.page_id
JOIN sections s ON s.id = c.section_id
WHERE c.page_id = $page_id
  AND c.rev_id = $rev_id
  AND c.section_id = $section_id
  AND c.ordinal IN ($ord - 1, $ord + 1)
  AND c.expires_at > now();
```

## 7. `run_evidence` snapshots and purge safety (D-52, ADR-011)

Immediately after `retrieve()` returns chunks, `EvidenceSnapshotter` executes one short write transaction:
1. Lock the referenced `articles` rows with `SELECT page_id FROM articles WHERE page_id = ANY($pids) AND status = 'ready' FOR SHARE` (serializing against any concurrent purge batch, `concurrency-and-budgets.md` 4.4).
2. Insert `run_articles (run_id, page_id, relation='retrieved', title, url, rev_id) ON CONFLICT DO NOTHING`.
3. For each chunk not yet present in `run_evidence` for this `run_id`, allocate the next run-local label (`E1`, `E2`, ... capped at `E40`) and insert into `run_evidence`:
   - `url = canonical_url + "#" + quote(anchor)` when `anchor IS NOT NULL AND anchor_verified` else `canonical_url`.
   - `text = chunk.text` (clean passage text, without duplicating `context_prefix`, since `section_path` is stored separately).
4. In `collect_evidence` (before `write`), passages are loaded **exclusively from `run_evidence`** (never re-querying `chunks`), ordered by `(page_id, rev_id, chunk_ordinal)` and capped at **16 passages** (fast) or **20 passages** (detailed) by highest retrieval score so `write` stays inside its input token budget (`budgets-and-slos.md` 2).

---

## Open questions

1. Should `R3` / `R4` apply a small additive RRF boost (e.g. `+0.005`) to chunks belonging to articles explicitly fetched/reused by the current run (`boost_page_ids`), or rank the entire unexpired shared collection strictly uniformly (D-38)?
2. For `websearch_to_tsquery('english', $qtext)`, should we also fall back to `plainto_tsquery` or `OR`-joined terms when `websearch_to_tsquery` matches zero rows on multi-word natural-language questions (where Postgres `AND` semantics can be overly strict)?
3. Should `run_evidence.text` for **uncited** retrieved passages be pruned after 30 days (saving ~15–25 KB/run) while keeping `citations.passage_text` forever, or kept indefinitely so collapsible timeline details stay replayable forever? (`persistence-and-recovery.md` open question 2.)

## Decisions needed

1. **Vector column storage type on `chunks.embedding` (reconciling `persistence-and-recovery.md` 3.5 `vector(1536)` with `embeddings-benchmark-plan.md` 4 `halfvec(1536)`):**
   - (a) Use `halfvec(1536)` with `halfvec_cosine_ops` from migration 001 (halves HNSW RAM from ~2.3 GB to ~1.15 GB at 150k chunks; supports pgvector 0.8/1.0).
   - (b) Use `vector(1536)` with `vector_cosine_ops` (full 32-bit float; double RAM).
   - **Recommendation: (a).** Cuts VPS memory pressure in half at cap 50 with negligible recall impact (<0.5 pp), and is verified during the M1/M2 retrieval benchmark (`embeddings-benchmark-plan.md` 5.1).

2. **FTS query construction for multi-word research questions in `R3` Hybrid RRF:**
   - (a) Run `websearch_to_tsquery('english', $q)` first; if it returns `< 5` FTS hits, automatically fall back inside the same retrieval call to an `OR`-based `tsquery` built from extracted non-stopword lexemes (so long questions don't get zero FTS hits from strict `AND`).
   - (b) Use `websearch_to_tsquery('english', $q)` only.
   - **Recommendation: (a).** Natural-language sub-questions often contain 6–12 words that don't all appear in one 400-token chunk; falling back to `OR` lexemes on `< 5` hits preserves lexical precision on short entity queries while preventing silent FTS starvation on verbose questions.

3. **Boosting articles explicitly fetched/reused by the current run during whole-collection retrieval (D-38):**
   - (a) Search the whole unexpired collection uniformly (pure RRF score, no artificial boost), relying on `R3` relevance + `R5` rerank (if evals adopt it) to surface the best passages regardless of which run ingested them.
   - (b) Add a small score bonus (`+0.005` RRF) for articles explicitly fetched or reused by the current run.
   - **Recommendation: (a)** as the clean baseline; test (b) only if E3 retrieval evals show distractor articles from other runs crowding out an article the current run just fetched.
