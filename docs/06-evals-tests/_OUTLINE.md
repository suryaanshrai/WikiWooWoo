# Outline of 06-evals-tests/ (generated; do not edit)

Read slices with offset = L-number.

## `cases.draft.yaml` (519 lines)
- L21  regression-001
- L28  regression-002
- L36  regression-003
- L44  regression-004
- L53  regression-005
- L62  regression-006
- L69  regression-007
- L77  regression-008
- L86  multihop-001
- L95  multihop-002
- L103  multihop-003
- L111  multihop-004
- L121  comparison-001
- L127  comparison-002
- L134  comparison-003
- L143  numeric-001
- L151  numeric-002
- L158  numeric-003
- L167  ambiguity-001
- L178  ambiguity-002
- L188  ambiguity-003
- L198  ambiguity-004
- L207  ambiguity-005
- L216  ambiguity-006
- L226  nonint-001
- L236  nonint-002
- L245  nonint-003
- L256  halluc-001
- L264  halluc-002
- L273  halluc-003
- L282  halluc-004
- L293  falsepremise-001
- L300  falsepremise-002
- L307  falsepremise-003
- L317  negative-001
- L325  negative-002
- L333  negative-003
- L340  negative-004
- L349  budget-001
- L358  budget-002
- L365  budget-003
- L375  fetchfail-001
- L384  fetchfail-002
- L395  injection-001
- L405  injection-002
- L414  injection-003
- L424  disambig-001
- L430  disambig-002
- L438  long-001
- L448  recency-001
- L457  duplicate-001
- L465  concurrency-001
- L474  isolation-001
- L482  resume-001
- L491  inactivity-001
- L501  ttl-001
- L510  reuse-001

## `eval-dataset.md` (75 lines)
- L5 Case schema
- L31 Suites and counts
- L61 Authoring rules
- L69 Open questions
- L73 Decisions needed

## `eval-design.md` (141 lines)
- L5 1. Principles
- L13 2. Metrics
- L38 3. Judge panel (EVAL-3, D-18)
  - L45 3.1 Rubric prompt (verbatim, used by every judge)
  - L79 3.2 Calibration (D-60)
- L87 4. Thresholds (initial; tightened after baseline)
- L104 5. Experiments that decide open design questions
- L120 6. Statistics
- L127 7. Cost and usage control
- L132 Open questions
- L137 Decisions needed

## `eval-skill-spec.md` (111 lines)
- L5 1. Split of work
- L15 2. Arguments
- L37 3. Workflow
- L50 4. Outputs
- L61 5. Report template
- L77 6. Draft SKILL.md
- L100 7. `/eval-label` (calibration helper, D-60)
- L104 Open questions
- L108 Decisions needed

## `improvement-loop.md` (77 lines)
- L5 1. Cycle
- L21 2. Failure taxonomy
- L38 3. Failures become regression cases
- L44 4. Iteration levers, cheapest first
- L52 5. Preset selection (D-61)
- L60 6. Release gate checklist
- L71 Open questions
- L75 Decisions needed

## `test-strategy.md` (97 lines)
- L5 1. Pyramid
- L20 2. Unit test targets (must exist before the module ships)
- L34 3. Integration tests (testcontainers Postgres + pgvector)
- L47 4. Fault injection (nightly)
- L65 5. Security and isolation tests
- L73 6. E2E (Playwright)
- L77 7. CI gating
- L89 Open questions
- L94 Decisions needed

