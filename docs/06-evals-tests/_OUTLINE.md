# Outline of 06-evals-tests/ (generated; do not edit)

Read slices with offset = L-number.

## `eval-dataset.md` (75 lines)
- L5 Case schema
- L32 Suites and counts
- L61 Authoring rules
- L69 Open questions
- L73 Decisions needed

## `eval-design.md` (115 lines)
- L5 1. Principles
- L13 2. Metrics
- L38 3. Judge panel (EVAL-3, D-18)
  - L45 3.1 Rubric prompt
  - L49 3.2 Calibration (D-60)
- L57 4. Thresholds (initial; tightened after baseline)
- L78 5. Experiments that decide open design questions
- L94 6. Statistics
- L101 7. Cost and usage control
- L106 Open questions
- L111 Decisions needed

## `eval-skill-spec.md` (109 lines)
- L5 1. Split of work
- L15 2. Arguments
- L35 3. Workflow
- L48 4. Outputs
- L59 5. Report template
- L75 6. Draft SKILL.md
- L98 7. `/eval-label` (calibration helper, D-60)
- L102 Open questions
- L106 Decisions needed

## `improvement-loop.md` (77 lines)
- L5 1. Cycle
- L21 2. Failure taxonomy
- L38 3. Failures become regression cases
- L44 4. Iteration levers, cheapest first
- L52 5. Preset selection (D-61)
- L60 6. Release gate checklist
- L71 Open questions
- L75 Decisions needed

## `test-strategy.md` (98 lines)
- L5 1. Pyramid
- L20 2. Unit test targets (must exist before the module ships)
- L34 3. Integration tests (testcontainers Postgres + pgvector)
- L47 4. Fault injection (nightly)
- L65 5. Security and isolation tests
- L74 6. E2E (Playwright)
- L78 7. CI gating
- L90 Open questions
- L95 Decisions needed

