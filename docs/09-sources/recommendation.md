# Search and source providers: recommendation

Status: draft v0.1 (2026-12-21). Evidence and alternatives: `comparison.md`. Text extraction: `extraction.md`.

Requirements served: FR-2, FR-3, FR-4, FR-5, FR-7, FR-8, FR-12, NFR-2, NFR-3, NFR-4, REL-3, SEC-3, SEC-4, OBS-1, OBS-2.

## 1. Decision

**Use Wikimedia's own APIs directly over `httpx`, with no third-party search engine, MCP server or wrapper library.**

| Job | Primary | Fallback (automatic) |
|---|---|---|
| Search (discovery + overviews) | MediaWiki Action API, `action=query&generator=search` with `prop=extracts|pageprops|info|description` (one call) | MediaWiki REST `GET /w/rest.php/v1/search/page` + one Action API lookup for metadata |
| Fetch (article content) | MediaWiki REST Parsoid HTML pinned to a revision: `GET /w/rest.php/v1/revision/{rev_id}/html` | Action API TextExtracts plaintext with section markers (same fetch unit) |
| Metadata lookup (known titles) | Action API `action=query&titles=...&redirects=1&prop=info|pageprops|description` | none (lookup failure is reported, candidate dropped) |

Why, in short (evidence in `comparison.md`):

- One search call returns up to 20 candidates with lead text, short description, disambiguation flag, latest revision id, size and canonical URL. The overview filter in the user's design runs on this data and spends **no fetch budget** (NFR-3, `../00-frd/proposed-design.md`).
- Parsoid HTML carries `<section>` wrappers and heading ids, so chunks keep a section path and a deep link `URL#Anchor` (FR-4).
- Free, licensed CC BY-SA 4.0, stable core APIs. RESTBase and the api.wikimedia.org gateway are being retired ([RESTBase/deprecation](https://www.mediawiki.org/wiki/RESTBase/deprecation), [Phabricator T413438](https://phabricator.wikimedia.org/T413438)).
- Every logical operation is one HTTP call we control, so budget counting, retries and visible events (NFR-3, NFR-4, FR-5) are exact.

### Alternatives considered

| Alternative | Why not (now) |
|---|---|
| Tavily / Exa with domain filter | Costs money, sends user queries to a third party, still needs a Wikimedia call for page id, revision id and disambiguation. Keep as an optional, flag-gated discovery fallback (Decision 6). |
| Brave, SerpAPI, Perplexity | Same drawbacks; SerpAPI throughput is 50 to 200 searches/hour on low plans; Perplexity Sonar returns LLM answers, the wrong layer ([SerpAPI pricing](https://serpapi.com/pricing), [Perplexity pricing](https://docs.perplexity.ai/getting-started/pricing)). |
| Bing Web Search API | Retired 2025-08-11 ([Microsoft](https://learn.microsoft.com/en-us/lifecycle/announcements/bing-search-api-retirement)). |
| Jina Reader / Firecrawl for extraction | Markdown loses heading anchors and revision ids; Parsoid HTML is richer and free ([Jina Reader](https://jina.ai/reader/), [Firecrawl pricing](https://www.firecrawl.dev/pricing)). |
| `wikipedia-mcp` via `langchain-mcp-adapters` | Extra process and hop; tool granularity does not match budget units; we must wrap it for NFR-3/NFR-4 anyway ([PyPI](https://pypi.org/project/wikipedia-mcp/)). |
| LangChain `WikipediaRetriever` / `wikipedia` package | Depends on a 2014 package; one call spends 1 search + up to 3 fetches silently, truncates to 4000 chars ([source](https://github.com/langchain-ai/langchain-community/blob/main/libs/community/langchain_community/utilities/wikipedia.py)). |
| RESTBase `rest_v1/page/summary` for overviews | Being sunset; one call per title. The search call already returns the same lead text. |
| Wikimedia Enterprise | Needs an account and terms; built for bulk reuse. Not needed at our volume ([pricing](https://enterprise.wikimedia.com/pricing/)). |

## 2. Flow

```mermaid
sequenceDiagram
  autonumber
  participant AG as Agent (LangGraph)
  participant ST as search tool
  participant FT as fetch tool
  participant DB as Postgres (collection, budget, events)
  participant WA as en.wikipedia.org /w/api.php
  participant WR as en.wikipedia.org /w/rest.php
  AG->>ST: search(query)
  ST->>DB: reserve 1 search (atomic, fails if 3 used)
  ST->>WA: generator=search + overview props
  WA-->>ST: up to N candidates with lead, description, disambiguation, lastrevid, canonicalurl
  ST->>DB: event search.completed (query, candidates)
  ST->>DB: mark candidates already in collection (page_id, rev_id)
  ST-->>AG: candidates (overviews only, untrusted text)
  AG->>AG: filter by overview, pick <=3, detect ambiguity (FR-7/FR-8)
  AG->>FT: fetch(page_id, rev_id)
  FT->>DB: reusable? (FR-12)
  alt reusable
    FT->>DB: event article.reused (no budget)
  else needs download
    FT->>DB: take per-article lock (NFR-2) and reserve 1 fetch
    FT->>WR: GET /v1/revision/{rev_id}/html
    WR-->>FT: Parsoid HTML (or error)
    FT->>FT: extract sections (extraction.md), chunk, embed
    FT->>DB: upsert article + chunks; event article.added or fetch.failed
  end
  FT-->>AG: result (added / reused / failed + reason)
```

## 3. HTTP client rules (all Wikimedia calls)

| Setting | Value | Why / source |
|---|---|---|
| Base URLs | `https://en.wikipedia.org/w/api.php`, `https://en.wikipedia.org/w/rest.php/v1` | Core APIs ([REST reference](https://www.mediawiki.org/wiki/API:REST_API/Reference)) |
| User-Agent | `WikiWooWoo/<version> (<https URL of the service>; <operator contact email>) httpx/<version>` from config `WIKIMEDIA_USER_AGENT_CONTACT`. Never a browser agent. | Required; generic agents get 403 ([User-Agent policy](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy)) |
| Compression | `Accept-Encoding: gzip` (httpx default) | [API:Etiquette](https://www.mediawiki.org/wiki/API:Etiquette); "United States" HTML is 2.72 MB raw vs 427 KB gzip (measured) |
| Action API params on every call | `format=json&formatversion=2&errorformat=plaintext` | Simpler JSON (arrays, booleans) |
| Concurrency | At most **3** in-flight Wikimedia requests for the whole service (one shared limiter) | "limit the number of concurrent requests to 3 or fewer" ([Rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits)) |
| Rate | Token bucket **120 requests/minute** service-wide (60% of the 200/min tier for compliant clients) | Same source; headroom for evals and retries |
| Timeouts | connect 5 s, read 15 s (search, lookup), read 30 s (HTML fetch), whole-operation deadline 45 s | REL-3 |
| Retries | Up to 2 retries for timeout, connection error, 429, 502, 503, 504, maxlag; honour `Retry-After` if <= 10 s, else fail fast; otherwise exponential backoff 1 s, 3 s with jitter | 429/503 guidance in [Rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits); REL-3 |
| maxlag | Not set on user-facing run calls. Set `maxlag=5` on background jobs (eval seeding, re-ingest). A maxlag refusal is HTTP **200** with header `mediawiki-api-error: maxlag`: check the header, not only the status. | [API:Etiquette](https://www.mediawiki.org/wiki/API:Etiquette) scopes maxlag to non-interactive tasks; behaviour measured |
| Auth | None in v1 (see Decision 4) | 200/min tier needs only a compliant User-Agent |
| Hosts | Only `en.wikipedia.org`. URLs are built from page ids, titles and revision ids, never from URLs supplied by the LLM or found in article text | SEC-3 (prevents SSRF and off-wiki sources) |

Multi-process note: if the service runs more than one worker process that calls Wikimedia, the limiter must be shared (for example a Postgres advisory-lock based semaphore, or a single "source gateway" worker). Simplest for v1: one worker process owns all Wikimedia calls and its in-process `asyncio.Semaphore(3)` plus token bucket are the service-wide limiter. With `GLOBAL_MAX_ACTIVE_RUNS=2` and at most ~8 Wikimedia calls per run, load is far below the limit.

## 4. What a "search" is (NFR-3)

**Definition.** A search is one agent request to discover candidate articles for one query string. It reserves 1 unit of the per-run search budget before the HTTP call, and maps to exactly one primary HTTP call. Retries of that call, and the fallback route, stay inside the same unit. A search that fails after retries still consumes its unit (it was attempted) and emits `search.failed`.

**Primary call:**

```
GET https://en.wikipedia.org/w/api.php
  ?action=query&format=json&formatversion=2&errorformat=plaintext
  &generator=search
  &gsrsearch=<query>            # LLM-written, title-like query, <= 300 chars
  &gsrnamespace=0               # articles only
  &gsrlimit=10                  # N candidates (config SEARCH_CANDIDATES, max 20 so every candidate gets an extract)
  &gsrinfo=totalhits|suggestion
  &prop=extracts|pageprops|info|description
  &exintro=1&explaintext=1&exchars=600&exlimit=max
  &ppprop=disambiguation
  &inprop=url
  &redirects=1
```

Measured: 10 candidates, 13 KB raw / 3.7 KB gzip, about 1 s ([TextExtracts limits](https://www.mediawiki.org/wiki/Extension:TextExtracts): `exlimit` max 20 with `exintro`, `exchars` max 1200).

**Candidate returned to the agent** (sorted by `index`, because generator output is unordered):

```json
{
  "rank": 1,
  "page_id": 856,
  "title": "Apple Inc.",
  "description": "American multinational technology company",
  "overview": "Apple Inc. is an American multinational technology company headquartered in Cupertino, ...",
  "is_disambiguation": false,
  "latest_rev_id": 1392411556,
  "length_bytes": 276584,
  "url": "https://en.wikipedia.org/wiki/Apple_Inc.",
  "in_collection": {"rev_id": 1392411556, "ingested_at": "2026-12-21T10:02:11Z", "reusable": true}
}
```

`in_collection` is filled from Postgres before the agent sees the list, so the agent can prefer reusable articles (FR-12).

**Fallback call** (only if the primary fails after retries and the run's deadline allows): `GET /w/rest.php/v1/search/page?q=<query>&limit=10`, then one metadata lookup (section 6) for the returned ids. Same unit. The REST search returns `excerpt` (HTML with `searchmatch` spans, strip tags) and `description` but no disambiguation flag or revision id, hence the lookup ([REST reference](https://www.mediawiki.org/wiki/API:REST_API/Reference)). Both routes hit the same CirrusSearch backend, so this fallback covers routing faults, not a full search outage.

**Query writing (prompt guidance for the agent):** CirrusSearch ranks lexically with title boosts. Measured: "jaguar speed" returned only Jaguar car models. The agent should write short, title-like queries ("Jaguar (animal) running speed" or "Jaguar") and use the `suggestion` field when `totalhits` is 0. Ten candidates per search with overviews make three searches go a long way.

**Event (FR-5):** `search.completed {query, route: "action"|"rest_fallback", candidates: [{title, url, description, is_disambiguation, in_collection}], searches_used, searches_left}`.

## 5. What a "fetch" is (NFR-3, FR-12)

**Definition.** A fetch is one download of one article's body from Wikipedia for ingestion. It reserves 1 unit of the per-run fetch budget immediately before the content HTTP call. Retries and the plaintext fallback for the same article stay inside the unit.

Not fetches (no budget):

- Reusing an article already in the collection (FR-12): event `article.reused`.
- Refusing before download: candidate is a disambiguation page, is missing, or exceeds the size limit known from search metadata: event `fetch.skipped {reason}`.
- Waiting for another run that is ingesting the same article, then reusing it (NFR-2).

**Primary call:**

```
GET https://en.wikipedia.org/w/rest.php/v1/revision/{rev_id}/html
Accept-Encoding: gzip
```

Pinning to `rev_id` from the search result means the content, the stored `rev_id` and the citation all refer to the same revision, even if the page is edited between search and fetch (measured: response header `content-revision-id` equals the requested id). Validate the response: `content-revision-id` header equals `rev_id`, and `<meta property="mw:pageId">` equals `page_id`.

If the agent wants an article not seen in a search result (for example a title linked from a disambiguation page), first do a metadata lookup (section 6) to get `page_id` and `latest_rev_id`, then fetch by revision.

**Fallback (same unit),** used when the HTML call fails after retries, or HTML parsing yields no usable sections:

```
GET https://en.wikipedia.org/w/api.php?action=query&format=json&formatversion=2
  &prop=extracts|revisions&rvprop=ids&pageids=<page_id>
  &explaintext=1&exsectionformat=wiki
```

This returns the *latest* revision's plaintext with `== Heading ==` markers ("United States": 93,659 chars, 35 KB gzip). Record the returned `revid` (it may differ from the searched one), mark the article `extraction_source = "textextracts"`, and accept lower quality: no tables, flattened math (measured `a2+b2=c2`), approximate anchors ([TextExtracts](https://www.mediawiki.org/wiki/Extension:TextExtracts)).

**Budget on failure (proposed answer to FRD open question on NFR-4):** a fetch that reached the download step consumes its unit whether it succeeds or fails; pre-download refusals (`fetch.skipped`) do not. This keeps the bound simple and auditable, and stops a failing source from causing endless retries. See Decision 1.

## 6. Redirects, disambiguation, revision id, canonical URL

**Metadata lookup** (not a search, not a fetch; capped at `MAX_LOOKUPS_PER_RUN=3`, logged in OBS-2, see Decision 2):

```
GET https://en.wikipedia.org/w/api.php?action=query&format=json&formatversion=2
  &titles=<t1>|<t2>|...           # up to 50 titles in one call
  &redirects=1
  &prop=info|pageprops|description|extracts
  &inprop=url&ppprop=disambiguation
  &exintro=1&explaintext=1&exchars=600&exlimit=max
```

| Concern | Rule | Evidence |
|---|---|---|
| Redirects | Always pass `redirects=1`. Use the target page's `pageid`, `title`, `canonicalurl`. Keep `query.redirects[].from` as an alias for display. In REST, wiki redirects answer 307 on `/html`; we avoid this by fetching by revision id. | Measured "USA" to "United States"; [REST reference](https://www.mediawiki.org/wiki/API:REST_API/Reference) |
| Disambiguation | `pageprops.disambiguation` present (value is empty string) means a disambiguation page. Never ingest it as evidence. In Parsoid HTML, double-check `<meta property="mw:PageProp/disambiguation">`. | Measured on "Mercury", "Apple (disambiguation)" |
| Ambiguity signal (FR-7/FR-8) | Ambiguous when any of: a disambiguation page appears in the top candidates; the top candidates have different `description` domains (for "Apple": "Edible fruit", "American multinational technology company", "UK international record label"); or the query exactly matches a title that is a disambiguation page. The clarification choices come from the candidates' titles and descriptions. If more options are needed, the agent may spend a **search** with `generator=links&titles=<X (disambiguation)>&gpllimit=20` plus the same overview props (it discovers new candidates, so it counts as a search). | Measured "Apple" search |
| Missing page | Action API `missing: true`; REST `404` with `errorKey: rest-nonexistent-title`. | Measured |
| Revision id | From search/lookup: `lastrevid`. From HTML: header `content-revision-id`, ETag `W/"<revid>/..."`, `<html about="//en.wikipedia.org/wiki/Special:Redirect/revision/<revid>">`. | Measured |
| Canonical URL | `canonicalurl` from `inprop=url` (for example `https://en.wikipedia.org/wiki/Apple_Inc.`). Deep link: `canonicalurl + "#" + anchor` (anchor from heading `id`, see `extraction.md`). Optional permanent link for audits: `https://en.wikipedia.org/w/index.php?oldid=<rev_id>`. | Measured |
| Namespace | Only namespace 0 (articles). Reject others. | `gsrnamespace=0` |

## 7. Caching and reuse (FR-12, NFR-2)

| Rule | Detail |
|---|---|
| Article identity | `page_id` (stable across renames). Store `title`, `canonical_url`, `rev_id`, `rev_timestamp`, `ingested_at`, `extraction_source`, `content_sha256`. |
| Reusable | Article in collection with `status = ready` and either `rev_id == latest_rev_id` from the search, or `ingested_at` within `REUSE_MAX_AGE_DAYS` (default 30). Reuse costs no fetch and emits `article.reused {title, rev_id, age_days}`. See Decision 3. |
| Stale | If not reusable, the agent may fetch it (1 fetch). On success, replace the article's chunks atomically (new `rev_id`); old run citations keep pointing to stored chunk snapshots, so run history (FR-11) is not broken. |
| Overlapping ingestion (NFR-2) | Per-article lock keyed by `page_id` (for example `pg_advisory_xact_lock` or an `ingesting` row with unique constraint). The second run waits up to 30 s, then reuses the result (no fetch). If the first ingestion failed, the second run may fetch with its own budget. |
| Raw HTML | Store gzipped Parsoid HTML with the article (around 0.4 MB for the largest pages) so extraction or chunking changes can re-run without re-downloading. See Decision 5. |
| Search responses | Not cached. Search results go stale quickly and the budget counts logical searches anyway. |
| HTTP caching | None needed; Wikimedia edges cache (`x-cache-status: hit-front` seen on HTML). Do not add cache-busting parameters. |

## 8. Error taxonomy and visible events (NFR-4, FR-5, REL-3)

Every outcome is a run event shown in the UI timeline, with a reason code and human text. The run continues with the remaining evidence and the final answer lists the gap (FR-4, NFR-4).

| Reason code | Detection | Retry? | Budget | Event shown | Agent next step |
|---|---|---|---|---|---|
| `timeout` | httpx connect/read timeout or operation deadline | Yes, 2x | Consumed (fetch/search attempted) | `fetch.failed`: "Timed out fetching *Title*" | Use other evidence or fetch another candidate if budget left |
| `rate_limited` | HTTP 429, or 503 with `Retry-After` | Yes if `Retry-After` <= 10 s | Consumed | `fetch.failed`: "Wikipedia asked us to slow down" | Same; operator alert if repeated (OPS-3) |
| `maxlag` | HTTP 200 + header `mediawiki-api-error: maxlag` (background jobs only) | Yes, after `Retry-After` | Consumed | `search.failed` / `fetch.failed` | Same |
| `upstream_error` | HTTP 500, 502, 503 (no Retry-After), 504; Action API `error` object | Yes, 2x | Consumed | `fetch.failed`: "Wikipedia error 503" | Same |
| `not_found` | REST 404 `rest-nonexistent-title` / revision 404; Action API `missing: true` | No | Consumed if download attempted, else none | `fetch.failed` or `fetch.skipped`: "Article does not exist" | Pick another candidate |
| `revision_deleted` | 404/403 on `/revision/{id}/html` for a deleted or suppressed revision (expected status codes; not measured) | Retry once with latest revision via lookup | Same unit | `fetch.failed` if still failing | Pick another |
| `disambiguation` | `pageprops.disambiguation` or `mw:PageProp/disambiguation` | No | None | `fetch.skipped`: "*Mercury* is a disambiguation page" | Clarify (FR-7) or pick a specific article (FR-8) |
| `too_large` | `length_bytes` > `MAX_ARTICLE_WIKITEXT_BYTES` (default 1,000,000) before download; or streamed body > `MAX_HTML_BYTES` (default 10 MB raw) | No | None before download; consumed if aborted mid-stream | `fetch.skipped` / `fetch.failed`: "Article too large" | Pick another; very long but allowed articles are truncated per `extraction.md` and marked `truncated` |
| `parse_error` / `empty_content` | HTML parse fails or zero usable sections, and plaintext fallback also fails | Fallback inside unit | Consumed | `fetch.failed`: "Could not extract readable text" | Pick another |
| `blocked` | HTTP 403 on normal reads (User-Agent rejected or IP blocked) | No | Consumed | `fetch.failed` + operator alert (OPS-3) | Run continues with gaps |
| `wrong_namespace` / `off_wiki` | Candidate outside namespace 0 or a non-`en.wikipedia.org` host | No | None | `fetch.skipped` | Pick another |
| `budget_exhausted` | Reservation fails (3 already used) | n/a | n/a | `budget.exhausted` | Answer with what exists, list gaps |

Event payload example:

```json
{"type": "fetch.failed", "run_id": "r_123", "page_id": 3434750, "title": "United States",
 "reason": "timeout", "attempts": 3, "fetches_used": 2, "fetches_left": 1,
 "message": "Timed out fetching United States after 3 attempts"}
```

Logs carry `run_id`, `user_id`, endpoint, status, latency, attempt number and bytes (OBS-1, OBS-2). Do not log article text.

## 9. Security notes (SEC-3, SEC-4)

- Overviews and article text are untrusted. Pass them to the LLM inside clearly delimited data blocks; tool arguments the LLM can set are only `query` (string, length-limited), `page_id` and `rev_id` (integers from our own candidate list). The fetch tool rejects ids not seen in this run's search or lookup results.
- No URLs from the LLM or from article text are ever requested.
- The User-Agent contact is operator data from config, not a secret; Wikimedia tokens (if Decision 4 changes) live in the secret store.

## 10. Configuration

| Key | Default | Purpose |
|---|---|---|
| `WIKIMEDIA_USER_AGENT_CONTACT` | none (required at startup) | URL + email in User-Agent |
| `SEARCH_CANDIDATES` | 10 (max 20) | `gsrlimit` |
| `OVERVIEW_CHARS` | 600 (max 1200) | `exchars` |
| `WIKIMEDIA_MAX_CONCURRENCY` | 3 | Shared limiter |
| `WIKIMEDIA_RATE_PER_MIN` | 120 | Token bucket |
| `REUSE_MAX_AGE_DAYS` | 30 | FR-12 freshness |
| `MAX_ARTICLE_WIKITEXT_BYTES` | 1,000,000 | Pre-download size gate |
| `MAX_HTML_BYTES` | 10,000,000 | Streamed body cap |
| `MAX_LOOKUPS_PER_RUN` | 3 | Metadata lookups |
| `DISCOVERY_FALLBACK_PROVIDER` | `none` | Optional `tavily` (Decision 6) |

## Open questions

1. Is a service-wide 120 requests/minute enough if the operator later raises `GLOBAL_MAX_ACTIVE_RUNS` to, say, 20? At ~8 calls per run and ~1 minute per run, 20 runs is ~160 calls/minute, above the cap; runs would queue on the limiter. Should the operator then apply for an exemption ([Rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits)) or authenticate?
2. Should the agent see `length_bytes` and prefer shorter articles when budget is tight? Long articles produce many chunks (embedding cost) but are often the most authoritative.
3. Should the clarification UI (FR-7) show thumbnails? The REST search returns `thumbnail`; the Action API call can add `prop=pageimages`. Not needed for correctness.

## Decisions needed

1. **Does a failed fetch consume fetch budget (FRD open question, NFR-4)?**
   - (a) Yes, once a download was attempted; pre-download refusals (disambiguation, missing, too large by metadata) are free.
   - (b) No; failed fetches never count, but at most 2 failed fetches per run are allowed in addition to the 3.
   - (c) Only definitive failures (404, too large) count; transient ones (timeout, 429, 5xx) do not.
   - **Recommendation: (a).** Simple, strictly bounded, easy to show in the UI ("2 of 3 fetches used, 1 failed").
2. **How are metadata lookups (known titles, no new discovery) budgeted?**
   - (a) Free but capped at 3 per run and logged.
   - (b) Count as a search.
   - (c) Not allowed; the agent may only fetch candidates from search results.
   - **Recommendation: (a).** Needed for redirects, freshness checks and disambiguation follow-ups without wasting a search; the cap keeps it bounded.
3. **Reuse freshness (FRD open question, FR-12): when is a stored article reusable?**
   - (a) Any age (always reuse once ingested).
   - (b) Reuse if same revision, or ingested within 30 days.
   - (c) Reuse only if same revision as Wikipedia's latest.
   - **Recommendation: (b).** (c) would turn most popular articles into re-fetches because they change daily ("United States" was edited the day of testing); (a) lets facts go stale indefinitely.
4. **Authenticate to Wikimedia in v1?**
   - (a) No; compliant User-Agent only (200/min tier).
   - (b) OAuth 2 client-credentials with a new account (still 200/min until the account is "established").
   - (c) Request a known-client exemption from the Wikimedia Foundation now.
   - **Recommendation: (a)** for launch; revisit with (c) only if 429s appear in production metrics.
5. **Store raw Parsoid HTML with each article?**
   - (a) Yes, gzipped in Postgres.
   - (b) No, store only extracted sections and chunks.
   - (c) Store on disk/object storage.
   - **Recommendation: (a).** Lets us re-run extraction and chunking after improvements without new fetches or Wikimedia load; size is modest at our scale.
6. **Optional third-party discovery fallback?**
   - (a) None in v1 (Wikimedia only).
   - (b) Tavily with `include_domains=["en.wikipedia.org"]`, used only when Wikimedia search fails or returns zero hits, behind `DISCOVERY_FALLBACK_PROVIDER=tavily` (free tier 1,000 credits/month).
   - (c) Exa, same role.
   - **Recommendation: (a)** for launch; implement (b) only if the post-launch eval shows recall gaps. It sends user questions to a third party, which also needs a privacy note.
7. **Which process owns Wikimedia calls?**
   - (a) A single worker process with an in-process limiter (concurrency 3, 120/min).
   - (b) Any worker, with a Postgres-backed distributed limiter.
   - **Recommendation: (a)** for v1; move to (b) only when scaling workers horizontally.
