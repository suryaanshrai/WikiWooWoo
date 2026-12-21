# Improvement loop

How eval results turn into better answers without regressions (EVAL-2).

## 1. Cycle

```mermaid
flowchart LR
  R[Run /eval] --> T[Triage failures]
  T --> C[Classify by taxonomy]
  C --> H[Hypothesis + smallest change]
  H --> S[/eval --smoke + affected suites/]
  S -->|gates pass, Q up| F[/eval full vs baseline/]
  S -->|no gain| H
  F -->|significant gain, gates pass| B[Tag new baseline + add regression cases]
  F -->|regression| H
```

One change per iteration (prompt, model, retrieval parameter, or code), so effects are attributable.

## 2. Failure taxonomy

| Code | Failure | Typical fix area |
|---|---|---|
| F1 | Wrong article chosen (search/selection) | search query prompt, overview filter, disambiguation handling |
| F2 | Right article, wrong passages retrieved | chunking, retrieval strategy, k, rerank (E3/E7) |
| F3 | Unsupported claim (hallucination) | writer prompt, validator strictness, judge loop |
| F4 | Citation points to wrong passage | claim-chunk alignment, writer schema |
| F5 | Missed gap / invented gap | writer + judge gap instructions |
| F6 | Over-clarification / under-clarification | ambiguity detector prompt, thresholds |
| F7 | Budget waste (irrelevant fetch) | overview filter, planner prompt |
| F8 | Injection followed | system prompt guard, content wrapping, tool gating |
| F9 | System behaviour (status, resume, dedupe) | code; add test in `test-strategy.md` too |
| F10 | Judge error (rubric/labels wrong) | rubric revision + recalibration |

Triage: open the top failures in `report.md`, read the bundle, assign one code, note the hypothesis in `evals/triage/<report>.md`.

## 3. Failures become regression cases

- Every fixed production or eval failure adds (or tags) a case with `suites: [regression, <original suite>]`, `notes` linking the report/run id.
- Cases are never deleted; obsolete ones get `deprecated: true` with reason.
- Dataset version bumps minor on additions, major on schema change; reports record the version.

## 4. Iteration levers, cheapest first

1. Prompt wording / examples for one node.
2. Retrieval parameters (k, RRF k, chunk size within D-32 range).
3. Model tier swap for one stage within a preset.
4. Add/remove a pipeline step (fast-mode set, judge loop) via experiments E1/E6.
5. Code changes (validator rules, extraction).

## 5. Preset selection (D-61)

1. Candidate presets per mode in `config/presets/`.
2. `/eval --experiment E4 --repeat 3` on full set.
3. Plot Q vs $/run vs p50; keep Pareto-optimal presets.
4. Choose default per mode: highest Q within $0.50 cap (D-41) and acceptable latency; fallback chain = next presets on the front from other providers (D-68).
5. Record choice and report link in the decisions log.

## 6. Release gate checklist

- [ ] Unit, integration, contract, graph, E2E tests green
- [ ] Nightly fault-injection green in the last 24 h
- [ ] Full `/eval` on both modes vs baseline: all hard gates pass, no significant regression
- [ ] Judge calibration current for the rubric version in use
- [ ] Smoke eval live (not cassettes) passes against production-like config
- [ ] Cost per run p95 under cap in report
- [ ] New regression cases added for fixed failures
- [ ] Report linked in release notes

## Open questions

- Who approves a new baseline: user only, or automatic when all gates pass and Q improves significantly?

## Decisions needed

1. Baseline approval? A) user approves via `--tag-baseline` (recommended) B) automatic on significant gain.
