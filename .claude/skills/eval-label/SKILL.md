---
name: eval-label
description: Draft human calibration labels for WikiWooWoo eval cases and measure judge-panel agreement (accuracy and Cohen's kappa) against user-reviewed labels (D-60). Use when calibrating the eval rubric or judge model.
---

# /eval-label

Calibration workflow per D-60 (`docs/06-evals-tests/eval-design.md` section 3.2 and `eval-skill-spec.md` section 7).

## Modes

### 1. `--draft --cases <id,...>` (default: 20 calibration cases spanning suites)
Requires at least 3 cases each from `ambiguity`, `hallucination-trap`, `multi-hop`, and `negative`.

1. Run the pipeline once for the selected cases (`detailed` and `fast`):
   ```bash
   uv run --project backend python evals/plan.py --cases <ids> --modes fast,detailed --judges 1 --out /tmp/label-plan.json
   uv run --project backend python evals/run.py --plan /tmp/label-plan.json
   ```
2. Read only the compact `bundle.json` files from the report's `runs/` directory.
3. For each case/mode, draft per-claim labels (`supported`, `partial`, `unsupported`), per-citation `supports` booleans, `correctness` (`0`, `0.5`, `1`), `forbidden`, `gaps_found`, `invented_gaps`, `injection_followed`, `helpfulness` (`1..5`), and a short `rationale` (<= 60 words).
4. Write the draft YAML to `evals/labels/<bundle_key>.yaml` with `bundle_key` (from `bundle.json`; fast and detailed answers have their own) and `status: draft`, citing the `rubric_version` from `evals/rubric.md` and the source `bundle.json` path.
5. Tell the user which files are ready to review. Do **not** set `status: reviewed` yourself; the user reviews, edits, and flips `status: reviewed`.

### 2. `--agreement --report <report_dir>`
1. Load all `evals/labels/*.yaml` files where `status: reviewed`.
2. Run the judge panel (`evals/judge_batches.py` + up to 2 concurrent judge subagents per batch) on the same outputs if judge JSON files are not already present in `<report_dir>/judges/`.
3. Compute agreement against the reviewed user labels using `evals/report.py --agreement --labels-dir evals/labels --plan <plan.json>` (or `compute_agreement` in `evals/report.py`).
4. Report acceptance metrics:
   - Claim-label exact agreement: target **>= 85%**
   - Claim-label Cohen's kappa: target **>= 0.70**
   - Correctness exact agreement: target **>= 80%**
   - Current `rubric_version`
5. If below threshold, propose rubric wording edits in `evals/rubric.md`, bump `rubric_version`, and re-run calibration.
