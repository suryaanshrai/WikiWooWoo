# Outline of 04-design-review/ (generated; do not edit)

Read slices with offset = L-number.

## `audit.md` (329 lines)
- L13 1. How to read this audit
- L46 2. Gap matrix
  - L48 2.1 Functional requirements
  - L68 2.2 Non-functional requirements
  - L77 2.3 Reliability, security, multi-user, observability, operations, evals
  - L103 2.4 Summary counts
- L118 3. Component review
  - L122 3.1 DATA GATHERING AGENT (DGA)
  - L134 3.2 QUERY USER TOOL (QUT)
  - L144 3.3 Wikipedia API tool (WAT)
  - L154 3.4 DATA INDEXING IN VECTOR STORE (IDX)
  - L170 3.5 Vector store (VS)
  - L178 3.6 QUERY ANALYSER (QA) and its OUTPUT
  - L188 3.7 RETRIEVAL AGENT (RA) with LLM re-rank
  - L199 3.8 SUMMARIZER (SUM)
  - L209 3.9 JUDGE (J)
  - L220 3.10 Citation JSON shape
  - L247 3.11 Overview filtering source
  - L253 3.12 STATE MANAGEMENT (SM)
  - L261 3.13 NOTIFICATION SERVICE (NS)
  - L268 3.14 Request and Response boxes
- L272 4. What the design does well
- L283 5. Conflicts with decisions already made
- L296 Open questions
- L305 Decisions needed

## `expected-performance.md` (175 lines)
- L7 1. Assumptions
- L26 2. Original flow (user's design), per stage
- L52 3. Recommended flow (hybrid), per stage
  - L80 3.1 Why the recommended flow is faster, not only cheaper
- L89 4. Side-by-side summary
- L103 5. Price reference (published, retrieved 2026-12-21)
- L122 6. Quality risks and failure modes
- L144 7. What to measure first (handoff to 05-performance and 06-evals-tests)
- L152 Open questions
- L159 Decisions needed

## `simplifications.md` (307 lines)
- L5 1. Summary
- L20 2. The three options
  - L22 2.1 Option A: the user's multi-stage pipeline
  - L26 2.2 Option B: one tool-using agent loop
  - L30 2.3 Option C: hybrid (recommended)
- L34 3. Comparison
- L52 4. Why not pure option B
- L63 5. Recommended flow (option C)
  - L65 5.1 Diagram
  - L92 5.2 Stage-by-stage specification
  - L110 5.3 Plan node
  - L128 5.4 Clarification: where it sits and how ambiguity is detected
  - L177 5.5 Research loop
  - L192 5.6 Writer and citation validator
  - L204 5.7 Runtime judge and the bounded revision loop
- L229 6. What survives from the user's design
- L246 7. Alternatives considered for individual decisions
  - L248 7.1 Orchestration shape
  - L256 7.2 Clarification placement
  - L264 7.3 Re-ranking
  - L272 7.4 Full-article context instead of retrieval
- L276 Open questions
- L283 Decisions needed

