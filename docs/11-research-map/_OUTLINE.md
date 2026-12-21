# Outline of 11-research-map/ (generated; do not edit)

Read slices with offset = L-number.

## `data-and-pipeline.md` (294 lines)
- L7 1. Design in one paragraph
- L11 2. Captured at run time (deterministic or already paid for)
- L29 3. Schema changes
  - L93 3.1 Graph storage: why not a graph database
- L102 4. Pipeline
  - L104 4.1 Graph build (live, every open, no LLM)
  - L118 4.2 Insights job (on request)
  - L160 4.3 Canonicalisation: linking topics to Wikipedia titles
  - L186 4.4 `mentions` edges
  - L190 4.5 Clustering
  - L205 4.6 Insight prompt and output
- L218 5. Model tier
- L222 6. Caching and invalidation
- L235 7. Cost per generation and caps
- L260 8. API endpoints
- L274 9. Observability
- L278 Open questions
- L285 Decisions needed

## `evaluation.md` (330 lines)
- L9 1. Principles and evaluation harness
- L35 2. Topic extraction quality
  - L42 2.1 Metrics
  - L55 2.2 Topic extraction judge rubric (verbatim)
- L79 3. Canonicalisation accuracy and clustering quality
  - L83 3.1 Canonicalisation metrics
  - L96 3.2 Clustering metrics
- L106 4. Summary faithfulness, usefulness, and model tier selection
  - L110 4.1 Metrics
  - L131 4.2 Judge panel and verbatim rubric prompt (EVAL-3, D-18)
  - L187 4.3 Calibration (D-60)
  - L196 4.4 Design experiments (deciding open map choices)
- L207 5. Sample evaluation cases
  - L226 5.1 Illustrative fixture snippets
- L304 6. Integration with `/eval` and release gates
- L315 Open questions
- L321 Decisions needed

## `feature-spec.md` (187 lines)
- L9 1. What it is
- L20 2. User stories
- L36 3. Scope
- L53 4. Nodes
- L67 5. Edges
- L92 6. Interactions
- L119 7. Generation model
- L130 8. Summary content
- L146 9. Empty and edge states
- L163 10. Privacy (MU-1)
- L173 Open questions
- L180 Decisions needed

## `implementation-plan.md` (264 lines)
- L9 1. Delivery strategy and phase overview
  - L23 User-story traceability (`feature-spec.md` 2)
- L33 2. Phase 0: Core v1 data-capture prerequisites
- L47 3. Phase 1: Per-chat deterministic graph MVP
  - L53 3.1 Backend deliverables
  - L65 3.2 Frontend deliverables
  - L86 3.3 Dependencies and exit gate
- L95 4. Phase 2: Topic canonicalisation and per-chat insights summary
  - L101 4.1 Backend deliverables
  - L127 4.2 Frontend deliverables
  - L140 4.3 Eval & exit gate
- L150 5. Phase 3: Cross-chat graph, clustering, and all-chats insights
  - L156 5.1 Backend deliverables
  - L169 5.2 Frontend deliverables
  - L185 5.3 Eval & performance exit gate
- L192 6. Phase 4: Exploration polish and operations
- L206 7. Effort summary, dependencies, and risks
  - L208 7.1 Effort rollup
  - L219 7.2 Upstream dependencies
  - L232 7.3 Key risks and mitigations
  - L243 7.4 Feature flags and rollout
- L249 Open questions
- L255 Decisions needed

## `visualization.md` (166 lines)
- L7 1. Renderer recommendation
- L22 2. Layout and forces
- L35 3. Node and edge styling
- L51 4. Cluster colours
- L58 5. Interaction states
- L72 6. Performance limits and level of detail
- L99 7. Accessibility and the list view
- L118 8. Motion
- L134 9. Layout of the map screen
- L154 Open questions
- L161 Decisions needed

