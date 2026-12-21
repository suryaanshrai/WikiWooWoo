---
name: eval
description: Run WikiWooWoo eval cases through the research pipeline, judge answers with a panel of Claude Code subagents, and write a report with metrics, gates and baseline diff. Use when the user asks to run evals, smoke evals, compare models/presets/modes, or check for regressions.
---

# /eval

Arguments: see `docs/06-evals-tests/eval-skill-spec.md` section 2. Default: all cases from `evals/cases/*.yaml`, both modes (`fast`, `detailed`), operator presets, 3 judges (D-18).

Supported flags:
- `--suite <name,...>`, `--tags <tag,...>`, `--cases <id,...>`
- `--smoke` (shortcut: `--tags smoke --judges 1 --offline`)
- `--modes fast,detailed`, `--presets <id,...>`, `--models <stage=model,...>`
- `--repeat <k>`, `--judges <n>`, `--max-cost <usd>` (default `5.00`)
- `--offline` / `--live` (default per D-59: recorded regression cases `--offline`, else `--live`)
- `--baseline <report dir>`, `--experiment <E1..E7>`, `--no-judge`, `--tag-baseline`

Keep context small: never read run artifacts yourself except bundles you pass to judges and the final report summary.

## Steps

1. Run `uv run --project backend python evals/plan.py $ARGS --out /tmp/plan.json` (or a scratch path on Windows) and show the plan summary + estimated cost. If the estimate exceeds `--max-cost` (default `$5.00`), stop and ask the user.
2. Every run empties the target database, so `run.py` refuses any database without `eval` or `test` in its name (`--db-url` or `EVAL_DATABASE_URL`). Unless running against an already-started isolated DB, start the eval stack:
   `docker compose -f evals/compose.yaml up -d --wait`
   and run migrations against the eval DB.
3. Run `uv run --project backend python evals/run.py --plan /tmp/plan.json` (background if long). Wait for completion. It runs each case through the pipeline, applies `preconditions`, saves `runs/<case>/<mode>/<preset>/<n>/{events.jsonl, answer.json, usage.json, ledger.json, bundle.json}`, and writes `deterministic.json`.
4. If `--no-judge` was passed, skip to step 6. Otherwise run `uv run --project backend python evals/judge_batches.py --plan /tmp/plan.json` to write compact blind batch files (5 cases per batch, whole cited passages, no model names or raw logs) under `<report_dir>/judges/` and print the batch file paths.
5. For each batch file, spawn `--judges` Claude Code subagents (Agent tool, `general-purpose`, model inherits) with the verbatim prompt in `evals/rubric.md` followed by the batch JSON. Run **at most 2 judge subagents at a time**. Judges must never see each other's output or the pipeline model name (blind). Expect a JSON array with one object per bundle, each with its `bundle_key`. Validate each reply parses as JSON; retry once on invalid output. Save each reply to `<report_dir>/judges/<batch-stem>-<j>.json` exactly as returned.
6. Run `uv run --project backend python evals/report.py --plan /tmp/plan.json`. (Add `--baseline <dir>` or `--tag-baseline` as requested.)
7. Show only the report's **Gates** and **Summary** sections plus the report directory path. Do not paste the full report. If anything is listed under **Run and judge problems**, show that section too. Exit status from `report.py` is non-zero if any gate fails, a run crashed, or judge replies are missing.
8. Tear down the eval stack when finished: `docker compose -f evals/compose.yaml down -v`.
