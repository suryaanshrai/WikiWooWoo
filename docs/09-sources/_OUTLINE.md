# Outline of 09-sources/ (generated; do not edit)

Read slices with offset = L-number.

## `comparison.md` (184 lines)
- L7 1. What we need from a source
- L16 2. Options at a glance
- L36 3. Wikimedia native APIs (A to E)
  - L38 3.1 Measured behaviour (2026-12-21, single client, from the docs author's machine)
  - L57 3.2 Policy, limits and etiquette (applies to A, B, C, D)
  - L71 3.3 Endpoint status in December 2026
  - L82 3.4 Native features that matter for this project
- L96 4. Third-party search and extraction (F to M)
- L113 5. MCP servers and Python libraries (N, O)
- L127 6. Master comparison
- L146 7. Summary
- L154 Open questions
- L161 Decisions needed

## `extraction.md` (246 lines)
- L7 1. Decision
- L21 2. Parsoid HTML structure we rely on
- L44 3. What to keep and what to drop
- L66 4. Section hierarchy and anchors (FR-4)
- L75 5. Size limits for very long articles
- L89 6. Output schema
- L145 7. Illustrative extractor (not run; shows the approach)
- L204 8. Failure handling during extraction (NFR-4)
- L214 Open questions
- L221 Decisions needed

## `recommendation.md` (295 lines)
- L7 1. Decision
  - L24 Alternatives considered
- L37 2. Flow
- L70 3. HTTP client rules (all Wikimedia calls)
- L88 4. What a "search" is (NFR-3)
- L136 5. What a "fetch" is (NFR-3, FR-12)
- L169 6. Redirects, disambiguation, revision id, canonical URL
- L192 7. Caching and reuse (FR-12, NFR-2)
- L204 8. Error taxonomy and visible events (NFR-4, FR-5, REL-3)
- L233 9. Security notes (SEC-3, SEC-4)
- L239 10. Configuration
- L254 Open questions
- L260 Decisions needed

