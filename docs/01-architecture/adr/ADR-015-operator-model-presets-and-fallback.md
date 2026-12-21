# ADR-015: Operator model presets per mode with cross-provider fallback chains

Status: Accepted (D-61, D-62, D-68; D-61 overrides D-47). Date: 2026-12-21. Requirements: FR-15, REL-3, NFR-4, EVAL-2.

## Context

D-47 let each user pick Claude, Gemini or OpenAI for a question. D-61 replaced that: users choose only the answer mode (fast or detailed). The operator decides which provider and model runs each stage, using presets derived from evals, and a preset may mix providers. D-68 adds fallback across providers when one is down or rate-limited. D-62 fixes one embedding model for the shared collection.

## Decision

- A preset file (`MODEL_PRESETS`) defines, per mode and per stage (analyze, clarify, decompose, decide, writer, judge, topic extraction), an ordered chain: primary model, then fallbacks. Chains may cross providers.
- At submit, the api resolves the preset for the mode and freezes it on the run (`runs.preset_id`, `runs.models`) for FR-15 reproducibility. Preset changes affect only new runs.
- A model factory builds each stage's model with provider SDK `max_retries = 2` and `with_fallbacks` over the chain. Fallback triggers: `429` after retries, `5xx`, timeouts, connection errors. Validation and content errors do not trigger fallback.
- `llm_usage` records the model that answered and `fallback_from`. The run detail stream shows "Switched to backup model". Cost reservations use the price of the model being called.
- A model may join a chain only after it passes the stage's structured-output smoke eval (`json_schema`, D-39).
- Embeddings: one operator-chosen model (Gemini or OpenAI), no fallback, because a different model would write vectors into a different space (D-62). Changing it requires the collection reset procedure (`../persistence-and-recovery.md`).

## Consequences

- Users see a simpler choice (mode only); evals can tune per-stage cost and quality without UI changes.
- A provider outage degrades to a backup instead of failing runs, if the backup has rate-limit headroom.
- Answers from one mode can differ in style when a fallback answers; the model is recorded per call for audits and evals.
- Embedding provider outage blocks ingestion of new articles; runs continue with reused articles and gaps.

## Alternatives

| Option | Why not |
|---|---|
| User picks provider per question (D-47) | Overridden by D-61; pushes configuration choices onto users |
| Same-provider fallback only | Does not survive a whole-provider outage; D-68 chose cross-provider |
| One provider for everything | Loses eval-driven per-stage choice |

## Open questions

1. Which presets do the first evals produce for fast and detailed modes (`05-performance/`, `06-evals/`)?
2. Should the UI show which model answered (overview open question 3)?

## Decisions needed

See `../concurrency-and-budgets.md` Decisions needed 2 (how long a fallback stays in effect: per call, circuit breaker, or sticky per run).
