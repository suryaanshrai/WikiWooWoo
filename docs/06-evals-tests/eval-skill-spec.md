# `/eval` skill spec

A Claude Code skill that runs the pipeline on eval cases, judges results with Claude Code subagents (D-18), and writes a report. Spec only; install during implementation with `anthropic-skills:skill-creator` into `.claude/skills/eval/`.

## 1. Split of work

| Part | Who | Cost |
|---|---|---|
| Spin up empty Postgres, run pipeline per case, collect events/answers/usage, compute deterministic metrics | Python harness `evals/run.py` (invoked by the skill via Bash) | Provider API only for the pipeline under test |
| Judge claims and answers | Claude Code subagents spawned by the skill | User's Claude subscription |
| Aggregate, statistics, report | Python `evals/report.py` | none |

The skill orchestrates; heavy lifting lives in scripts so the skill prompt stays short and judges get compact bundles (never whole logs).

## 2. Arguments

| Arg | Default | Meaning |
|---|---|---|
| `--suite <name,...>` | all | Filter by primary suite |
| `--tags <tag,...>` | none | Filter by any suite tag (e.g. `smoke`) |
| `--cases <id,...>` | none | Explicit case ids |
| `--smoke` | off | Shortcut: `--tags smoke --judges 1 --offline` |
| `--modes fast,detailed` | both | Modes to run |
| `--presets <id,...>` | operator default per mode | Model presets (D-61) from `config/presets/*.yaml` |
| `--models <stage=model,...>` | none | Ad-hoc override, creates a temporary preset |
| `--repeat <k>` | 1 | Repeats per case x mode x preset |
| `--judges <n>` | 3 | Judge subagents per case (1 = no panel) |
| `--offline` / `--live` | per case: regression `--offline`, else `--live` (D-59) | Cassette replay vs live Wikipedia + LLM |
| `--record` | off | Live run that (re)writes cassettes |
| `--baseline <report dir>` | latest `baseline` tag | Compare and gate |
| `--concurrency <n>` | 2 | Parallel pipeline runs (respects provider rate limits) |
| `--max-cost <usd>` | 5.00 | Abort if estimated or actual pipeline spend exceeds |
| `--experiment <E1..E7>` | none | Runs the arms defined in `eval-design.md` section 5 |
| `--no-judge` | off | Deterministic metrics only |
| `--tag-baseline` | off | Mark this report as new baseline |

## 3. Workflow

1. Parse args; resolve cases from `docs/06-evals-tests/cases.draft.yaml` (later `evals/cases/*.yaml`); print plan: cases x modes x presets x repeats, estimated cost; abort if over `--max-cost`.
2. `docker compose -f evals/compose.yaml up -d` (Postgres + pgvector, Mailpit, fake clock); migrate; empty DB.
3. `python evals/run.py --plan plan.json` runs each case through the real API (with test users), applying `preconditions` (seed articles, injected failures, crash, clock). Writes `runs/<case>/<mode>/<preset>/<n>/{events.jsonl, answer.json, usage.json, ledger.json, bundle.json}`.
4. Deterministic metrics M1, M6, M9, M11-M14, M15 (code part) -> `deterministic.json`.
5. Judging: group bundles in batches of 5; for each batch spawn `--judges` subagents (Agent tool, general-purpose, model inherits) with the rubric from `eval-design.md` 3.1 and the batch bundles; each returns JSON; validate JSON, retry once on invalid.
6. `python evals/report.py` aggregates (majority/median), bootstrap CIs, paired comparison vs baseline, gates.
7. Write report; print one-paragraph summary + path; exit non-zero if gates fail (for CI wrapper).
8. `docker compose down -v`.

Bundle (what a judge sees, ~2-4 KB per case): question, expected fields, answer claims with ids, cited passage snapshots (truncated to 1,200 chars each), clarification asked/options, final status. No model names, no raw logs.

## 4. Outputs

```
evals/reports/<YYYYMMDD-HHMM>-<label>/
  report.md          # human report
  results.json       # all metrics per case/mode/preset/repeat + aggregates
  judges/            # raw judge JSON per batch
  runs/              # per-case artifacts (bundle, events, answer, usage)
  config.json        # args, git sha, dataset version, rubric version, presets
```

## 5. Report template

```markdown
# Eval report <label> (<date>)
Dataset v<x> | rubric v<y> | git <sha> | cases N | judges 3 | spend $X.XX

## Gates  (PASS/FAIL per gate per mode)
## Summary by mode x preset
| Mode | Preset | Q [95% CI] | Groundedness | Cite P | Cite R | Correct | Clarify F1 | Budget | p50 s | $/run |
## Diff vs baseline <label>   (only significant changes highlighted)
## By suite (table)
## Failures (top 15)  case | mode | metric | judge rationale | link to bundle
## Judge disagreements  case | labels | action needed
## Experiment results (if --experiment)  arms table + decision per rule
```

## 6. Draft SKILL.md

```markdown
---
name: eval
description: Run WikiWooWoo eval cases through the research pipeline, judge answers with a panel of Claude Code subagents, and write a report with metrics, gates and baseline diff. Use when the user asks to run evals, smoke evals, compare models/presets/modes, or check for regressions.
---

# /eval

Arguments: see docs/06-evals-tests/eval-skill-spec.md section 2. Default: all cases, both modes, operator presets, 3 judges.

Keep context small: never read run artifacts yourself except bundles you pass to judges and the final report summary.

Steps:
1. Run `python evals/plan.py $ARGS > /tmp/plan.json` and show the plan + cost estimate. If estimate > --max-cost, stop and ask.
2. Run `python evals/run.py --plan /tmp/plan.json` (Bash, background if long). Wait for completion.
3. Run `python evals/judge_batches.py --plan /tmp/plan.json` to list batch files.
4. For each batch file, spawn N judge subagents (Agent tool) with the prompt in `evals/rubric.md` followed by the batch JSON. Run at most 2 judges at a time. Save each reply to `judges/<batch>-<j>.json` exactly as returned.
5. Run `python evals/report.py --plan /tmp/plan.json`.
6. Show the report's Gates and Summary sections and the report path. Do not paste the full report.
```

## 7. `/eval-label` (calibration helper, D-60)

`/eval-label --draft --cases <ids>`: runs pipeline once, Claude drafts labels per claim with rationale into `evals/labels/<case>.yaml` (`status: draft`). User edits and sets `status: reviewed`. `/eval-label --agreement` runs the judge panel on the same outputs and prints agreement and kappa vs reviewed labels.

## Open questions

- Should `/eval` also be runnable without Claude Code (deterministic-only CI mode)? (`--no-judge` covers it.)

## Decisions needed

1. Judge parallelism: A) at most 2 judge subagents at a time (recommended; protects usage limits) B) all judges in parallel.
2. Where do eval cases live after implementation starts? A) move to `evals/cases/` with this doc pointing there (recommended) B) keep in docs.
