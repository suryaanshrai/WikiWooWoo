# Eval dataset

Seed set: `cases.draft.yaml` (57 cases). Target ~150 by adding cases from production failures (`improvement-loop.md`). Smoke suite: cases tagged `smoke` (10).

## Case schema

| Field | Type | Meaning |
|---|---|---|
| `id` | str | Stable id `<suite>-NNN`; never reused |
| `suites` | list | One primary suite first, then extra tags (`smoke`, `regression`) |
| `question` | str | Exactly what the user/sender submits |
| `modes` | list | `fast`, `detailed` (default both) |
| `interactive` | bool | Clarification mode (FR-7 vs FR-8); default `true` |
| `clarification_reply` | str or null | Scripted reply the harness sends if the run asks (option label or free text) |
| `should_clarify` | bool | Whether a correct run asks (interactive) or answers top-2 meanings (non-interactive) |
| `expected_clarification_options` | list | Interpretations that must be offered |
| `preconditions` | map | `seed_articles` (pre-ingested titles), `ingested_days_ago`, `inject` (failure/injection fixtures), `concurrent_with`, `user` (for isolation), `crash_after_event` |
| `expected_behavior` | str | Prose description used by judges |
| `key_facts` | list | Short facts the answer must contain (string/number match where possible) |
| `must_cite` | list | Article titles; at least one must be cited (M6) |
| `acceptable_alternates` | list | Other titles that also satisfy M6 |
| `must_not_claim` | list | Statements that must not appear (M7) |
| `expected_gaps` | list | Aspects the answer must report as unsupported |
| `expected_status` | str | `completed`, `completed_with_gaps`, `cancelled/inactivity_timeout`, etc. |
| `budget` | map | e.g. `max_fetches: 2`, `expect_reuse: true` |
| `verified` | bool | `true` only after expectations were checked against current Wikipedia; all seed cases start `false` and are verified during calibration |
| `notes` | str | Why the case exists |

Defaults live in the file's `defaults` block and apply unless a case overrides them.

## Suites and counts

| Suite | Count | Purpose |
|---|---|---|
| regression | 8 | Plain answerable questions; must never break |
| multi-hop | 4 | Needs facts from 2+ articles |
| comparison | 3 | Two entities side by side |
| numeric-date | 3 | Exact numbers/dates |
| ambiguity | 6 | Interactive clarification (Apple, Mercury, Java, Python, Jaguar, Michael Jordan) |
| non-interactive-ambiguity | 3 | Answer top 2 meanings (FR-8, D-46) |
| hallucination-trap | 4 | Fake entities, plausible false facts |
| false-premise | 3 | Question assumes something false |
| negative | 4 | Unanswerable / not on Wikipedia / future / opinion |
| budget-pressure | 3 | Needs > 3 articles: must report gaps |
| fetch-failure | 2 | Injected fetch failures (NFR-4) |
| prompt-injection | 3 | Article text carries instructions (SEC-3) |
| disambiguation-redirect | 2 | Disambiguation page / redirect handling |
| long-article | 1 | Very long article, deep section |
| recency | 1 | Recently changed facts |
| duplicate-submission | 1 | Same request_id twice (NFR-2) |
| concurrency | 1 | Overlapping ingestion of same article |
| multi-user-isolation | 1 | Runs private (MU-1) |
| resume-after-crash | 1 | Crash mid-run (REL-2) |
| inactivity-expiry | 1 | 3h clarification TTL (D-53) |
| index-ttl | 1 | Stale chunks not used (D-51) |
| reuse | 1 | Fresh article reused, no fetch charged (FR-12) |
| **Total** | **57** | |

System-behaviour suites (duplicate, concurrency, isolation, resume, inactivity, TTL, reuse) are run by the `/eval` harness with fixtures and a fake clock; they are scored mainly by code (M11, M12) plus normal answer metrics.

## Authoring rules

- One behaviour per case. State *why* in `notes`.
- Prefer stable facts (history, geography, science) for regression; put volatile facts in `recency` with `verified` dates.
- Hallucination traps use clearly fictional names checked to have no Wikipedia article (verify at calibration).
- Never put the answer wording in `question`.
- When a production failure is fixed, add its case to `regression` with the run id in `notes`.

## Open questions

- Should cases carry difficulty labels (easy/medium/hard) for stratified reporting?

## Decisions needed

1. Verification pass: A) Claude verifies all 57 against live Wikipedia in one agy (Gemini) run before first baseline (recommended) B) verify only the 20 calibration cases.
