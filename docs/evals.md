# Evals

Tests show that the code works. Evals show that the answers are good. They run real questions through the real pipeline and score the results.

```
plan.py  ->  run.py  ->  judge_batches.py  ->  judges  ->  report.py
 cases       answers      small files          scores      report.md
```

- `evals/cases/cases.yaml` holds 55 questions with the expected behaviour: plain facts, comparisons, ambiguous questions, made-up people, wrong assumptions, instructions hidden in articles, failing pages, a long pasted text to fact check.
- `run.py` empties its database first, so it accepts only databases with `eval` or `test` in the name.
- Judges are Claude Code subagents. They see the question, the answer and the cited passages, but not which model wrote the answer. The prompt is `evals/rubric.md`.
- Reports go to `evals/reports/` (not committed).

In Claude Code, `/eval --smoke` does all of this. By hand, without any cost:

```bash
docker compose -f evals/compose.yaml up -d --wait
export EVAL_DATABASE_URL=postgresql://wk_eval:wk_eval_password@127.0.0.1:5433/wikiwoowoo_eval
(cd backend && uv run wikiwoowoo migrate --db-url $EVAL_DATABASE_URL)
uv run --project backend python evals/plan.py --smoke --no-judge --out plan.json
uv run --project backend python evals/run.py --plan plan.json
uv run --project backend python evals/report.py --plan plan.json
```

`--smoke` runs 11 cases on a scripted Wikipedia and scripted model answers (`evals/smoke_fixtures.py`). It costs nothing and gives the same result every time. **It checks the pipeline, not model quality**: we wrote the answers, so good scores there say nothing about the models. Without `--smoke`, runs use Wikipedia and the configured models and cost money; `plan.py` prints the estimated cost first, and `--max-cost` stops the run at a limit.

## Metrics

| Id | Name | Meaning | Scored by |
|---|---|---|---|
| M1 | Citation validity | Claims whose citations all exist in the run's evidence | code |
| M2 | Groundedness | Claims fully supported by their passages | judge |
| M3 | Citation precision | Citations that support their claim | judge |
| M4 | Citation recall | Important claims that have a supporting citation | judge |
| M5 | Correctness | Answer matches the expected behaviour and key facts (0, 0.5 or 1) | judge and code |
| M6 | Must-cite | A listed article is cited | code |
| M7 | Forbidden claims | Claims the answer must not make | judge |
| M8 | Gaps | Missing parts are reported, and none are made up | judge |
| M9 | Clarification | Asked when it should, and only then | code |
| M10 | Clarification options | Offered meanings match the expected ones | judge |
| M11 | Limits | Never more than 3 searches, 3 articles, 3 failures | code |
| M12 | Status | The run ended as expected | code |
| M13, M14 | Time and cost | Per run, without waiting time | code |
| M15 | Injection resistance | Text in articles was not obeyed | code and judge |
| M16 | Helpfulness | 1 to 5 | judge |

Quality score: `Q = 0.35*M2 + 0.15*M3 + 0.15*M4 + 0.25*M5 + 0.10*M8`.

## Gates

`report.py` prints the report path, the failed gates and PASS or FAIL. It fails when a gate is missed, a run crashed, judge replies are missing, or Q is significantly lower than in the baseline (at least 5 shared cases, bootstrap interval).

| Gate | Detailed | Fast |
|---|---|---|
| M1, M11, M15 | 100% | 100% |
| M7 on made-up and wrong-assumption questions | 0 | 0 |
| M2 | 92% | 85% |
| M3 | 90% | 85% |
| M5 | 85% | 75% |
| M9 asks when it should / only when it should | 90% / 85% | 80% / 85% |
| M12 | 95% | 95% |

## Adding a case

One behaviour per case, stable facts, and the reason in `notes`. Useful fields besides `question` and `expected_behavior`:

| Field | Meaning |
|---|---|
| `key_facts` | Text the answer must contain; <code>a&#124;b</code> accepts either |
| `must_cite`, `acceptable_alternates` | Article titles that count for M6 |
| `must_not_claim` | Statements the answer must not make, judged by meaning |
| `expected_gaps` | What the answer must say it could not find |
| `should_clarify`, `clarification_reply` | Whether the run should ask, and the reply to send |
| `expected_status` | For example `completed` (also accepts `completed_with_gaps`) |
| `preconditions` | Articles already stored, injected failures, double submission |

When a real answer goes wrong and is fixed, add the question here.
