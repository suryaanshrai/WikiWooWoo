# Design audit: user's proposed pipeline vs FRD

Status: draft v0.1 (2026-12-21). Inputs: `../../problem_statement.md`, `../00-frd/FRD.md`, `../00-frd/proposed-design.md`, `../00-frd/decisions-log.md`.

This audit has three parts:

1. A gap matrix: every FRD requirement, the diagram element that covers it, a status, and a concrete fix.
2. A component-by-component review of the diagram on its own merits.
3. What the design does well, and conflicts with decisions already made.

The companion docs are `simplifications.md` (recommended revised flow) and `expected-performance.md` (latency, cost and quality risk estimates).

## 1. How to read this audit

Diagram element short names, used in the matrix:

| Short name | Diagram element |
|---|---|
| REQ | Request |
| DGA | DATA GATHERING AGENT |
| QUT | QUERY USER TOOL |
| WAT | Wikipedia API tool |
| IDX | DATA INDEXING IN VECTOR STORE |
| VS | Vector store |
| QA | QUERY ANALYSER |
| OUT | OUTPUT (grouped queries) |
| RA | RETRIEVAL AGENT (with LLM re-rank) |
| SUM | SUMMARIZER |
| J | JUDGE |
| RESP | Response |
| SM | STATE MANAGEMENT |
| NS | NOTIFICATION SERVICE |

Status values:

| Status | Meaning |
|---|---|
| Covered | The diagram covers the requirement fully enough to implement. |
| Partial | The intent is there but key behaviour or acceptance criteria are missing. |
| Missing | Nothing in the diagram addresses it. |
| Conflicting | Something in the diagram works against the requirement as written. |
| Out of diagram scope | Infrastructure or process requirement that an agent diagram is not expected to show. Listed with the doc that owns it. Still counted as missing until that doc exists. |

"Owner doc" points to the folder that should hold the detailed design (see `../README.md`).

## 2. Gap matrix

### 2.1 Functional requirements

| ID | Requirement (short) | Covering element(s) | Status | Gap | Concrete fix | Owner doc |
|---|---|---|---|---|---|---|
| FR-1 | Accept questions with unique `request_id`, idempotent | REQ, SM ("UUID") | Partial | SM speaks of a request UUID, but it is unclear whether that UUID is server-generated or the client's `request_id`. No idempotency, no validation errors, no response shape. | Separate client `request_id` from server `run_id`. Unique index on `(user_id, request_id)`. `POST /runs` uses `INSERT ... ON CONFLICT DO NOTHING RETURNING`, then reads the existing row on conflict, and returns `200` with the existing run instead of `201`. If the same `request_id` arrives with a different question, return `409`. | 02-backend |
| FR-2 | Agent chooses searches and articles; app fetches, extracts text, stores passages with title, URL, revision | DGA, WAT, IDX, VS | Partial | Choice of searches and articles is assigned to DGA, but "planning and grounding" is vague. Text extraction method is unspecified. Revision id is not in the chunk metadata. `question-id` on chunks conflicts with a shared collection (see MU-1). | Add `revision_id`, `page_id`, `section_path` and `ordinal` to chunk metadata. Name the extraction method (MediaWiki TextExtracts plain text with section markers, or Parse API HTML stripped to text; chosen in 09-sources). Drop `question-id`; use a `run_articles(run_id, article_id, status)` link table. | 02-backend, 09-sources |
| FR-3 | Retrieve, judge sufficiency, search/fetch another article within budget | J -> QA loop, RA | Partial (close to conflicting) | The judge loops back to QA, which only re-queries the vector store. No edge leads back to DGA or WAT, so "look for another article" has no path. This is the most important functional gap. | Route the judge's "insufficient evidence" verdict to the research step that owns search and fetch tools, carrying the judge's missing aspects as concrete queries. Bound the loop by the shared budget counter (NFR-3) and a loop cap of 1. See `simplifications.md` section 5. | 04 (this folder), 02-backend |
| FR-4 | Every material claim cites title + URL (ideally section); gaps listed; unresolvable citations rejected | SUM, J, RESP | Partial | Citation shape (`[[annotation]]`, `annotation_id`, `chunk_id`) is not resolved to title + URL + section anywhere. No deterministic validator. "Warnings about unverified data" is the right idea for gaps but has no schema. | Writer emits structured claims with chunk ids. A code validator checks every chunk id is in the run's evidence set, resolves it to title, revision permalink and section anchor, and drops or flags anything that does not resolve. Gaps are a typed list (`no_evidence`, `fetch_failed`, `budget_exhausted`, `conflicting_sources`, `ambiguous`). See section 3.10. | 02-backend |
| FR-5 | Live browser view: status, searches, articles added/reused/failed, final answer or error | SM, NS | Missing | SM lists states, but there is no event stream, no browser view, and searches and articles are not emitted as events. | Append-only `run_events` table (one row per search, article added/reused/failed, phase change, answer, error) with a monotonically increasing `seq`. SSE endpoint streams events after `Last-Event-ID`, so reconnects replay missed events. LangGraph custom stream events can feed the same table. | 01-architecture, 02-backend, 03-frontend |
| FR-6 | Notify receiver at terminal state; show delivered / awaiting retry / failed; result never lost | NS | Partial | NS is notified "on state changes", which mixes live progress (FR-5) with end-of-run notification (FR-6). No delivery status, no retry, no guarantee the result survives notification failure. | Split the two. Live progress goes over SSE. Terminal notification is a row in a durable `notification_outbox` written in the same transaction that sets the terminal state, so the result is committed before any delivery attempt. A worker delivers and updates status. | 01-architecture |
| FR-7 | Interactive clarification: pause in `awaiting_clarification`, choices, resume via UI/API, slot released, timeout | QUT (from DGA and QA) | Partial | The tool exists, and "choices amongst a list of filtered articles" is a strong idea. Missing: pause semantics, slot release, resume API, timeout, cap on how many times the run may ask. Two components (DGA and QA) can both ask, so a user may be asked twice. | One clarification point per run, placed after the first search so choices are grounded in real articles. Implement with LangGraph `interrupt()` in a dedicated node with no side effects before the interrupt. On interrupt the worker sets `awaiting_clarification`, releases the slot and exits. Resume with `Command(resume=choice)` after re-acquiring a slot. Max one clarification per run. | 04 (this folder), 01-architecture |
| FR-8 | Non-interactive mode: answer with named interpretations and stated assumption, or ask to resubmit | none | Missing | No mode switch; QUT assumes a human is present. | Mode flag per request (default from API key setting). In non-interactive mode the clarify step answers the most likely interpretation, states the assumption at the top of the answer, and lists other interpretations with the article each would use. | 04 (this folder) |
| FR-9 | Browser notification via toast + OS Notification API, ACK marks delivered | NS | Missing | NS has no channel defined. | SSE `run.finished` event carries a `notification_id`; the client shows toast and OS notification and POSTs an ACK; the outbox row becomes `delivered_browser`. | 01-architecture, 03-frontend |
| FR-10 | Email fallback via SMTP with retries | none | Missing | | Outbox worker sends email if no ACK within the configured timeout; exponential backoff; final status recorded. | 01-architecture |
| FR-11 | Run history with timeline, answer, citations, notification status | SM | Partial | SM holds per-request state; no history, no timeline. | Falls out of `runs` + `run_events` + `answers` + `notification_outbox`; add list and detail endpoints scoped to the key's user. | 02-backend, 03-frontend |
| FR-12 | Reuse collection articles without spending fetch budget; UI shows "reused" | WAT ("check for existing in collection") | Partial | The check exists. Not specified: reuse key (page id + revision), freshness policy, that reuse costs no fetch budget, and that reuse is a visible event. | Reuse key `page_id`; reuse if stored `revision_id` age is within the freshness window (FRD open question). Reuse emits an `article.reused` event and does not increment `fetches_used`. | 02-backend |
| FR-13 | Operator collection reset | none | Out of diagram scope | | Admin CLI that truncates `articles`, `chunks` inside a transaction, refusing while runs are active (or after draining). Run history keeps article titles and URLs denormalized in citations so it stays readable. | 07-deployment, 02-backend |
| FR-14 | Cancel queued, running or paused run | none | Missing | | `POST /runs/{id}/cancel` sets a cancel flag; the graph checks it between nodes and inside tools; paused runs are cancelled directly; slot freed. | 01-architecture |
| FR-15 | Model per stage configurable and recorded | RA ("flash lite or haiku") | Partial | Cost awareness is there for one stage only. | Per-stage model config (`plan`, `research`, `write`, `judge`, `embed`) with operator defaults; record the resolved model ids on each run. | 02-backend |

### 2.2 Non-functional requirements

| ID | Requirement (short) | Covering element(s) | Status | Gap | Concrete fix | Owner doc |
|---|---|---|---|---|---|---|
| NFR-1 | Max 2 active runs per user, global cap, FIFO queue with visible position | none | Missing | No queue, no slots. | Slots table or advisory locks in Postgres; queue ordered by `created_at`, scheduler picks the oldest run whose user has fewer than 2 active runs while global active < cap. Paused runs do not hold slots. | 01-architecture |
| NFR-2 | Idempotent submissions; overlapping ingestion of the same article done once | none; IDX metadata works against it | Conflicting | No idempotency (see FR-1). `question-id` in chunk metadata implies chunks are per question, which invites storing the same article twice when two runs ask about it. | Unique `articles(page_id)`; ingestion takes `pg_advisory_xact_lock(page_id)`; the second run waits and then reuses. Chunks are keyed by `(article_id, revision_id, ordinal)`. | 01-architecture, 02-backend |
| NFR-3 | Max 3 searches and 3 fetches per run across all stages, loops, retries, resumes | none | Conflicting | No counter. DGA, QA (if it can search), and the judge loop running "twice" can all trigger work. Per-group fan-out in RA is unbounded. Retries and crash resumes could double-count or over-spend. | One pair of counters on the `runs` row, incremented with a conditional `UPDATE runs SET searches_used = searches_used + 1 WHERE id = $1 AND searches_used < 3 RETURNING searches_used`. Only the search and fetch tools touch the counters; prompts never enforce budget. Tool calls keyed by `(run_id, tool_call_id)` so a replay after crash returns the stored result instead of re-spending. Budget shown in UI via events. | 01-architecture, 02-backend |
| NFR-4 | Failed fetch is visible with a reason; run continues; budget rule explicit | none | Missing | No failure path from WAT. | `fetch_article` returns `status: failed, reason` and emits `article.failed`; the agent sees the failure and may pick another candidate if budget remains; the writer lists it as a gap. Budget rule: see Decisions needed. | 02-backend |

### 2.3 Reliability, security, multi-user, observability, operations, evals

| ID | Covering element(s) | Status | Gap and concrete fix | Owner doc |
|---|---|---|---|---|
| REL-1 | SM | Partial | SM implies state, but not durable storage. Fix: `runs`, `run_events`, budget counters in Postgres; LangGraph `PostgresSaver` for checkpoints (D-04). | 01-architecture |
| REL-2 | none | Missing | Fix: resume from the last checkpoint by `thread_id = run_id`. LangGraph re-runs the interrupted node from its start, so every side-effecting tool must be idempotent by `(run_id, tool_call_id)`; events are written with a unique `(run_id, step_key)` to avoid duplicates. | 01-architecture |
| REL-3 | none | Missing | Fix: per-call timeouts and bounded retries for search, fetch, LLM, embedding, SMTP. A retried fetch is the same fetch for budget purposes (one counter increment per article attempt). | 02-backend |
| REL-4 | NS | Missing | Fix: durable outbox, at-least-once, `notification_id` for client dedupe. | 01-architecture |
| REL-5 | none | Missing | Fix: max wall-clock per run, measured on active time only (time paused in `awaiting_clarification` excluded; see open question). | 01-architecture |
| SEC-1 | none | Out of diagram scope | API keys hashed (argon2 or SHA-256 with server pepper), revocable; SSE also needs the key (cookie or short-lived stream token, because `EventSource` cannot set headers). | 01-architecture |
| SEC-2 | REQ | Missing | Validate question length (e.g. 3 to 2,000 characters), `request_id` format, clarification payload must be one of the offered option ids or a bounded free-text string. | 02-backend |
| SEC-3 | DGA reads article overviews; SUM and J read chunks | Missing (and the design increases exposure) | Every LLM stage that reads Wikipedia text is an injection surface; the user's design has five such stages. Fix: wrap passages in clearly delimited data blocks; tools accept only Wikipedia page ids or titles (never arbitrary URLs), so injected text cannot cause SSRF or exfiltration; budgets and tool availability are enforced in code; the writer cannot call tools. | 01-architecture |
| SEC-4 | none | Out of diagram scope | Secrets from environment or secret store; redact in logs and traces. | 07-deployment |
| SEC-5 | none | Out of diagram scope | Per-key rate limits on submissions and API calls. | 01-architecture |
| MU-1 | IDX (`question-id` on chunks) | Conflicting | Chunks tagged with a question id leak which questions were asked into a shared collection, and tie shared data to private runs. Fix: chunks carry no run or user data; `run_articles` links private runs to shared articles; all run, event, answer queries filter by `user_id`. | 01-architecture |
| MU-2 | none | Missing | Per-user daily run quota and spend cap checked at submission; spend computed from recorded token usage (OBS-2). | 01-architecture |
| OBS-1 | none | Out of diagram scope | Structured JSON logs with `run_id`, `user_id`. | 07-deployment |
| OBS-2 | none | Missing | Per-stage latency, tokens and cost per model, budget used, outcome stored per run. The user's design has many stages, which makes this more important and more expensive to build. | 05-performance |
| OBS-3 | none | Missing | LangGraph traces (LangSmith or OpenTelemetry/Langfuse), operator only. | 07-deployment |
| OPS-1 | none | Out of diagram scope | | 07-deployment |
| OPS-2 | none | Out of diagram scope | | 07-deployment |
| OPS-3 | none | Out of diagram scope | | 07-deployment |
| EVAL-1 | J (indirectly) | Missing | The in-pipeline judge is not an eval suite. Fix: tagged eval cases; per-stage outputs must be structured so they can be scored (see `simplifications.md` section 4, eval-ability). | 06-evals-tests |
| EVAL-2 | J (criteria: groundedness, citations, relevance, gaps) | Partial | The judge's criteria are a good start for release thresholds, but thresholds are not defined. | 06-evals-tests |
| EVAL-3 | J | Needs clarification | The diagram's JUDGE runs inside the product on provider APIs. EVAL-3 / D-18 say eval judging runs on Claude Code subagents. These are two different judges; docs must name them differently ("runtime judge" vs "eval judge panel") to avoid confusion. Not a conflict once named. | 06-evals-tests |

### 2.4 Summary counts

| Status | FR (15) | NFR (4) | Other (21) | Total (40) |
|---|---|---|---|---|
| Covered | 0 | 0 | 0 | 0 |
| Partial | 9 | 0 | 2 | 11 |
| Missing | 5 | 2 | 10 | 17 |
| Conflicting | 0 | 2 | 1 | 3 |
| Out of diagram scope | 1 | 0 | 7 | 8 |
| Needs clarification | 0 | 0 | 1 | 1 |

Note: FR-3 is counted as partial, but it is the gap with the largest product impact, because the problem statement's core behaviour ("look for another article if needed") has no path in the diagram. Out-of-diagram-scope rows are fine for an agent diagram, but no other doc covers them yet.

No requirement is fully covered. That is expected: the diagram is an agent-reasoning sketch, not a system design. The reasoning half (FR-2, FR-3, FR-4, FR-7) is where the design must change; the service half (FR-1, FR-5, FR-6, NFR-1, NFR-2, REL-*) needs to be added around it.

## 3. Component review

Each component is reviewed for inputs, outputs, failure modes, unclear specs, and a fix.

### 3.1 DATA GATHERING AGENT (DGA)

| Aspect | Finding |
|---|---|
| Stated job | Talk to the Wikipedia API, ask the user for clarification, "planning and grounding the fetched data", filter irrelevant articles using overviews before indexing. |
| Inputs | The request. It does not receive the Query Analyser's decomposition, because QA runs later. |
| Outputs | Unspecified. Implicitly: a set of articles handed to indexing via "state update to indexing". |
| Ordering problem | Gathering runs before query analysis. The decomposition into aspects (QA) is the most useful input for choosing searches, but it arrives after the articles are already chosen. For a composite question ("Compare the economies of Norway and Sweden"), DGA must guess the aspects on its own, and QA then decomposes over whatever was fetched. Fix: plan first, then gather. |
| Failure modes | Picks a popular but wrong article (e.g. "Apple" fruit for a company question); spends all 3 fetches up front, leaving nothing for the judge loop (FR-3); asks for clarification and QA asks again; overview filtering silently rejects the only relevant article; prompt injection in overviews (SEC-3). |
| Unclear specs | "Planning and grounding" is not defined. How many searches does it run before indexing? Does it fetch all candidates or only the top one? What does it pass forward? Where do overviews come from (see 3.11)? |
| Fix | Replace with a planning step (decomposition plus first query) and a research loop that holds the search and fetch tools for the whole run, so the same component can be re-entered after the judge. Reserve at least one fetch for adaptive follow-up unless the plan clearly needs three articles up front. |

### 3.2 QUERY USER TOOL (QUT)

| Aspect | Finding |
|---|---|
| Stated job | Ask clarifications; offer choices from a list of filtered articles. |
| Strength | Choices grounded in actual articles are much better than free-text questions. "Did you mean Apple Inc., Apple (fruit), or Apple Records?" is answerable in one click and maps directly to a page id, so the chosen article can be fetched without another search. |
| Inputs / outputs | Unspecified. Needs: question, options (`id`, `label`, `page_id`, one-line description), free-text allowed or not; returns the chosen option id or free text. |
| Failure modes | Called by both DGA and QA, so the user may be asked twice. Over-clarifying (asking when the question is clear from context, e.g. "Apple's 2023 revenue"). Under-clarifying (not asking for one-word queries). User never answers (no timeout). Non-interactive senders cannot answer at all (FR-8). |
| Fix | One clarification point per run, after the first search; non-interactive fallback; timeout; cap of one question per run; implemented as LangGraph `interrupt()` in a dedicated node. See `simplifications.md` section 6. |

### 3.3 Wikipedia API tool (WAT)

| Aspect | Finding |
|---|---|
| Stated job | Check for existing articles in the collection; talk to the Wikipedia API. |
| Strength | Checking the collection before fetching is exactly what FR-12 needs. |
| Unclear specs | One tool or two? Search and fetch have different budgets (NFR-3), so they must be separate operations with separate counters. Which API (MediaWiki Action API, REST, a search provider)? 09-sources decides. |
| Failure modes | 404 (page deleted or renamed), redirects (title differs from requested), rate limiting (HTTP 429, Wikimedia asks for a descriptive User-Agent), timeouts, very large articles (100k+ characters), disambiguation pages fetched as if they were articles. |
| Fix | Split into `search_wikipedia` and `fetch_article`. Follow redirects and store the canonical title. Refuse to fetch disambiguation pages (they contain lists, not facts); return their links as candidates instead. Cap extracted text length per article (e.g. 120k characters) with a visible "truncated" flag. Budget enforced inside these tools only. |

### 3.4 DATA INDEXING IN VECTOR STORE (IDX)

| Aspect | Finding |
|---|---|
| Strengths | Section-first chunking is the right default for Wikipedia: sections are topical units and give a natural citation anchor. Rich metadata (URL, title, section, neighbours) is what citations need. |
| "512" unit | Unspecified: tokens, characters or words. 512 characters is roughly 100 to 130 tokens, which is too small for good embeddings of encyclopaedic prose and multiplies chunk count. 512 tokens is a reasonable maximum. Fix: specify tokens, counted with one fixed tokenizer (for example `tiktoken` `cl100k_base` as a provider-neutral approximation), target 300 to 450 tokens, hard max 512. |
| 50-character overlap | Roughly 10 tokens, often half a sentence and sometimes half a word. It adds little context and can cut a fact across chunks. Fix: overlap by whole sentences, 1 to 2 sentences (about 40 to 80 tokens, about 10 to 15 percent), only when a section is split. No overlap across section boundaries. |
| `next_chunk` / `prev_chunk` | Useful for expanding a hit with its neighbours. Pointers are fragile to maintain; an integer `ordinal` within `(article_id, revision_id)` gives the same thing with a simple query. |
| `question (question-id)` | Wrong for a shared, persistent collection (MU-1, NFR-2, FR-12). An article fetched for one question must be reusable by any run. Fix: remove; use `run_articles`. |
| Missing metadata | `page_id`, `revision_id` (FR-2 asks for it; also gives a stable permalink `?oldid=`), `section_path` (e.g. "History > Founding"), section anchor for URL fragments, `token_count`, `embedding_model` (so a model change can trigger re-embedding). |
| Contextual header | Not mentioned. Prefixing the embedded text with "Article title > Section path" materially improves retrieval for chunks that never repeat the subject's name (e.g. "It was founded in 1976."). Cheap: no LLM call. |
| Small sections | Sections under about 80 tokens (common: "See also", short subsections) should be merged with the next sibling or dropped (reference lists, "External links", "See also" carry no facts). |
| Infoboxes and tables | Not mentioned. Plain-text extraction usually drops infoboxes, which hold the facts users often ask for (founding dates, population, CEO). Fix: if the extraction path allows, render the infobox as one key-value chunk with section "Infobox". Decide in 09-sources. |
| Failure modes | Embedding API failure mid-article (partial article stored); two runs ingesting the same page at once (NFR-2); revision changes between search and fetch. |
| Fix for failures | Write article and all its chunks in one transaction, after embeddings succeed; per-page advisory lock; store the revision actually fetched. |

### 3.5 Vector store (VS)

| Aspect | Finding |
|---|---|
| Decision | pgvector in Postgres (D-04). |
| Gap | Pure vector search misses exact-match needs that are common for encyclopaedic questions: names, years, codes ("Treaty of Westphalia 1648"). |
| Fix | Hybrid retrieval: pgvector cosine plus Postgres full-text (`tsvector`) combined with reciprocal rank fusion. Both are built into the chosen database, so no new dependency. Scope every query to the run's working set (articles in `run_articles`), not the whole shared collection, so evidence is limited to articles the agent chose (FR-2) and evals do not depend on what other users ingested. |

### 3.6 QUERY ANALYSER (QA) and its OUTPUT

| Aspect | Finding |
|---|---|
| Strengths | Decomposing composite questions into aspects is valuable, both for retrieval recall and for making gaps explicit per aspect. Skipping decomposition for simple questions is the right instinct. |
| Placement | After indexing, so it cannot influence what is searched (see 3.1). Its decomposition only steers retrieval over articles already chosen. |
| Clarification duplication | It can call QUT too. Two clarification points per run is one too many. |
| Output shape | `{"group1": ["query1", ...], "group2": ["query1"]}` uses positional keys. Groups have no label, so the summarizer and judge cannot say which aspect is covered. No cap on groups or queries per group, so fan-out (and RA and SUM calls) is unbounded. |
| Fix | Move decomposition to the start of the run. Shape: `{"sub_questions": [{"id": "sq1", "text": "...", "queries": ["..."]}]}`, max 3 sub-questions and max 2 queries each. Simple questions produce one sub-question with one query. |

### 3.7 RETRIEVAL AGENT (RA) with LLM re-rank

| Aspect | Finding |
|---|---|
| Stated job | Semantic retrieval per query per group, LLM re-rank on a low-tier model. |
| Scale check | NFR-3 limits a run to 3 fetched articles (plus reused ones). A typical Wikipedia article yields roughly 15 to 60 chunks at 400 tokens, so the run's working set is about 50 to 200 chunks. At this size, top-k hybrid retrieval already has high recall; an LLM re-rank adds one call per query for a small gain. |
| Cost check | With 3 groups x 2 queries and 20 candidates of 400 tokens, re-ranking sends about 6 x 8k = 48k input tokens per pass, more on each judge loop. Cheap per token on a small model, but it adds latency on the critical path and more moving parts to evaluate. |
| "Agent" | It is described as an agent but has no decisions to make beyond ranking. A function is enough. |
| Failure modes | Re-ranker drops the only chunk containing the answer; re-ranker is itself injectable (it reads chunk text, SEC-3); per-query results duplicated across groups. |
| Fix | v1: deterministic hybrid retrieval, top-k 6 to 8 per query, dedupe by chunk id, neighbour expansion by `ordinal` for the top hits. Make re-ranking a switchable step that eval results must justify (see `simplifications.md`). |

### 3.8 SUMMARIZER (SUM)

| Aspect | Finding |
|---|---|
| Stated job | Summarize each query group into paragraphs, then one final response with an overall summary. |
| Problem | Two levels of summarization (per group, then overall) is where citation drift happens: the final pass sees summaries, not sources, so it can attach a citation to a claim that the cited chunk never made, or merge two claims and keep only one citation. |
| LLM calls | One per group plus one final: 2 to 4 per pass, repeated on each judge loop. |
| Output shape | The sample JSON is inconsistent: `group1` maps queries to a single chunk, `group2` is a list of strings, and `summary` uses `[[annotation]]` with no defined mapping from annotation to chunk to URL. |
| Fix | One writer call that sees the deduplicated evidence passages directly and emits structured claims with chunk-id citations (see 3.10). Per-aspect structure is kept by organizing the answer by sub-question. |

### 3.9 JUDGE (J)

| Aspect | Finding |
|---|---|
| Strengths | A groundedness check before delivery is valuable, and "respond with warnings about unverified data" when it cannot be established is exactly the FR-4 gap behaviour. Criteria (groundedness, citations, relevance, gaps) are the right ones. |
| Loop target | Back to QA, which cannot fetch (FR-3 gap). |
| Loop count | "Loops twice" means up to three full reasoning passes. With the user's stages that is up to about 3 x (QA + RA re-ranks + SUM) LLM calls, and if loops could search, they would collide with NFR-3. |
| Undefined | What "groundedness established" means as a decision rule; output schema; what the judge sends back ("send QUERY" is a free-text query?); whether it sees full chunks or summaries. |
| Failure modes | Judge and writer share a model family and the same blind spots (self-preference bias); judge flags correct claims (false negative) causing wasted loops; judge passes fabricated citations (it is an LLM, it can miss them). |
| Fix | Deterministic citation validator first (catches fabricated or unresolvable citations for free). Then an LLM judge with a fixed schema: per-claim `supported / partial / unsupported`, per-sub-question `covered / missing`, `suggested_queries`. Loop at most once. The loop target is the research step, with search and fetch allowed only within remaining budget. If budget is exhausted, the loop only rewrites (drop or flag unsupported claims) without new tools. |

### 3.10 Citation JSON shape

The proposed shape cannot be validated as written. Recommended writer output, validated in code:

```json
{
  "interpretation": "Apple Inc., the technology company",
  "assumptions": ["You meant the company, not the fruit."],
  "sections": [
    {
      "sub_question_id": "sq1",
      "heading": "Founding",
      "claims": [
        {"text": "Apple was founded in April 1976 by Steve Jobs, Steve Wozniak and Ronald Wayne.",
         "citations": ["chk_8f21"], "material": true}
      ]
    }
  ],
  "gaps": [
    {"sub_question_id": "sq2", "kind": "fetch_failed", "detail": "Article 'Apple Park' could not be fetched (HTTP 503)."}
  ],
  "other_interpretations": [{"label": "Apple (fruit)", "page_id": 18978754}]
}
```

The validator resolves each chunk id to `{title, url: "https://en.wikipedia.org/w/index.php?oldid=<revision_id>#<section_anchor>", section_path}` and renders numbered footnotes. Rules are listed in `simplifications.md` section 5.6.

### 3.11 Overview filtering source

The idea (filter irrelevant articles before spending fetch budget) is one of the best parts of the design. The open issue is where overviews come from. If an overview requires downloading the article, it costs a fetch and saves nothing.

Fix: obtain intros from the search call itself. The MediaWiki Action API can run search as a generator and attach properties to every result in one HTTP request, for example `action=query&generator=search&gsrsearch=<q>&gsrlimit=5&prop=extracts|pageprops|info&exintro=1&explaintext=1&exlimit=5&ppprop=disambiguation`. That single call returns titles, page ids, latest revision ids, intro text and the disambiguation flag, so it counts as one search and zero fetches. The exact parameters and limits must be confirmed in 09-sources ([MediaWiki API:Search](https://www.mediawiki.org/wiki/API:Search), [Extension:TextExtracts](https://www.mediawiki.org/wiki/Extension:TextExtracts), [Extension:Disambiguator](https://www.mediawiki.org/wiki/Extension:Disambiguator)). If 09-sources picks a search provider that does not return intros, overview filtering must be re-designed.

### 3.12 STATE MANAGEMENT (SM)

| Aspect | Finding |
|---|---|
| Strength | Named per-request states early in the design. |
| Gaps | States listed ("Gathering data, Indexing, Retrieving, verifying response") miss `queued`, `awaiting_clarification`, terminal states (`completed`, `completed_with_gaps`, `failed`, `cancelled`) and their transitions. No durability. No relation to LangGraph checkpoints. |
| Fix | Two layers: a coarse run state machine in the `runs` table (what users and the scheduler see), and LangGraph checkpoints (what resumes the agent). Phase changes are emitted as events. Architecture doc owns the final list (FRD section 5). |

### 3.13 NOTIFICATION SERVICE (NS)

| Aspect | Finding |
|---|---|
| Gap | "Notified on state changes" conflates live progress with completion notification, and has no delivery status (FR-6), channel (FR-9, FR-10) or durability (REL-4). |
| Fix | Live progress: SSE from `run_events`. Completion: outbox row created in the same transaction as the terminal state, delivered by a worker, status visible in UI. |

### 3.14 Request and Response boxes

The Response box has no error path: there is no failed or cancelled outcome, and no "completed with gaps" outcome. Add terminal states and make sure the final answer, error, and gaps all appear as events (FR-5).

## 4. What the design does well

1. **Separating ingestion from reasoning.** Storing passages in a shared, persistent collection and retrieving from it is what FR-2 and FR-12 require, and it makes repeated questions cheaper over time.
2. **Overview filtering before fetching.** Filtering on intros saves scarce fetch budget (NFR-3). With intros taken from the search response, it costs nothing extra.
3. **Clarification choices drawn from real articles.** Grounded options are easy to answer and map directly to page ids.
4. **Section-aware chunking with rich metadata.** Sections are the right unit for both retrieval and citation anchors.
5. **Query decomposition for composite questions, skipped for simple ones.** Good for recall and for reporting gaps per aspect.
6. **A judge focused on groundedness, citations and gaps, with "answer with warnings" instead of failing.** This is the right product behaviour for FR-4.
7. **Cost awareness.** Using a small model for a high-volume step shows the right instinct; it should be applied per stage (FR-15).
8. **Explicit state names.** A good starting point for FR-5 and FR-11.

## 5. Conflicts with decisions already made

These do not re-open decisions; they flag where the decision and the design, or two requirements, pull against each other.

| # | Items | Conflict | Suggested resolution |
|---|---|---|---|
| C-1 | D-07, NFR-1 | With global cap 2 and per-user cap 2, one user can occupy the whole service. Strict FIFO then makes everyone else wait behind that user's queued runs too, unless the scheduler skips runs of users already at their per-user cap. | Scheduler picks the oldest queued run whose user is under the per-user cap ("next eligible FIFO"). Consider per-user cap 1 while global cap is 2 (see Decisions needed). |
| C-2 | D-11, REL-5 | If wall-clock timeout counts paused time, every paused run times out. | Measure REL-5 on active time only; clarification has its own timeout. |
| C-3 | D-14, REL-2, NFR-3 | LangGraph re-runs an interrupted or crashed node from its start (per the [interrupts docs](https://docs.langchain.com/oss/python/langgraph/interrupts)). A tool that incremented a counter and then crashed would spend budget twice on resume. | Tool idempotency table keyed by `(run_id, tool_call_id)`; budget increment and result stored in the same transaction. |
| C-4 | D-18, EVAL-3, diagram JUDGE | Two judges with one name. | Call the in-product one "runtime judge" (provider API, part of every run) and the eval one "eval judge panel" (Claude Code subagents, offline). |
| C-5 | D-13, chunk `question-id` | Shared collection vs per-question tags. | Remove `question-id` (MU-1). |
| C-6 | FR-12, FR-2 | If retrieval searched the whole shared collection, a run could cite articles it never chose, and results would depend on other users' activity. | Retrieval scoped to the run's working set; reuse is an explicit, visible agent choice (`fetch_article` on an article already stored returns `reused`). |

## Open questions

1. Should a failed fetch consume one of the three fetch slots (NFR-4, FRD open question)? Recommendation in Decisions needed below.
2. What is the freshness window for reusing a stored article (FR-12)? A stale revision is acceptable for most encyclopaedic facts, but not for "current CEO" style questions.
3. Does the clarification timeout auto-assume or cancel (FR-7)?
4. Is the measured wall-clock limit (REL-5) on active time only?
5. Which extraction path (TextExtracts plain text vs Parse API HTML) will 09-sources pick, and does it preserve infobox facts?
6. Does the chosen search provider return intro text and disambiguation flags in the search response? If not, overview filtering needs a different source.

## Decisions needed

1. **Does a failed fetch count toward the 3-fetch budget?**
   Options: (a) Every fetch attempt counts, including failures; internal retries for the same article do not count again. (b) Failures never count. (c) Only failures caused by the page itself (404, disambiguation, too large) count; transient errors (timeouts, 5xx after retries) do not.
   Recommendation: (a). It is the simplest rule, it is provably bounded under NFR-3, it cannot be gamed by a misbehaving source, and the run still continues with other evidence (NFR-4).

2. **Where does the judge loop return to?**
   Options: (a) The research step that holds search and fetch tools (within remaining budget). (b) The retrieval step only, as in the diagram. (c) No loop; judge only annotates.
   Recommendation: (a). It is the only option that satisfies FR-3.

3. **How many judge-driven revision loops are allowed?**
   Options: (a) 0 (annotate only). (b) 1. (c) 2, as in the diagram.
   Recommendation: (b). One loop captures most of the benefit; the second loop rarely has budget left and adds 10 to 25 seconds.

4. **What unit and size does chunking use?**
   Options: (a) Tokens: target 300 to 450, max 512, 1 to 2 sentence overlap within a section. (b) Characters: 512 max with 50-character overlap, as in the diagram. (c) Whole sections, no splitting.
   Recommendation: (a).

5. **Is LLM re-ranking in v1?**
   Options: (a) No; hybrid vector plus full-text retrieval with RRF; re-rank added later only if evals show a recall gap. (b) Yes, on a small model, as in the diagram. (c) A local cross-encoder re-ranker.
   Recommendation: (a). The run's working set is small (about 50 to 200 chunks), so re-ranking buys little and costs a call per query.

6. **Should the per-user cap stay at 2 while the global cap is 2 (C-1)?**
   Options: (a) Keep per-user 2 and global 2 with "next eligible FIFO" scheduling. (b) Per-user 1, global 2, so two users can always run at once. (c) Raise the global default (e.g. 4) and keep per-user 2.
   Recommendation: (c) if the server and LLM budget allow, otherwise (b). Option (a) lets one user block everyone, which is a poor first impression for a live service.
