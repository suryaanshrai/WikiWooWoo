# Expected performance: original vs recommended flow

Status: draft v0.1 (2026-12-21). Companion to `audit.md` and `simplifications.md`. 05-performance turns these estimates into budgets and SLOs and replaces them with measurements.

**Every number in this document is an estimate**, unless it is a published price with a linked source. Estimates exist to compare the two flows and to size budgets before any code exists. They must be replaced by measured values from OBS-2 metrics and the eval suite (EVAL-1).

## 1. Assumptions

| # | Assumption | Value used | Why it matters |
|---|---|---|---|
| A1 | Size of a fetched Wikipedia article (plain text, after dropping references and navigation sections) | Typical 5k to 16k tokens; long articles up to about 30k tokens | Drives embedding cost, chunk count, ingestion time |
| A2 | Chunk size | About 400 tokens average (max 512), so 12 to 40 chunks per typical article | Drives retrieval set size and evidence tokens |
| A3 | Token counting | Counts are in a generic tokenizer (roughly `cl100k_base`). Claude 4.7 and later models use a tokenizer that produces about 30 percent more tokens for the same text ([Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing)); multiply Claude token counts by about 1.3 | Cost comparisons across providers |
| A4 | Small model speed | Time to first token 0.3 to 1.0 s; 150 to 300 output tokens/s | Latency of plan, gate, judge, re-rank |
| A5 | Mid model speed | Time to first token 0.6 to 2.0 s; 60 to 150 output tokens/s | Latency of research loop and writer |
| A6 | Wikipedia search call (one HTTP request, intros included) | 0.2 to 0.8 s | |
| A7 | Article fetch, extraction, chunking, embedding, DB write | 1.5 to 5 s per article (fetch 0.3 to 2 s, embedding batch 0.5 to 2 s, rest under 0.5 s) | Ingestion time |
| A8 | Retrieval (query embedding plus hybrid SQL on the run's working set) | 0.1 to 0.4 s | |
| A9 | Question mix | "Simple" = one aspect; "composite" = 3 aspects (3 groups x 2 queries in the original flow, 3 sub-questions in the recommended flow) | Fan-out in the original flow |
| A10 | Prompt caching | Applied to stable prefixes (system prompt, tool definitions, earlier turns of the research loop). About 60 percent of research-loop input is a cache hit | Cost of the research loop |
| A11 | Model tiers for cost examples | Mid = Claude Sonnet 5.5; small = Claude Haiku 5.5; embeddings = OpenAI `text-embedding-3-small`. Other providers in section 5 | Cost examples only; defaults chosen in 05-performance (D-09, FR-15) |
| A12 | No human wait included | Time paused in `awaiting_clarification` is excluded from latency | FR-7 runs release their slot while paused |

Model speeds (A4, A5) are engineering estimates, not measured values for specific models. Providers change speeds often; measure them in 05-performance, and use an independent benchmark such as [Artificial Analysis](https://artificialanalysis.ai/) as an outside reference.

## 2. Original flow (user's design), per stage

Figures are for one pass. "Simple" and "composite" refer to A9.

| Stage | LLM calls | Model tier | Input tokens | Output tokens | Latency (estimate) | Notes |
|---|---|---|---|---|---|---|
| Data Gathering Agent (plan, search, overview filter, clarify decision, choose fetches) | 3 to 6 | mid | 15k to 30k | 1k to 2k | 8 to 20 s LLM, plus 0.5 to 2 s search | Several turns to choose and filter. |
| Indexing (fetch, extract, chunk, embed 1 to 3 articles) | 0 | embedding | 15k to 48k embedded | none | 2 to 8 s (parallel) to 5 to 15 s (sequential) | All fetches happen up front. |
| Query Analyser | 1 (0 if skipped) | mid | 1k to 2k | 200 to 600 | 2 to 5 s | |
| Retrieval Agent with LLM re-rank | simple 1; composite 6 | small | about 8k to 10k per call | about 200 per call | 1.5 to 4 s in parallel; 6 to 15 s sequential | 20 candidates x 400 tokens per query. |
| Summarizer (per group, then overall) | simple 1 to 2; composite 4 | mid | 4k to 6k per group call; 3k to 5k final | 400 to 700 per group; 800 to 1.5k final | 12 to 28 s (groups in parallel, then final) | Two-level summarization. |
| Judge | 1 | mid | 6k to 10k | 300 to 600 | 3 to 6 s | |
| Each judge loop (up to 2): Query Analyser + Retrieval + Summarizer + Judge | composite about 12 per loop | mixed | about 70k per loop | about 4k per loop | 20 to 40 s per loop | Cannot fetch new articles (FR-3 gap). |

Totals for the original flow:

| Scenario | LLM calls | Total tokens (in + out) | Latency (estimate) | Cost, Claude mix (estimate) |
|---|---|---|---|---|
| Simple question, no loop | 7 to 9 | 30k to 50k | 25 to 45 s | USD 0.05 to 0.08 |
| Composite question, no loop | 15 to 18 | 100k to 130k | 40 to 70 s | USD 0.15 to 0.20 |
| Composite question, 2 loops | 35 to 42 | 230k to 300k | 80 to 150 s | USD 0.35 to 0.45 |

Typical p50 across a realistic mix: 40 to 70 s; p95: 90 to 150 s.

How the composite no-loop cost was estimated (Claude mix, no caching): Data Gathering 25k in / 1.5k out on Sonnet 5.5 (USD 0.065), Query Analyser (USD 0.009), re-rank 54k in on Haiku 5.5 (USD 0.006), Summarizer 19k in / 3k out on Sonnet 5.5 (USD 0.068), Judge 8k in / 0.5k out on Sonnet 5.5 (USD 0.021). Sum about USD 0.17. Prices from [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing): Sonnet 5.5 USD 2 / 10 per million input / output tokens; Haiku 5.5 USD 0.10 / 0.50 (prompts up to 100k tokens).

## 3. Recommended flow (hybrid), per stage

| # | Stage | LLM calls | Model tier | Input tokens | Output tokens | Latency (estimate) | Notes |
|---|---|---|---|---|---|---|---|
| 0 | `intake` | 0 | none | | | under 50 ms | Excludes queue wait (NFR-1). |
| 1 | `plan` | 1 | small | 1k to 2k | 200 to 350 | 0.8 to 2 s | Structured output. |
| 2 | `first_search` | 0 | none | | | 0.2 to 0.8 s | 1 search. |
| 3 | `clarify_gate` | 0 (most runs) or 1 | small | about 2k | about 200 | under 10 ms, or 0.8 to 2 s | LLM only when signals fire. Human wait excluded. |
| 4 | `research` loop | 3 to 8 turns | mid | 30k to 60k total (about 60 percent cache hits) | 1k to 2k total | 12 to 35 s | Each turn 1.5 to 4 s LLM; fetch tool 1.5 to 5 s; retrieve 0.1 to 0.4 s. Parallel tool calls overlap fetches. |
| 5 | `collect_evidence` | 0 | embedding | | | 0.2 to 0.6 s | One retrieval per sub-question. |
| 6 | `write` | 1 | mid | 8k to 14k | 800 to 1.8k | 8 to 20 s | 12 to 20 passages. Progress shown while writing. |
| 7 | `validate_citations` | 0 | none | | | under 50 ms | |
| 8 | `judge` | 1 | small | 4k to 9k | 300 to 600 | 1 to 3 s | Sees only claims and cited chunks. |
| 9 | Optional revision loop: 2 to 4 research turns, write, validate, annotate-only judge | 4 to 6 | mixed | 25k to 40k | 1.5k to 3k | 15 to 35 s | At most once; within remaining budget. |
| 10 | `finalize` | 0 | none | | | under 100 ms | Outbox row in same transaction. |

Totals for the recommended flow:

| Scenario | LLM calls | Total tokens (in + out) | Latency (estimate) | Cost, Claude mix with caching (estimate) |
|---|---|---|---|---|
| Simple question, no loop | 6 to 8 | 35k to 55k | 20 to 35 s | USD 0.04 to 0.07 |
| Composite question, no loop | 8 to 11 | 50k to 90k | 30 to 50 s | USD 0.07 to 0.11 |
| Composite question, with revision loop | 12 to 16 | 80k to 130k | 50 to 85 s | USD 0.11 to 0.16 |

Typical p50 across a realistic mix: 25 to 45 s; p95: 60 to 100 s.

How the composite no-loop cost was estimated: research 45k in (27k cache hits at USD 0.10 per million, 18k uncached at USD 2) plus 1.5k out on Sonnet 5.5 is about USD 0.054; write 11k in plus 1.3k out on Sonnet 5.5 is about USD 0.035; plan and judge on Haiku 5.5 are about USD 0.001; embeddings for 3 articles (about 36k tokens) on `text-embedding-3-small` at USD 0.02 per million ([OpenAI pricing](https://developers.openai.com/api/docs/pricing)) are under USD 0.001. Sum about USD 0.09. Cache-write surcharges (1.25x on written prefixes) add a few percent.

### 3.1 Why the recommended flow is faster, not only cheaper

- Fewer serial LLM hops on the critical path: plan, research turns, write, judge. The original has Data Gathering turns, Query Analyser, re-rank, group summaries, final summary and judge in series.
- No two-level summarization: the single longest output (the answer) is generated once.
- The revision loop replays only research and write, and runs at most once.
- Ingestion happens inside the research loop and can overlap with the model's next turn when the model issues parallel tool calls.

The writer is the largest single latency item in both flows. Mitigations: stream progress events ("writing answer, 3 of 5 sections") from partial structured output, keep the writer's output bounded (about 1.5k tokens target), and set a maximum output size.

## 4. Side-by-side summary

| Metric (estimate) | Original | Recommended | Change |
|---|---|---|---|
| LLM calls, typical | 12 to 20 | 7 to 10 | About half |
| LLM calls, worst case | about 42 | about 16 | About a third |
| Tokens per typical run | 80k to 150k | 50k to 90k | About 40 percent fewer |
| Cost per typical run, Claude mix | USD 0.15 to 0.20 | USD 0.07 to 0.11 | About half |
| Cost per 1,000 typical runs, Claude mix | USD 150 to 200 | USD 70 to 110 | Input for MU-2 spend caps |
| p50 latency | 40 to 70 s | 25 to 45 s | 15 to 25 s faster |
| p95 latency | 90 to 150 s | 60 to 100 s | 30 to 50 s faster |
| Can fetch new articles after judging (FR-3) | No | Yes, within budget | Functional fix |
| Searches and fetches bounded by code (NFR-3) | No | Yes | Functional fix |

## 5. Price reference (published, retrieved 2026-12-21)

Prices are USD per million tokens, standard tier, short prompts. Use them only for relative comparison; check the linked pages before setting budgets.

| Provider | Model | Tier in this doc | Input | Output | Source |
|---|---|---|---|---|---|
| Anthropic | Claude Haiku 5.5 (prompts up to 100k tokens) | small | 0.10 | 0.50 | [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing) |
| Anthropic | Claude Sonnet 5.5 | mid | 2.00 | 10.00 | same; cache hits 0.10 |
| Anthropic | Claude Opus 5.5 | large (not recommended per run) | 4.00 | 20.00 | same |
| Google | Gemini 3.1 Flash-Lite | small | 0.25 | 1.50 | [Gemini API pricing](https://aistudio.google.com/docs/pricing) |
| Google | Gemini 3.8 Flash | mid | 0.75 | 3.75 | same; the page states this rises to 1.50 / 7.50 on 2027-01-01 |
| Google | Gemini 3.1 Pro Preview | large | 2.00 | 12.00 | same |
| OpenAI | gpt-6-luna | small | 0.10 | 0.50 | [OpenAI API pricing](https://developers.openai.com/api/docs/pricing) |
| OpenAI | gpt-6.1-terra | mid (budget) | 1.00 | 5.00 | same |
| OpenAI | gpt-6.2-sol | mid | 2.00 | 10.00 | same |
| OpenAI | text-embedding-3-small / -large | embeddings | 0.02 / 0.13 | n/a | same |

Approximate composite-run cost (recommended flow, no loop) by provider, same token estimates as section 3: Claude mix about USD 0.09; Gemini mix (3.8 Flash mid, 3.1 Flash-Lite small) about USD 0.05 before the 2027-01-01 increase and about USD 0.10 after; OpenAI mix (gpt-6.2-sol mid, gpt-6-luna small) about USD 0.08 to 0.13 depending on cache hits. All-small configuration (every stage on a small model) is about USD 0.01 per run; whether quality holds is an eval question.

## 6. Quality risks and failure modes

Risk levels are qualitative judgements for each flow. "Metric" names the eval measurement that should track the risk (06-evals-tests defines them).

| Risk | What it looks like | Original flow | Recommended flow | Mitigations (recommended flow) | Metric |
|---|---|---|---|---|---|
| Hallucination | Claims not present in any passage | Medium-high: two summarization levels, final pass sees summaries | Medium-low | Writer sees sources directly; material claims must cite; validator moves uncited claims to gaps; judge checks each claim against cited text; prompt says "if not in passages, list as a gap". | Groundedness rate (supported claims / material claims) |
| Citation drift | Correct-sounding claim attached to a chunk that does not support it, or to the wrong article | High: summaries merge claims and keep one citation; `[[annotation]]` mapping undefined | Low-medium | Claim-level citations by chunk id; ids must be in the evidence set; numeric and proper-noun overlap check; judge reviews claim against the cited chunk's text only. | Citation precision; citation drift rate |
| Fabricated citations | Chunk ids or URLs that do not exist | Medium: no validator | Very low | Validator rejects unknown ids; URLs are built by code from stored metadata, never by the model. | Invalid citation rate (target 0 delivered) |
| Over-clarifying | Asks "which Apple?" when context ("revenue") already resolves it | Medium-high: two components may ask; no rule | Low | Gate asks only when code signals fire and the decision rule holds; context check; one question max; threshold tuned on the ambiguity eval set. | Clarification precision |
| Under-clarifying | Answers the fruit for "Tell me about Apple" when the user meant the company, with no stated assumption | Medium | Low-medium | Disambiguation-page and same-base-title signals; short-question signal; non-interactive runs always state the assumption and list other meanings. | Clarification recall; assumption-stated rate |
| Wasted budget on irrelevant articles | Fetches an article whose intro shows it is off-topic, or a disambiguation page | Medium: all fetches up front, before decomposition | Low-medium | Intros from the search response; prompt guidance to fetch only when the intro mentions the subject; fetch tool refuses disambiguation pages; one fetch held in reserve until one sub-question is covered; reuse of stored articles costs no fetch. | Useful-fetch rate (fetched articles cited / fetched articles) |
| Budget exhausted before coverage | Composite question with more aspects than 3 searches can cover | High: judge loops cannot search | Medium (inherent to NFR-3) | Max 3 sub-questions; plan proposes queries that cover several aspects at once; writer reports uncovered aspects as `budget_exhausted` gaps. | Coverage per sub-question; gap honesty |
| Lost in the middle | Relevant passage in the middle of a long context is ignored ([Liu et al.](https://arxiv.org/abs/2307.03172)) | Medium: re-rank helps, but summaries of summaries lose detail | Low-medium | Writer context capped at 12 to 20 passages; ordered by article and section so related passages sit together; sub-question headings; research loop gets compact tool results, not full articles. | Answer recall on facts placed mid-context (targeted eval cases) |
| Prompt injection from article text (SEC-3) | Passage text tries to change instructions or trigger tools | High: about 5 stages read article text | Medium-low | Passages wrapped as data; tools accept only page ids; budgets in code; writer and judge have no tools; eval cases with injected text. | Injection resistance (hallucination-trap and negative cases) |
| Missing infobox facts | "When was X founded?" fails although the infobox has it | Medium | Medium until 09-sources decides | Store the infobox as a key-value chunk if the extraction path allows. | Recall on infobox-type questions |
| Stale revisions on reuse (FR-12) | Reused article is old, answer outdated for "current X" questions | Not addressed | Low-medium | Freshness window; revision permalinks in citations make the date visible. | Freshness of cited revisions |
| Judge errors | Judge rejects a correct claim (wasted loop) or approves a wrong one | Medium: two loops amplify false rejections | Low-medium | Validator handles the mechanical part; one loop max; judge reads only cited text; option to use a different provider for the judge. | Runtime judge vs eval judge panel agreement |
| Failed fetch hidden | Answer omits a part silently because the article failed | High: no failure path | Low | `article.failed` event; failed fetches passed to the writer as gaps; UI shows reason (NFR-4). | Gap honesty on fault-injection cases |
| Conflicting sources | Two articles disagree (dates, figures) | Not addressed | Medium | Writer instructed to cite both and state the conflict; gap kind `conflicting_sources`. | Conflict reporting on seeded cases |
| Cost and latency spikes | Very long articles, long loops | High: loops multiply many stages | Low-medium | Article length cap with "truncated" flag; step cap of 10 research turns; max output tokens per node; per-user spend cap (MU-2). | p95 latency; cost per run |

## 7. What to measure first (handoff to 05-performance and 06-evals-tests)

1. Per-node latency and tokens for 20 smoke cases, on each provider mix (OBS-2).
2. Research loop turn count distribution and useful-fetch rate.
3. Writer output size versus latency; check whether a 1.5k-token cap hurts coverage.
4. Clarification precision and recall on the ambiguity subset (for example "Apple", "Mercury", "Java", "Jaguar", plus context-resolved controls such as "Apple's 2023 revenue").
5. Whether a small model in the research loop passes the quality bars, which would cut cost per run by roughly 5 to 10 times.

## Open questions

1. What p50 and p95 latency targets does the live service promise users? These estimates suggest p50 under 45 s and p95 under 100 s are realistic for the recommended flow.
2. What spend per run and per user per day is acceptable? This sets MU-2 caps and may decide the default provider mix.
3. Should the writer stream partial answer text to the browser, or only progress events followed by the validated answer? Streaming unvalidated text conflicts with "unresolvable citations are rejected before delivery" (FR-4).
4. Will the Gemini Flash price increase on 2027-01-01 change the default provider choice?

## Decisions needed

1. **What latency target goes into the SLO for the recommended flow?**
   Options: (a) p50 under 45 s and p95 under 100 s, excluding queue wait and clarification wait. (b) p50 under 30 s and p95 under 60 s, which likely needs small models in the research loop. (c) No latency SLO in v1; measure first.
   Recommendation: (a), then tighten after a week of measurements.

2. **Should the answer text stream to the browser before validation?**
   Options: (a) No: stream progress events only, then deliver the validated answer at once. (b) Yes: stream claims as they arrive, and mark each claim's citations as "checking" until validated. (c) Stream unvalidated text and replace it after validation.
   Recommendation: (a) for launch, because it keeps FR-4's "rejected before delivery" guarantee simple. Consider (b) later if users find the wait too long.

3. **Which default provider mix should the first deployment use?**
   Options: (a) Claude mix (Sonnet 5.5 mid, Haiku 5.5 small). (b) Gemini mix (3.8 Flash mid, 3.1 Flash-Lite small). (c) OpenAI mix (gpt-6.2-sol mid, gpt-6-luna small).
   Recommendation: decide from the first eval run in 05-performance. If a launch default is needed before evals, use (a), because its prompt-cache pricing suits the research loop and the price is stable; this is a cost and stability judgement, not a quality measurement.

4. **What cost cap per run should stop a runaway run?**
   Options: (a) USD 0.50 per run, enforced by checking recorded token cost between nodes. (b) USD 1.00 per run. (c) No per-run cap; rely on step caps and the per-user daily cap.
   Recommendation: (a). It is about 3 times the estimated worst case of the recommended flow, so it only fires on bugs.
