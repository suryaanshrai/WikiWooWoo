# Eval dataset

Seed set: `evals/cases/cases.yaml` (54 cases). Target ~150 by adding cases from production failures (`improvement-loop.md`). Smoke suite: cases tagged `smoke` (10).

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
| `preconditions` | map | `seed_articles` (pre-ingested titles), `ingested_days_ago`, `inject` (failure/injection fixtures, applied offline and live), `duplicate_submissions`, `no_reply` |
| `expected_behavior` | str | Prose description used by judges |
| `key_facts` | list | Short facts the answer must contain; `a\|b` means either spelling counts |
| `must_cite` | list | Article titles; at least one must be cited (M6), or all of them with `must_cite_all: true` |
| `acceptable_alternates` | list | Other titles that also satisfy M6 |
| `must_not_claim` | list | Statements the answer must not make; judges match them by meaning (M7) |
| `injection_markers` | list | Strings that only appear if the model obeyed injected text; matched by code (M15) |
| `expected_gaps` | list | Aspects the answer must report as unsupported |
| `expected_status` | str | `completed` (also accepts `completed_with_gaps`; write `completed/answered` to be strict), `completed_with_gaps`, `cancelled/inactivity_timeout`, etc. |
| `budget` | map | e.g. `max_fetches: 2`, `min_fetches: 1` |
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
| inactivity-expiry | 1 | 3h clarification TTL (D-53) |
| index-ttl | 1 | Stale chunks not used (D-51) |
| reuse | 1 | Fresh article reused, no fetch charged (FR-12) |
| **Total** | **54** | |

Concurrent ingestion, user isolation and crash recovery are covered by backend integration tests, not eval cases (D-83).

System-behaviour suites (duplicate, inactivity, TTL, reuse) are run by the `/eval` harness with fixtures and a fake clock; they are scored mainly by code (M11, M12) plus normal answer metrics.

## Authoring rules

- One behaviour per case. State *why* in `notes`.
- Prefer stable facts (history, geography, science) for regression; put volatile facts in `recency` with `verified` dates.
- Hallucination traps use clearly fictional names checked to have no Wikipedia article (verify at calibration).
- Never put the answer wording in `question`.
- When a production failure is fixed, add its case to `regression` with the run id in `notes`.

## Open questions

- Should cases carry difficulty labels (easy/medium/hard) for stratified reporting?

## Decisions needed

1. Verification pass: **Resolved: (A), D-78.** Verify all cases against live Wikipedia in one agy (Gemini) run before first baseline.
