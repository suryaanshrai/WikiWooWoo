# Search and source providers: comparison

Status: draft v0.1 (2026-12-21). Owner: sources research. Decision record: `recommendation.md`. Text extraction: `extraction.md`.

Requirements in scope: FR-2 (discover and ingest), FR-3 (adapt), FR-4 (citations with title + URL + section), FR-5 (show searches and articles live), FR-7/FR-8 (ambiguity, e.g. "Apple"), FR-12 (reuse), NFR-2 (overlapping ingestion), NFR-3 (3 searches + 3 fetches per run), NFR-4 (visible fetch failures), REL-3 (timeouts, bounded retries), SEC-3 (article text is untrusted), OBS-2 (searches/fetches used).

## 1. What we need from a source

The agent answers only from English Wikipedia (FRD section 7). So the provider must do two jobs:

1. **Discovery (a "search").** Turn a query into a ranked list of candidate English Wikipedia articles. Each candidate should carry enough of an **overview** (lead text, short description, disambiguation flag, size, revision id) so the agent can filter candidates *before* spending fetch budget. This is the user's "analysis of overviews before indexing" step in `../00-frd/proposed-design.md`, and the audit there notes the overview "needs to come from search results, not from a fetch".
2. **Content (a "fetch").** Download one article at a known revision, with section structure and anchors, so `extraction.md` can produce section-based chunks with deep links (FR-4).

The budget (NFR-3) is defined per logical operation, so an option is better when one logical operation is one HTTP call with a predictable cost.

## 2. Options at a glance

| # | Option | Job | Wikipedia-only? | Cost | Auth |
|---|---|---|---|---|---|
| A | MediaWiki Action API (`/w/api.php`): `generator=search` + `prop=extracts|pageprops|info|description` | Search + overview, metadata, plaintext fallback | Native | Free | None (User-Agent required) |
| B | MediaWiki REST API (`/w/rest.php/v1/...`): `search/page`, `page/{title}/html`, `revision/{id}/html`, `page/{title}/bare` | Search, Parsoid HTML fetch | Native | Free | None (User-Agent required) |
| C | RESTBase `rest_v1` (`/api/rest_v1/page/summary`, `page/html`) | Summary, HTML | Native | Free | None |
| D | api.wikimedia.org gateway (`core/v1/...`) | Same as B via gateway | Native | Free | Optional token |
| E | Wikimedia Enterprise APIs (On-demand, Snapshots) | Bulk / structured content | Native | Free tier, paid custom | Account required |
| F | Tavily Search + Extract | Web search filtered to `en.wikipedia.org`, page extraction | Via domain filter | Credits | API key |
| G | Exa Search + Contents | Neural web search with `includeDomains` | Via domain filter | Per 1k requests | API key |
| H | Brave Search API | Web search (`site:` style) | Via query operator | Per 1k requests | API key, card |
| I | SerpAPI (Google results) | Scraped Google SERP | Via `site:` | Monthly plans | API key |
| J | Bing Web Search API | Retired 2025-08-11 | n/a | n/a | n/a |
| K | Perplexity Search API / Sonar | Web search / LLM answer | Via domain filter | Per 1k requests (+ tokens for Sonar) | API key |
| L | Jina Reader (`r.jina.ai`) | URL to Markdown | n/a (extractor) | Token-metered | Optional key |
| M | Firecrawl | Scrape / search | Via filter | Credits | API key |
| N | Wikipedia MCP servers (e.g. `wikipedia-mcp`) | Wrapper over A/B | Native | Free | None |
| O | Python wrappers (`wikipedia`, `Wikipedia-API`, `mwclient`, `pywikibot`, LangChain `WikipediaRetriever`) | Wrapper over A | Native | Free | None |

## 3. Wikimedia native APIs (A to E)

### 3.1 Measured behaviour (2026-12-21, single client, from the docs author's machine)

These numbers come from live calls made while writing this doc. They are indicative only; latency from the production server will differ.

| Call | Result | Size | Time |
|---|---|---|---|
| A: `generator=search` (10 results) + `prop=extracts` (`exintro`, `explaintext`, `exchars=600`) + `pageprops` + `info` (`inprop=url`) + `description`, query "jaguar speed" | 10 candidates, each with ~600-char lead, `lastrevid`, `length`, `canonicalurl`, short description, disambiguation flag | 13.3 KB raw, 3.7 KB gzip | ~1.0 s |
| A: same with "Apple", 5 results | "Apple" (fruit), "Apple Inc.", "Apple Records", "IPhone", "Apple (disambiguation)" with `pageprops.disambiguation` | 3.6 KB | ~1 s |
| B: `/w/rest.php/v1/page/United_States/html` (Parsoid) | 200, `content-revision-id: 1392658324`, 55 `<section>` elements | 2.72 MB raw, 427 KB gzip | 1.7 to 2.2 s |
| B: `/w/rest.php/v1/revision/1390068317/html` ("Apple") | 200, revision-pinned HTML | 739 KB raw | ~2.2 s |
| A: `prop=extracts` full plaintext, `exsectionformat=wiki`, "United States" | 93,659 characters with `== Heading ==` markers | 35 KB gzip | ~1.2 s |
| A: `action=parse&prop=text&parser=parsoid` "United States" | Same Parsoid HTML inside JSON | 439 KB gzip | ~3.0 s |
| C: `/api/rest_v1/page/html/USA` | 307 to `/w/rest.php/v1/page/United_States/html?redirect=no` (RESTBase path now served by core REST) | small | fast |
| C: `/api/rest_v1/page/summary/Mercury` | `type: "disambiguation"`, `revision`, `extract`; `cache-control: s-maxage=1209600` | ~1 KB | fast (edge cache hit) |
| A: `maxlag=-1` probe | HTTP **200** with header `mediawiki-api-error: maxlag`, `retry-after: 5` | small | fast |
| B: nonexistent title | HTTP 404, JSON `errorKey: rest-nonexistent-title` | small | fast |

Sources for the endpoints: [MediaWiki REST API reference](https://www.mediawiki.org/wiki/API:REST_API/Reference), [Extension:TextExtracts](https://www.mediawiki.org/wiki/Extension:TextExtracts), [API:Etiquette](https://www.mediawiki.org/wiki/API:Etiquette).

### 3.2 Policy, limits and etiquette (applies to A, B, C, D)

| Topic | Current rule | Source |
|---|---|---|
| User-Agent | Required on all requests. Format `<client>/<version> (<contact: URL or email>) <library>/<version>`. Missing or generic agents (for example `python-requests/x`) can get HTTP 403 or be blocked. Do not spoof a browser agent. | [User-Agent policy](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy) (edited 2026-03-27), [Access policy](https://www.mediawiki.org/wiki/Wikimedia_APIs/Access_policy) |
| Global rate limits (new in 2026) | Requests per minute: unidentified (IP only) **10**; unauthenticated bots with a compliant User-Agent **200**; authenticated new accounts **200**; established editors **2000**; bot-flagged accounts, WMCS/Toolforge, and granted exemptions are exempt (still subject to operational limits). Limits apply to Action API and REST APIs. | [Rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits) (edited 2026-11-08) |
| Enforcement timeline | Phase 1 enforcement started 2026-03-12; phase 2 (identified requests also limited) week of 2026-04-28. | [Wikimedia APIs changelog](https://www.mediawiki.org/wiki/Wikimedia_APIs/Changelog) |
| Concurrency | "limit the number of concurrent requests to 3 or fewer". Etiquette also says to send requests in series where possible. | [Rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits), [API:Etiquette](https://www.mediawiki.org/wiki/API:Etiquette) |
| 429 / 503 handling | Respect `Retry-After`; if absent wait at least 5 s or back off exponentially. | [Rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits) |
| maxlag | Recommended for non-interactive tasks (example `maxlag=1`). A maxlag refusal is HTTP 200 with `mediawiki-api-error: maxlag` and `Retry-After` (measured above). | [API:Etiquette](https://www.mediawiki.org/wiki/API:Etiquette) |
| Compression, batching | Send `Accept-Encoding: gzip`; batch titles with `|`; use generators rather than one request per result. | [API:Etiquette](https://www.mediawiki.org/wiki/API:Etiquette) |
| Auth tokens | OAuth 2.0 access tokens raise limits. OAuth 1 tokens and OAuth 2 owner-only consumers are treated as unauthenticated unless the client returns server-set cookies; prefer client-credentials or authorization-code flows. A new account only reaches the same 200/min as an anonymous compliant client. | [Rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits), [Access policy](https://www.mediawiki.org/wiki/Wikimedia_APIs/Access_policy) |
| Licence | Article text is CC BY-SA 4.0 (returned in the REST page object `license` field, measured). Citations with title + URL satisfy attribution in spirit; the answer UI should show the licence. | [REST API reference](https://www.mediawiki.org/wiki/API:REST_API/Reference), live `/w/rest.php/v1/page/Apple/bare` |

### 3.3 Endpoint status in December 2026

| Endpoint family | Status | Source |
|---|---|---|
| Action API `/w/api.php` (`query`, `parse`) | Stable. Recent changes: `action=parse&parsoid` deprecated in favour of `parser=parsoid` (2025-12-08); `format=php` sunset 2026-05-01. | [Changelog](https://www.mediawiki.org/wiki/Wikimedia_APIs/Changelog) |
| MediaWiki REST `/w/rest.php/v1/` (`search/page`, `search/title`, `page/{title}[/bare|/html|/with_html]`, `revision/{id}/...`) | Stable core API (MW >= 1.35). `search/page`: `q`, `limit` 1 to 100, returns `id`, `key`, `title`, `excerpt`, `description`, `thumbnail`. Wiki redirects give 307 on `/html` and `/with_html`; `redirect=no` stops following. | [REST API reference](https://www.mediawiki.org/wiki/API:REST_API/Reference) |
| RESTBase `/api/rest_v1/` | Being sunset in pieces. RESTBase "should be deprecated and removed from WMF sites"; `page/html` traffic is already rerouted to MediaWiki REST (our 307 test confirms). No dated sunset for `page/summary`. Do not build on it. | [RESTBase/deprecation](https://www.mediawiki.org/wiki/RESTBase/deprecation), [Phabricator T396804](https://phabricator.wikimedia.org/T396804) |
| api.wikimedia.org gateway | APIs moved to the new rate limits 2026-03-31; plan to deprecate and sunset the historic gateway and redirect the API Portal to mediawiki.org. Do not build on it. | [Changelog](https://www.mediawiki.org/wiki/Wikimedia_APIs/Changelog), [Phabricator T413438](https://phabricator.wikimedia.org/T413438) |
| TextExtracts (`prop=extracts`) | Works, but under code-stewardship review and "not actively maintained"; WMF says new production features should not be built on it. Max 20 extracts per call and only with `exintro`; `exchars` 1 to 1200; plaintext can drop newlines and leave citations; math is flattened (measured: `a2+b2=c2`). | [Extension:TextExtracts](https://www.mediawiki.org/wiki/Extension:TextExtracts) |
| Wikimedia Enterprise | Free account: 50,000 On-demand requests/month, monthly Snapshots; paid tiers custom-priced; "All accounts are subject to QPS and throughput limits". Built for bulk/commercial reuse, needs an account and accepting their terms. | [Enterprise pricing](https://enterprise.wikimedia.com/pricing/) |

### 3.4 Native features that matter for this project

| Need | How (native) | Source / evidence |
|---|---|---|
| Overview without fetch budget | `generator=search` + `prop=extracts&exintro&explaintext&exchars=600&exlimit=max` + `prop=description` returns lead text and short description for up to 20 candidates in the same call | Measured; [TextExtracts](https://www.mediawiki.org/wiki/Extension:TextExtracts) |
| Disambiguation detection | `prop=pageprops&ppprop=disambiguation` (key present = disambiguation page); in Parsoid HTML `<meta property="mw:PageProp/disambiguation">`; in `rest_v1/page/summary` `type: "disambiguation"` | Measured on "Mercury", "Apple (disambiguation)" |
| Redirects | `redirects=1` resolves and lists `query.redirects[{from,to}]` (measured "USA" to "United States"); REST `/html` returns 307 | Measured; [REST reference](https://www.mediawiki.org/wiki/API:REST_API/Reference) |
| Missing pages | Action API: `missing: true`; REST: 404 `rest-nonexistent-title` | Measured |
| Revision id | `prop=info` gives `lastrevid`; REST HTML header `content-revision-id`, ETag `W/"<revid>/..."`; Parsoid `<html about=".../revision/<revid>">` | Measured |
| Canonical URL | `inprop=url` gives `canonicalurl`/`fullurl`; Parsoid `<link rel="dc:isVersionOf">` | Measured |
| Section anchors | Parsoid `<section data-mw-section-id>` wrapping `<h2 id="Etymology">`; `id` is the URL fragment | Measured |
| Ordering of generator results | Generator output is unordered; sort by each page's `index` | Measured |
| Search quality | CirrusSearch (Elasticsearch) lexical ranking with title boosts. Literal queries matter: "jaguar speed" returned only cars | Measured |

## 4. Third-party search and extraction (F to M)

None of these return Wikipedia page ids, revision ids, disambiguation flags or section anchors. Using any of them for discovery still needs at least one Wikimedia metadata call per candidate set to get `pageid`, `lastrevid` and disambiguation status before reuse checks (FR-12) and ingestion (FR-2) can work. So each third-party "search" costs one external call plus one Wikimedia call.

| Option | Pricing (Dec 2026) | Rate limits | Wikipedia-only control | Notes | Sources |
|---|---|---|---|---|---|
| F Tavily Search | Free 1,000 credits/month; Project $30 for 4,000; PAYG $0.008/credit. Search basic/fast/ultra-fast 1 credit, advanced 2. Extract 1 credit per 5 URLs (basic). | Free 100 RPM; paid 1,000 RPM; per org | `include_domains` (max 300) with `include_domains_mode: restrict` (hard filter); `max_results` 0 to 20 | Returns `title`, `url`, `content` snippet, `score`, optional `raw_content`. Snippets are query-focused, good as overviews. URLs may be `en.m.` or other forms: normalise. | [Credits](https://docs.tavily.com/documentation/api-credits), [Rate limits](https://docs.tavily.com/documentation/rate-limits), [Search ref](https://docs.tavily.com/documentation/api-reference/endpoint/search) |
| G Exa | Search $7/1k (`auto`/`fast`), $4/1k (`lite`), deep $12/1k; contents $1/1k pages per type; $10 free monthly | 50 QPS listed for Growth; others not stated | `includeDomains` (up to 1,200, path prefixes allowed) | Semantic ranking, good for vague questions. | [Pricing](https://exa.ai/pricing), [Search ref](https://exa.ai/docs/reference/search) |
| H Brave Search | $5 per 1,000 requests, $5 monthly credit, card required, prepaid | 50 req/s | Query operator only | Storage/AI-use rights not stated on pricing page; check terms. | [Brave pricing](https://api-dashboard.search.brave.com/documentation/pricing) |
| I SerpAPI (Google) | Free 250/month; $25 for 1,000; $75 for 5,000; $150 for 15,000 | Free 50/hour; Starter 200/hour | `site:en.wikipedia.org` in query | Scraped SERP; "Legal Shield" only from $150 plan. Cached searches not billed. | [SerpAPI pricing](https://serpapi.com/pricing) |
| J Bing Web Search API | Retired 2025-08-11. Replacement "Grounding with Bing Search" returns LLM-grounded answers, not raw results | n/a | n/a | Not usable for raw URL discovery. | [Microsoft lifecycle](https://learn.microsoft.com/en-us/lifecycle/announcements/bing-search-api-retirement) |
| K Perplexity | Search API $5/1k requests, fast $1/1k; Sonar adds per-request fee plus tokens (third-party reports $5 to $12/1k by context size) | See their tier page | Domain filter supported | Sonar returns an LLM answer: wrong layer for us (we must answer from our own collection). | [Perplexity pricing](https://docs.perplexity.ai/getting-started/pricing), [secondary Sonar pricing](https://www.cloudzero.com/blog/perplexity-api-pricing/) |
| L Jina Reader | Token-metered; free key 10M tokens | 20 RPM no key; 500 RPM free/paid key | n/a (extractor) | Markdown output loses section anchors and revision id; a third party sees every URL we read. Parsoid HTML already gives us better structure for free. | [Jina Reader](https://jina.ai/reader/) |
| M Firecrawl | Free 1,000 credits; Hobby $19 for 5,000; scrape 1 credit/page, search 2 credits per 10 results | Free: 2 concurrent, 10/min | Filter | Same drawbacks as Jina for Wikipedia. | [Firecrawl pricing](https://www.firecrawl.dev/pricing) |

Quality for Wikipedia-only discovery was **not** measured for F to M (no keys in this docs phase). Qualitative expectation: semantic engines (Exa, Tavily advanced) handle vague, conversational queries better than CirrusSearch's lexical ranking, which is sensitive to word choice. The agent can compensate by writing title-like queries (see `recommendation.md` section 4). An eval comparison is listed under Decisions needed.

## 5. MCP servers and Python libraries (N, O)

| Option | Status (Dec 2026) | Assessment | Source |
|---|---|---|---|
| `wikipedia-mcp` (Rudra-ravi) | v2.0.1, 2026-05-01, MIT; depends on `wikipedia-api` + `requests`; tools `search_wikipedia`, `get_article`, `get_summary`, `get_sections`, ...; stdio/HTTP; supports `WIKIPEDIA_ACCESS_TOKEN` | Community project. Tool granularity does not match our budget units (for example `summarize_article_for_query` may fetch inside). No revision ids or disambiguation flag in its tool contract as documented. Extra process and transport to run and monitor. | [PyPI](https://pypi.org/project/wikipedia-mcp/), [GitHub](https://github.com/Rudra-ravi/wikipedia-mcp) |
| Other MCP servers (`mcp-server-wikipedia`, `cyanheads/wikipedia-mcp-server`, Docker MCP catalog entry) | Community | Same concerns. No official Wikimedia Foundation Wikipedia MCP server found; Wikimedia Deutschland runs a Wikibase/Wikidata MCP (not Wikipedia text). | [mcp-server-wikipedia](https://pypi.org/project/mcp-server-wikipedia), [Docker MCP](https://hub.docker.com/mcp/server/wikipedia-mcp/tools), [Wikidata:MCP](https://www.wikidata.org/wiki/Wikidata:MCP) |
| `langchain-mcp-adapters` | v0.3.2, 2026-08-06 | Works, but adds a hop: our tool would be LLM -> LangGraph tool -> MCP client -> MCP server -> Wikipedia. Budget, retries, error taxonomy and events (NFR-3/4, FR-5) must be enforced in our own tool wrapper anyway. | PyPI JSON API (`pypi.org/pypi/langchain-mcp-adapters/json`) |
| `wikipedia` (goldsmith) | 1.4.0, released 2014-11-15; README itself recommends other tools for serious use | Unmaintained; no User-Agent contract; hides HTTP calls. Do not use. | [PyPI](https://pypi.org/project/wikipedia/) |
| LangChain `WikipediaAPIWrapper` / `WikipediaRetriever` / `WikipediaLoader` (`langchain_community`) | Imports the 2014 `wikipedia` package; `run()` performs 1 search plus up to `top_k_results` page loads (default 3) and truncates to `doc_content_chars_max` (default 4000) | One tool call silently spends 1 search + 3 fetches: breaks NFR-3 accounting, no revision id, no sections. Do not use. | [source](https://github.com/langchain-ai/langchain-community/blob/main/libs/community/langchain_community/utilities/wikipedia.py) |
| `Wikipedia-API` | 0.17.0, 2026-12-07; requires a User-Agent; has `AsyncWikipedia`, search, sections, page id; extract formats WIKI and HTML (TextExtracts based) | Maintained and reasonable, but no revision ids documented and no Parsoid anchors. Saves little over 2 raw httpx calls. | [PyPI](https://pypi.org/project/Wikipedia-API/) |
| `mwclient` | 0.11.0, 2024-08-12 | Sync, aimed at editing bots. Not needed. | PyPI JSON API |
| `pywikibot` | 11.10.0, 2026-10-31; MediaWiki >= 1.31 | Heavy bot framework with its own config and throttling; wrong fit for a web service. | [PyPI](https://pypi.org/project/pywikibot/) |
| Raw `httpx.AsyncClient` | n/a | Two endpoints, full control of User-Agent, timeouts, retries, budget events and parsing. Smallest dependency surface. | [REST reference](https://www.mediawiki.org/wiki/API:REST_API/Reference) |

## 6. Master comparison

Scores: ++ strong, + fine, - weak, -- unsuitable. "Search units" and "fetch units" show how one logical operation maps to the NFR-3 budget and to HTTP calls.

| Criterion | A Action API search | B REST HTML fetch | B REST `search/page` | F Tavily | G Exa | H Brave | I SerpAPI | K Perplexity | L/M Jina, Firecrawl | N MCP | O LangChain wrapper |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Wikipedia discovery quality | + lexical, title-aware | n/a | + same engine as A | + semantic snippets | ++ semantic | + | ++ Google ranking | + | n/a | + (wraps A) | - |
| Overview without fetch | ++ lead extract, description, disambig flag, revid, size in 1 call | n/a | + excerpt + description only | + query snippet | + highlights (extra cost) | + snippet | + snippet | + snippet | n/a | + | -- (fetches) |
| Extraction quality | (plaintext fallback: -) | ++ Parsoid sections, anchors, math TeX | n/a | - plain/markdown | - | n/a | n/a | n/a | - Markdown, no anchors | - | -- 4000 chars |
| Disambiguation support | ++ pageprops | ++ meta tag | - none | -- | -- | -- | -- | -- | -- | - | -- (raises error) |
| Revision id + canonical URL | ++ | ++ header + HTML | - id only | -- | -- | -- | -- | -- | -- | - | -- |
| Cost | ++ free | ++ free | ++ free | + free 1k/mo then ~$0.008/search | - $7/1k | - $5/1k | - from $25/mo | - $5/1k | - | ++ | ++ |
| Rate limits | + 200/min compliant UA, <=3 concurrent | same pool | same pool | ++ 100 to 1,000 RPM | + | ++ 50 rps | - 50 to 200/hour | + | - | as A | -- uncontrolled |
| Latency (measured / typical) | ~1 s | 1.7 to 2.2 s large pages | ~1 s | unmeasured | unmeasured | unmeasured | unmeasured | unmeasured | unmeasured | +1 hop | multi-call |
| Licensing / ToS | ++ CC BY-SA, public API policy | ++ | ++ | + vendor ToS, third party sees queries | + | ? AI use rights unclear | - scraping Google | + | - | ++ | ++ |
| Reliability / lifecycle | ++ core API | ++ core API | ++ | + vendor | + vendor | + | + | - Sonar chat reportedly deprecated | + | - community | -- unmaintained dep |
| Search budget mapping | 1 search = 1 HTTP call | n/a | 1 search = 1 call | 1 search = 1 call + 1 Wikimedia metadata call | same as F | same | same | same | n/a | 1 tool call, opaque inside | 1 call = 1 search + 3 fetches |
| Fetch budget mapping | (fallback) 1 fetch = 1 call | 1 fetch = 1 call | n/a | Extract: 1 fetch = 1 call | contents | n/a | n/a | n/a | 1 fetch = 1 call | opaque | opaque |

## 7. Summary

- **Discovery:** the Action API search generator is the only option that returns, in one call, everything the overview filter needs (lead text, description, disambiguation flag, revision id, size, canonical URL, redirect resolution). Third-party engines may rank vague queries better, but every one of them still needs a Wikimedia call for ids and disambiguation, costs money, and sends user queries to another processor.
- **Content:** Parsoid HTML from the core REST API (`/w/rest.php/v1/revision/{id}/html`) is the best extraction source: section wrappers, heading ids for deep links, TeX for math, explicit classes for infoboxes, navboxes and references. RESTBase and the api.wikimedia.org gateway are being retired; avoid them.
- **Wrappers:** MCP servers and Python wrappers add a hop or hide HTTP calls, which makes NFR-3/NFR-4 accounting harder. Raw `httpx` is the smaller, more controllable choice.

See `recommendation.md` for the decision.

## Open questions

1. Is the 200 requests/minute limit for compliant unauthenticated clients counted per User-Agent, per IP, or per both for a single server? The rate-limits page says "enforced per user" without defining it for unauthenticated clients ([Rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits)). This matters if the global run cap is raised well above 2.
2. How much better do semantic engines (Tavily, Exa) find the right Wikipedia article for vague or conversational questions than CirrusSearch with LLM-written queries? Not measured; needs keys and an eval slice.
3. Does Brave's API terms allow storing results for AI use? The pricing page does not say.
4. Will `rest_v1/page/summary` be sunset in 2027? No date published. We do not depend on it in the recommendation, but other docs might.

## Decisions needed

1. **Primary search provider.** Which provider performs a "search" (NFR-3)?
   - (a) MediaWiki Action API `generator=search` with overview props. Free, one call, full metadata.
   - (b) Tavily with `include_domains=["en.wikipedia.org"]`, then one Wikimedia metadata call.
   - (c) Exa with `includeDomains`, then one Wikimedia metadata call.
   - (d) Run (a) and (b) in parallel and merge (counts as one search).
   - **Recommendation: (a).** Revisit only if the eval slice in question 3 below shows a clear recall gap.
2. **Article content source.** Which endpoint performs a "fetch"?
   - (a) Core REST Parsoid HTML pinned to revision: `/w/rest.php/v1/revision/{rev_id}/html`.
   - (b) TextExtracts full plaintext via Action API.
   - (c) Wikitext via `prop=revisions&rvprop=content` and our own parser (`mwparserfromhell`).
   - (d) Jina Reader or Firecrawl Markdown.
   - **Recommendation: (a)**, with (b) as the automatic fallback inside the same fetch unit (see `recommendation.md`).
3. **Run a provider bake-off eval before launch?**
   - (a) No; ship Wikimedia-only and watch "no relevant article found" gaps in production.
   - (b) Yes; add an eval slice (~20 vague questions) comparing Action API vs Tavily discovery recall@5, using Tavily's free 1,000 credits.
   - (c) Yes, and include Exa too.
   - **Recommendation: (a) for the launch deadline, then (b)** in the first week after launch.
4. **Use an MCP server or Python wrapper for Wikipedia access?**
   - (a) No; raw `httpx` behind our own LangGraph tools.
   - (b) `wikipedia-mcp` via `langchain-mcp-adapters`.
   - (c) `Wikipedia-API` library.
   - **Recommendation: (a).**
