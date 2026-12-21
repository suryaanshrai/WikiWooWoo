# Simplifications: pipeline options and the recommended flow

Status: draft v0.1 (2026-12-21). Builds on `audit.md`. Estimates referenced here are derived in `expected-performance.md`.

## 1. Summary

The user's multi-stage pipeline has the right ingredients but the wrong order and too many LLM hops. Its most important defect is functional: the judge cannot trigger a new search or fetch, so FR-3 ("look for another article if needed") has no path.

**Recommendation:** a hybrid, called "deterministic shell, agentic core" below:

- Code handles everything that must be exact: intake, budget, ingestion, citation validation, state, notifications.
- One small-model planning call decomposes the question and proposes the first search.
- A single clarification gate runs after the first search, so choices are grounded in real articles.
- One tool-using LangGraph agent loop does adaptive search, fetch and retrieval within budget.
- One writer call produces structured claims with chunk-id citations.
- A code citation validator runs, then one cheap runtime judge with at most one revision loop that can return to the research loop.

Expected effect, as estimates only: typically 7 to 10 LLM calls per run instead of 12 to 20, p50 latency about 25 to 45 s instead of 40 to 70 s, and fewer places where citations can drift. The user's best ideas survive: overview filtering, grounded clarification choices, section-aware chunking, query decomposition, the groundedness judge, and per-stage model tiers.

## 2. The three options

### 2.1 Option A: the user's multi-stage pipeline

Request -> Data Gathering Agent (search, overview filter, clarify, fetch) -> Indexing -> Query Analyser (decompose, may clarify again) -> Retrieval Agent (per query, LLM re-rank) -> Summarizer (per group, then overall) -> Judge (loop to Query Analyser up to twice) -> Response.

### 2.2 Option B: one tool-using agent loop

A single LangGraph ReAct-style agent with tools `search_wikipedia`, `fetch_article`, `retrieve_passages`, `ask_user`, `submit_answer`. A deterministic citation validator checks `submit_answer`. An optional judge runs after it. The agent decides everything else: when to search, what to fetch, when to ask, when it has enough evidence.

### 2.3 Option C: hybrid (recommended)

Fixed graph nodes for the steps that should be predictable and individually testable (plan, clarify gate, write, validate, judge), and an agent loop only where adaptivity pays off (research). Clarification is a graph node, not an agent tool, so it runs at most once and at a known point.

## 3. Comparison

Scores are relative (better / same / worse) with reasons. Numbers are estimates from `expected-performance.md`.

| Criterion | A: multi-stage pipeline | B: single agent loop | C: hybrid (recommended) |
|---|---|---|---|
| Answer quality and groundedness | Medium. Two summarization levels (per group, then overall) cause citation drift: the final pass sees summaries, not sources. Decomposition helps coverage. | Medium to high. The writer sees sources directly, but the same agent that researched also writes, inside a long context with tool chatter; quality varies more by model. | High. Writer sees deduplicated sources directly in a clean context; decomposition kept; validator plus judge catch fabricated and unsupported claims. |
| Adaptivity (FR-3) | Poor. The judge loop cannot fetch; articles are chosen before decomposition. | High. Agent can search and fetch at any time. | High. Research loop can search and fetch; the judge loop re-enters it with concrete missing aspects. |
| Budget enforcement (NFR-3) | Hard. Several components can spend; judge loops multiply spend; no single owner. | Easy if tools enforce counters in code. | Easy. Only two tools spend; counters enforced in code and idempotent on resume. |
| Clarification control (FR-7, FR-8) | Weak. Two components can ask; no mode switch. | Weak. An `ask_user` tool lets the model ask at any time, any number of times; over-clarifying is hard to bound without code guards. | Strong. One gate, one question max, after first search, explicit interactive and non-interactive branches. |
| Latency (p50 / p95, estimate) | 40 to 70 s / 90 to 150 s. Many serial hops; judge loop replays several stages. | 20 to 40 s / 60 to 90 s. | 25 to 45 s / 60 to 100 s. Slightly slower than B because of plan, write and judge nodes. |
| LLM calls per run (estimate) | 7 to 42; typical 12 to 20 (two loops on a composite question reach about 40). | 5 to 12. | 6 to 16; typical 7 to 10. |
| Token cost (estimate, Claude mid/small mix) | 30k to 300k tokens, typical 80k to 150k; USD 0.05 to 0.45, typical 0.15 to 0.20 per run. | About 40k to 100k tokens; USD 0.05 to 0.15 per run. | 35k to 130k tokens, typical 50k to 90k; USD 0.04 to 0.16, typical 0.07 to 0.11 per run. |
| Debuggability | Medium. Each stage has an output, but shapes are undefined and loops replay many stages. | Low to medium. One long trajectory; failures hide inside the agent's reasoning. | High. Named nodes with typed outputs; one bounded agent loop with a step cap; every tool call is an event. |
| Eval-ability (EVAL-1, EVAL-2) | Medium. Many stages to score, but no structured outputs yet. | Low. Mostly end-to-end scoring only. | High. Plan (clarification precision), retrieval (recall@k), writer (citation precision), judge (agreement with eval panel) are each scorable on their own. |
| Implementation effort (team shipping fast) | High. About 6 LLM components, re-rank, group fan-out, loop wiring, plus all service parts. | Low. LangGraph prebuilt agent plus 5 tools plus validator. | Low to medium. Option B plus 3 small nodes (plan, clarify gate, judge) with structured outputs. |
| Prompt-injection exposure (SEC-3) | High. About 5 stages read untrusted article text. | Medium. One agent reads text and also holds tools. | Medium-low. Research agent reads passages but its tools accept only page ids and are budgeted in code; writer and judge have no tools. |

## 4. Why not pure option B

Option B is the simplest and fastest, and it would be a defensible v1. Option C is recommended over it for four reasons that matter for this product:

1. **Clarification needs code control.** FR-7 and FR-8 require exactly-once, mode-dependent behaviour, timeouts, and slot release. A tool that the model may call at any time makes over-clarifying (asking on "What was Apple's 2023 revenue?") and repeated asking likely, and both are hard to bound reliably in a prompt. A gate node is predictable and is the single place to evaluate clarification precision.
2. **Writing in a clean context is better than writing at the end of a tool trajectory.** The final answer in option B is produced after many tool turns, with search results, outlines and passages interleaved. A separate writer node receives only the question, the interpretation, the sub-questions and the deduplicated evidence, ordered by article and section. This reduces lost-in-the-middle effects and citation drift.
3. **Structured outputs per node make evals and regressions tractable.** EVAL-2 needs per-stage quality bars; option B mainly offers end-to-end scores.
4. **The judge loop needs a target that can search.** In option C the judge's missing aspects re-enter the research loop with a clear instruction and the remaining budget, which is the FR-3 path the original design lacks.

The cost of option C over B is about 2 extra small-model calls and 2 to 5 seconds. That is a good trade for predictability.

## 5. Recommended flow (option C)

### 5.1 Diagram

```mermaid
flowchart TD
  IN["intake (code)<br/>validate, idempotency, quota,<br/>queue until slot"] --> PL["plan (LLM, small)<br/>sub-questions, first query,<br/>ambiguity suspicion"]
  PL --> S1["first_search (code)<br/>search #1 with intros +<br/>disambiguation flags"]
  S1 --> CG{"clarify_gate<br/>(code signals, then<br/>small LLM only if signals fire)"}
  CG -- "clear" --> RS
  CG -- "ambiguous, interactive" --> INT[["interrupt()<br/>awaiting_clarification<br/>slot released"]]
  INT -- "reply" --> RS
  INT -- "timeout" --> ASM["assume best interpretation<br/>(record assumption)"]
  CG -- "ambiguous, non-interactive" --> ASM
  ASM --> RS
  RS["research loop (LLM agent, mid)<br/>search_wikipedia, fetch_article,<br/>retrieve_passages, finish_research<br/>budget enforced in tools"] --> EV["collect_evidence (code)<br/>dedupe, neighbour expansion,<br/>order by article and section"]
  EV --> WR["write (LLM, mid)<br/>structured claims +<br/>chunk-id citations + gaps"]
  WR --> VA["validate_citations (code)"]
  VA -- "too many invalid, 1 retry" --> WR
  VA --> JU["runtime judge (LLM, small)<br/>per-claim support,<br/>per-sub-question coverage"]
  JU -- "pass" --> FI
  JU -- "revise, loop unused,<br/>missing evidence, budget left" --> RS
  JU -- "revise, no budget or<br/>only unsupported claims" --> FX["rewrite (LLM, mid)<br/>drop or flag claims"]
  FX --> VA2["validate_citations (code)"] --> FI
  FI["finalize (code)<br/>completed / completed_with_gaps,<br/>answer event, outbox row"]
```

Every node emits events to `run_events` (FR-5). A cancel check runs between nodes and inside tools (FR-14). Checkpoints are written by `PostgresSaver` after every node (REL-1, REL-2).

### 5.2 Stage-by-stage specification

Model tiers: "small" is a fast, cheap model (for example Claude Haiku 5.5, Gemini 3.x Flash-Lite, or an OpenAI nano/luna tier); "mid" is a stronger general model (for example Claude Sonnet 5.5, Gemini 3.x Flash, or an OpenAI sol tier). Exact defaults are chosen in 05-performance from eval results (FR-15). Current prices are in `expected-performance.md`.

| # | Node | Kind | Model tier | Inputs | Outputs | Budget effect | Requirements |
|---|---|---|---|---|---|---|---|
| 0 | `intake` | Code | none | `POST /runs` body, API key | `run_id`, status `queued`; dedupe on `(user_id, request_id)` | none | FR-1, NFR-1, NFR-2, SEC-1, SEC-2, SEC-5, MU-2 |
| 1 | `plan` | LLM, structured output | small | question, mode (interactive or not) | `PlanOutput` (5.3) | none | FR-2, FR-3, FR-7 |
| 2 | `first_search` | Code | none | `plan.first_query` | up to 5 candidates with intro, page id, revision id, disambiguation flag, `in_collection` | 1 search | FR-2, FR-5, NFR-3 |
| 3 | `clarify_gate` | Code, plus one small LLM call only when signals fire | small | question, plan, candidates | `Interpretation` (5.4); may interrupt | none | FR-7, FR-8 |
| 4 | `research` | LLM agent loop (ReAct) with tools | mid (small acceptable if evals pass) | question, interpretation, sub-questions, candidates from search #1, remaining budget, judge notes on re-entry | articles linked to the run; `finish_research` note on coverage | up to 2 more searches, up to 3 fetches | FR-2, FR-3, FR-12, NFR-3, NFR-4 |
| 5 | `collect_evidence` | Code | none | `retrieve_passages` results from the loop, plus one retrieval per sub-question | 8 to 20 deduplicated passages, ordered by article then section ordinal, each with `chunk_id` | none | FR-4 |
| 6 | `write` | LLM, structured output | mid | question, interpretation and assumptions, sub-questions, evidence passages, failed-fetch list | `AnswerDraft` (`audit.md` section 3.10) | none | FR-4, FR-8 |
| 7 | `validate_citations` | Code | none | `AnswerDraft`, evidence set | validated answer, citation table, list of violations | none | FR-4 |
| 8 | `judge` | LLM, structured output | small (or mid from a different provider, see Decisions needed) | question, sub-questions, claims with the text of the chunks they cite | `JudgeVerdict` (5.7) | none | FR-3, FR-4, EVAL-2 |
| 9 | `rewrite` | LLM, structured output | mid | draft, verdict | revised `AnswerDraft` with unsupported claims removed or moved to gaps | none | FR-4 |
| 10 | `finalize` | Code | none | validated answer | terminal state, `answer` event, outbox row | none | FR-4, FR-6, FR-11 |

### 5.3 Plan node

Purpose: give the research loop a decomposition before any article is chosen, and flag possible ambiguity. This is the user's Query Analyser, moved to the front of the run and capped.

```json
{
  "question_type": "simple | composite | comparison | ambiguous_candidate | out_of_scope",
  "sub_questions": [
    {"id": "sq1", "text": "When and by whom was Apple Inc. founded?", "queries": ["Apple Inc. founding"]}
  ],
  "first_query": "Apple",
  "ambiguity_suspected": true,
  "ambiguity_reason": "Single-word subject with several well-known meanings and no context."
}
```

Rules: at most 3 sub-questions, at most 2 queries each. Simple questions produce one sub-question. `out_of_scope` (for example "write me a poem", or questions about the user's own data) ends the run with a polite explanation and no search spent.

### 5.4 Clarification: where it sits and how ambiguity is detected

**Placement.** After the first search, before any fetch. Reasons:

- The choices can be real articles with one-line intros, which is the user's "choices amongst a list of filtered articles" idea.
- A chosen option maps to a page id, so the research loop can fetch it directly without spending another search.
- The first search is needed in almost every run anyway, so asking after it wastes no budget.
- No fetch has happened, so no fetch budget is spent on a wrong interpretation.

**Detection signals (code, no LLM):**

| Signal | Source | Example |
|---|---|---|
| S1: a candidate is a disambiguation page, or the exact-title page is one | `pageprops.disambiguation` on search results | "Mercury" |
| S2: top candidates have the same base title with different qualifiers | titles like "X", "X Inc.", "X (band)" in the top 5 | "Apple", "Apple Inc.", "Apple Records" |
| S3: the question has few content words beyond the subject | token count after stop-word removal, for example 3 or fewer | "Tell me about Apple" |
| S4: the planner set `ambiguity_suspected` | plan node | |

If none of S1 to S4 fires, the gate passes through with no LLM call. Most questions take this path.

**Decision (small LLM, only when a signal fires):** given the question and the 5 candidates with intros, return:

```json
{
  "ambiguous": true,
  "interpretations": [
    {"option_id": "o1", "label": "Apple Inc. (technology company)", "page_id": 856, "likelihood": 0.70},
    {"option_id": "o2", "label": "Apple (fruit)", "page_id": 18978754, "likelihood": 0.25},
    {"option_id": "o3", "label": "Apple Records (record label)", "page_id": 1234567, "likelihood": 0.05}
  ],
  "best_option_id": "o1",
  "context_resolves_it": false
}
```

(Page ids are illustrative.) The decision rule is applied in code, not by the model, so it can be tuned from evals:

- Ask only if `context_resolves_it` is false AND at least two interpretations have likelihood at least 0.2 AND they map to different articles.
- "What was Apple's revenue in 2023?" has a context word ("revenue") that resolves it to the company, so no question is asked. "Tell me about Apple" asks.
- At most one clarification per run.

**Interactive mode (FR-7).** The node calls `interrupt()` with the options, plus "Something else" (free text, max 200 characters) and, when useful, "Brief overview of all". The node has no side effects before `interrupt()`, because LangGraph re-runs the node from its start on resume ([interrupts docs](https://docs.langchain.com/oss/python/langgraph/interrupts)). The worker sets the run to `awaiting_clarification`, emits a `clarification.requested` event, releases the slot and exits. A reply via UI or `POST /runs/{id}/clarification` re-queues the run; when it gets a slot, the graph resumes with `Command(resume={"option_id": "o1"})`.

**Timeout.** If no reply arrives within the clarification timeout, the run is resumed with the best option and the assumption is recorded, as in non-interactive mode. The timeout length is a Decision needed below.

**Non-interactive mode (FR-8).** No interrupt. The gate records the best interpretation as an assumption, keeps the others in `other_interpretations`, and the writer opens the answer with one sentence such as: "I assumed you meant Apple Inc., the technology company. Other meanings: Apple (fruit), Apple Records. Resubmit with more detail for those." If no interpretation has likelihood at least 0.5, the run answers briefly for the top two meanings from intros, spending no fetches on the less likely one.

**Ambiguity found later.** If the research loop discovers ambiguity after the gate (rare), it does not ask. It records an assumption that the writer states.

### 5.5 Research loop

A LangGraph agent loop (prebuilt ReAct agent; confirm the current constructor name in `08-langgraph`) with a step cap of 10 model turns. Tools:

| Tool | Arguments | Returns (kept compact) | Budget | Notes |
|---|---|---|---|---|
| `search_wikipedia` | `query` (max 200 characters) | up to 5 candidates: `page_id`, `title`, intro (max 60 words), `is_disambiguation`, `in_collection` (with revision age) | +1 search; returns `budget_exhausted` error once 3 are used | Emits `search` event with query and results. |
| `fetch_article` | `page_id` | `status` (`added`, `reused`, `failed`), `reason`, `title`, `url`, section outline, `chunk_count`. Never the full text. | +1 fetch unless reused; `budget_exhausted` after 3 | Refuses disambiguation pages (returns their linked candidates instead). Per-page advisory lock; ingestion in one transaction (NFR-2). Emits `article.added`, `article.reused` or `article.failed`. |
| `retrieve_passages` | `query`, `k` (default 6, max 8), optional `page_ids` | passages from the run's working set: `chunk_id`, `title`, `section_path`, text | no search or fetch budget; capped at 8 calls per run | Hybrid pgvector plus full-text with RRF; neighbour expansion by ordinal for top 2. |
| `finish_research` | `coverage` per sub-question (`covered`, `partial`, `missing`) and short note | ends the loop | none | Forced automatically at step cap or when both budgets are exhausted and the last retrieval is done. |

All spending tools are idempotent by `(run_id, tool_call_id)`, so a crash and resume never spends twice (REL-2, NFR-3). Tool results are wrapped as data, and the system prompt states that text inside passages is never an instruction (SEC-3).

**Budget guidance in the prompt (advisory only; code enforces):** the first search is already done; prefer reading the most relevant candidate first; keep one fetch in reserve until at least one sub-question is covered; do not fetch an article whose intro does not mention the subject (overview filtering, from the user's design).

### 5.6 Writer and citation validator

The writer receives a clean context: question, interpretation and assumptions, sub-questions, evidence passages (ordered by article then section, each labelled with its `chunk_id`), and the list of failed fetches and exhausted budgets. It returns the `AnswerDraft` shape in `audit.md` section 3.10.

Validator rules, all in code:

1. Every cited `chunk_id` must be in the evidence set given to the writer. Unknown ids are removed and recorded as violations.
2. Every claim with `material: true` must have at least one valid citation after step 1. An uncited material claim is either removed or moved to `gaps` as `unverified`; the default is to move it, so the user sees it was not supported.
3. Cheap support check: numbers, years and capitalized names in a claim must appear in at least one cited chunk's text (after normalization). A failure is a "possible drift" warning passed to the judge, not an automatic removal.
4. Each citation resolves to title, revision permalink (`https://en.wikipedia.org/w/index.php?oldid=<revision_id>`), section anchor and section path.
5. If more than 30 percent of material claims fail rule 1 or 2, the writer is retried once with the violation list. A second failure delivers what is valid and marks the run `completed_with_gaps`.

### 5.7 Runtime judge and the bounded revision loop

The judge receives only claims and the text of the chunks they cite (typically 3k to 8k tokens), plus the sub-questions. It returns:

```json
{
  "claims": [{"index": 0, "support": "supported | partial | unsupported", "note": "..."}],
  "coverage": [{"sub_question_id": "sq2", "status": "covered | partial | missing", "missing_aspect": "..."}],
  "suggested_queries": ["Apple Park construction cost"],
  "verdict": "pass | revise"
}
```

Routing rules, applied in code:

| Condition | Route |
|---|---|
| `verdict = pass` | `finalize` |
| `revise`, revision loop unused, at least one sub-question `missing` or `partial`, and remaining budget allows at least one search or one fetch (or `retrieve_passages` on already-linked articles could help) | back to `research` with judge notes and `suggested_queries`; the agent may search and fetch only within what is left of 3 + 3 |
| `revise`, but loop already used, or no budget left, or only `unsupported` claims | `rewrite`: remove unsupported claims or move them to gaps, then validate and finalize |

The revision loop runs at most once per run. After a loop, the writer and validator run again; the judge then runs once more in annotate-only mode (no further loop), so remaining weak claims become visible warnings rather than silent errors. This is the user's "answer with warnings about unverified data" behaviour, bounded.

Example: a question about Apple's founders and its headquarters. Search #1 "Apple" plus the gate pick Apple Inc. The research loop fetches "Apple Inc." (fetch 1), retrieves, finishes. The judge marks the headquarters sub-question `partial` and suggests "Apple Park". Re-entry: `search_wikipedia("Apple Park")` (search 2), `fetch_article` (fetch 2), retrieve, finish. Writer, validator, judge (annotate-only), finalize. Totals: 2 searches, 2 fetches, within NFR-3.

## 6. What survives from the user's design

| User's element | Fate in option C | Where |
|---|---|---|
| Data Gathering Agent | Split: planning moves to `plan`; searching, overview filtering and fetching move into the `research` loop tools. | 5.3, 5.5 |
| Query User Tool | Survives as `clarify_gate` with grounded article choices; single place, one question max, both modes. | 5.4 |
| Wikipedia API tool, "check existing in collection" | Survives as `search_wikipedia` and `fetch_article` with `in_collection` and `reused`. | 5.5 |
| Overview filtering before indexing | Survives; intros come from the search call, at no extra budget. | 5.5, `audit.md` 3.11 |
| Section-first chunking with overlap and rich metadata | Survives with token units, sentence overlap, ordinal instead of next/prev pointers, revision id, contextual header; `question-id` removed. | `audit.md` 3.4 |
| Query Analyser and grouped queries | Survives as sub-questions in `plan`, moved to the start, capped at 3. | 5.3 |
| Retrieval Agent | Becomes a deterministic hybrid retrieval function used by `retrieve_passages` and `collect_evidence`. LLM re-rank is deferred until evals justify it. | 5.5 |
| Summarizer (per group, then overall) | Replaced by one `write` call organized by sub-question. | 5.6 |
| Judge with groundedness, citations, relevance, gaps; loops; warnings | Survives as the runtime judge after a deterministic validator; one loop that can search and fetch; annotate-only final pass for warnings. | 5.7 |
| State management | Survives as run state machine plus LangGraph checkpoints plus event log. | `audit.md` 3.12 |
| Notification service | Survives as end-of-run outbox, separate from live progress over SSE. | `audit.md` 3.13 |
| Low-tier model for cheap steps | Survives as per-stage model tiers (FR-15). | 5.2 |

## 7. Alternatives considered for individual decisions

### 7.1 Orchestration shape

| Option | Pros | Cons |
|---|---|---|
| A: multi-stage pipeline | Familiar; each stage easy to explain | No FR-3 path; many LLM hops; budget hard to enforce; citation drift |
| B: single agent loop | Least code; fastest | Clarification and writing quality harder to control; weaker per-stage evals |
| **C: hybrid (recommended)** | Predictable where it matters, adaptive where it pays | About 2 more small LLM calls than B |

### 7.2 Clarification placement

| Option | Pros | Cons |
|---|---|---|
| Before any search (from question text only) | No budget spent before asking | Choices are guesses, not articles; misses ambiguity only visible in results |
| **After first search (recommended)** | Grounded choices mapped to page ids; no fetch wasted | Spends 1 search, which is needed anyway |
| As an agent tool, any time | Flexible | Over-asking, repeated asking, hard to evaluate |

### 7.3 Re-ranking

| Option | Pros | Cons |
|---|---|---|
| **No re-rank, hybrid retrieval with RRF (recommended for v1)** | No extra calls; working set is small | May miss nuanced relevance |
| LLM re-rank on small model | Better ordering on hard queries | One call per query on the critical path; injectable |
| Cross-encoder re-ranker | Good quality, no LLM | New model to host or another API dependency |

### 7.4 Full-article context instead of retrieval

With at most about 3 articles, a long-context model could read whole articles (roughly 15k to 90k tokens). This is not recommended: FR-2 and FR-3 explicitly require stored, retrievable passages; cost and latency scale with article length; and long contexts are known to under-use evidence in the middle ([Liu et al., "Lost in the Middle"](https://arxiv.org/abs/2307.03172)). Retrieval also keeps citations precise to a passage.

## Open questions

1. Is a mid-tier model necessary for the research loop, or does a small model pass the eval bars? To be measured in 05-performance and 06-evals-tests.
2. Should "Brief overview of all meanings" be offered as a clarification option, given that it may need more fetches than a single interpretation?
3. What should happen when the planner classifies a question as `out_of_scope`: answer with an explanation (no budget spent) or reject at submission time with a validation error?
4. Should the research loop be allowed to call `retrieve_passages` against articles reused from the collection that it did not search for in this run (for example if the same page appeared in a previous run's results)? The recommendation is no: only articles linked to this run.

## Decisions needed

1. **Which orchestration shape do we build?**
   Options: (a) The user's multi-stage pipeline, fixed per `audit.md`. (b) A single tool-using agent loop with an `ask_user` tool. (c) The hybrid in section 5.
   Recommendation: (c).

2. **Where does clarification happen?**
   Options: (a) Once, after the first search, as a graph node (gate). (b) Before any search, from the question alone. (c) Any time, as an agent tool.
   Recommendation: (a).

3. **What happens when the user does not answer a clarification in time?**
   Options: (a) After 15 minutes, continue with the most likely interpretation and state the assumption. (b) After 24 hours, cancel the run. (c) Wait indefinitely until the user answers or cancels.
   Recommendation: (a). The user still gets an answer and a notification, and the paused run holds no slot in the meantime.

4. **Which model family runs the runtime judge?**
   Options: (a) Small model from the same provider as the writer. (b) Small or mid model from a different provider than the writer, to reduce shared blind spots. (c) No runtime judge; validator only.
   Recommendation: (a) for launch, because it needs only one provider key to work; switch to (b) if evals show the judge agreeing with wrong writer claims.

5. **How many sub-questions may the planner create?**
   Options: (a) Up to 3. (b) Up to 5. (c) No decomposition; one question.
   Recommendation: (a). With 3 searches and 3 fetches, more than 3 aspects cannot be researched properly anyway.

6. **How should a non-interactive ambiguous run behave when no interpretation is clearly most likely?**
   Options: (a) Answer briefly for the top two meanings, using search intros only for the less likely one. (b) Answer only the most likely meaning and list the others. (c) Return an answer that asks the sender to resubmit with more detail, spending no fetches.
   Recommendation: (a), because it gives the sender something useful in one round trip.
