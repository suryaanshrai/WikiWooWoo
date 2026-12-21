# Outline of 01-architecture/ (generated; do not edit)

Read slices with offset = L-number.

## `ADR-001-hybrid-two-mode-orchestration.md` (41 lines)
- L5 Context
- L9 Decision
- L20 Consequences
- L27 Alternatives
- L35 Open questions
- L39 Decisions needed

## `ADR-002-postgres-for-everything.md` (34 lines)
- L5 Context
- L9 Decision
- L13 Consequences
- L20 Alternatives
- L28 Open questions
- L32 Decisions needed

## `ADR-003-oss-langgraph-in-fastapi.md` (34 lines)
- L5 Context
- L9 Decision
- L13 Consequences
- L20 Alternatives
- L28 Open questions
- L32 Decisions needed

## `ADR-004-postgres-run-queue.md` (34 lines)
- L5 Context
- L9 Decision
- L13 Consequences
- L20 Alternatives
- L28 Open questions
- L32 Decisions needed

## `ADR-005-budget-and-cost-ledger.md` (36 lines)
- L5 Context
- L9 Decision
- L16 Consequences
- L22 Alternatives
- L30 Open questions
- L34 Decisions needed

## `ADR-006-sse-run-events.md` (39 lines)
- L5 Context
- L9 Decision
- L17 Consequences
- L24 Alternatives
- L33 Open questions
- L37 Decisions needed

## `ADR-007-notification-outbox.md` (36 lines)
- L5 Context
- L9 Decision
- L16 Consequences
- L22 Alternatives
- L30 Open questions
- L34 Decisions needed

## `ADR-008-langfuse-self-hosted.md` (34 lines)
- L5 Context
- L9 Decision
- L13 Consequences
- L20 Alternatives
- L28 Open questions
- L32 Decisions needed

## `ADR-009-process-model.md` (33 lines)
- L5 Context
- L9 Decision
- L13 Consequences
- L19 Alternatives
- L27 Open questions
- L31 Decisions needed

## `ADR-010-ingestion-claim-lease.md` (33 lines)
- L5 Context
- L9 Decision
- L13 Consequences
- L19 Alternatives
- L27 Open questions
- L31 Decisions needed

## `ADR-011-index-ttl-and-snapshots.md` (36 lines)
- L5 Context
- L9 Decision
- L15 Consequences
- L22 Alternatives
- L30 Open questions
- L34 Decisions needed

## `ADR-012-bearer-auth-and-fetch-sse.md` (38 lines)
- L5 Context
- L9 Decision
- L18 Consequences
- L24 Alternatives
- L32 Open questions
- L36 Decisions needed

## `ADR-013-clarification-inactivity-expiry.md` (37 lines)
- L5 Context
- L9 Decision
- L18 Consequences
- L23 Alternatives
- L31 Open questions
- L35 Decisions needed

## `ADR-014-postgres-wikipedia-limiter.md` (39 lines)
- L5 Context
- L9 Decision
- L17 Consequences
- L24 Alternatives
- L33 Open questions
- L37 Decisions needed

## `ADR-015-operator-model-presets-and-fallback.md` (40 lines)
- L5 Context
- L9 Decision
- L18 Consequences
- L25 Alternatives
- L33 Open questions
- L38 Decisions needed

## `README.md` (29 lines)
- L23 Open questions
- L27 Decisions needed

## `concurrency-and-budgets.md` (357 lines)
- L7 1. Contended resources
- L20 2. Slot scheduler (NFR-1, D-07, D-40)
  - L22 2.1 Rule
  - L26 2.2 Admission transaction
  - L58 2.3 Fairness and starvation
  - L67 2.4 Queue positions
  - L86 2.5 Slot release paths
- L98 3. Clarification pause and slots (FR-7, D-11, D-53)
- L110 4. Article ingestion: dedupe, waiting, purge races (NFR-2, FR-12, FR-20, D-51)
  - L112 4.1 Claim protocol
  - L150 4.2 Waiting for another run's ingestion
  - L160 4.3 Reuse and the 7-day TTL (FR-12, D-51)
  - L166 4.4 Purge vs in-flight work
- L179 5. Budget ledger (NFR-3, NFR-4, D-34, D-45, ADR-005)
  - L181 5.1 Semantics
  - L192 5.2 Fetch reservation with failed-fetch cap (D-22, D-34)
  - L215 5.3 Resume safety
  - L226 5.4 Visibility (NFR-3, FR-5)
- L230 6. Cost caps (D-41, D-55, MU-2)
  - L232 6.1 Per-run cap: USD 0.50
  - L245 6.2 Global daily spend cap (D-55)
  - L253 6.3 Per-user daily run quota (D-55, MU-2)
- L257 7. Wikipedia limiter (D-40, D-50, REL-3)
  - L259 7.1 Design
  - L273 7.2 Capacity math (estimates)
- L282 8. LLM provider rate limits (REL-3)
- L292 9. Postgres connections (D-44)
- L307 10. Timeouts and retries (REL-3, REL-5)
- L327 Open questions
- L335 Decisions needed
  - L349 Resolved at checkpoint 2

## `multi-user-and-security.md` (272 lines)
- L7 1. Identity model (D-54)
- L18 2. Account flows
  - L20 2.1 Register and verify
  - L49 2.2 Password reset
  - L53 2.3 Sign in, refresh, sign out
  - L80 2.4 Personal API tokens (FR-1 external senders)
- L88 3. Tokens
  - L90 3.1 Access token format
  - L98 3.2 Revocation and status checks
  - L102 3.3 Browser storage and CSRF
- L112 4. SSE authentication (FR-5, FR-9)
- L129 5. Data isolation (MU-1)
- L148 6. Rate limits and quotas (SEC-5, MU-2, D-55)
- L173 7. Input validation (SEC-2)
- L194 8. Prompt-injection defenses (SEC-3)
- L213 9. Secrets (SEC-4)
- L227 10. Threat model
- L253 Open questions
- L260 Decisions needed
  - L264 Resolved at checkpoint 2

## `overview.md` (597 lines)
- L20 1. Summary
- L30 2. System context
- L60 3. Containers
- L102 4. Components
- L169 5. Process model
  - L171 5.1 Recommendation
  - L189 5.2 How work is dispatched: Postgres queue (recommended)
- L202 6. Graph shapes per mode (summary)
- L237 7. Data and event flow
  - L239 7.1 Write paths
  - L252 7.2 Read paths
  - L257 7.3 SSE fan-out across processes
  - L292 7.4 Two streams per browser tab
  - L303 7.5 Reverse proxy requirements for SSE (user's existing proxy, D-56)
- L316 8. Key sequences
  - L318 8.1 Submit, including the duplicate `request_id` race (FR-1, NFR-2)
  - L351 8.2 Fast-mode run
  - L394 8.3 Detailed-mode run
  - L430 8.4 Clarification pause, resume after hours, and inactivity expiry (FR-7, FR-21, D-53)
  - L466 8.5 Notification: browser ACK vs email fallback (FR-6, FR-9, FR-10, REL-4)
  - L499 8.6 Crash and resume (REL-2)
  - L524 8.7 Cancel (FR-14)
  - L551 8.8 Deploy drain (REL-2, OPS-1)
- L555 9. Configuration (architecture-level)
- L577 Open questions
- L585 Decisions needed
  - L589 Resolved at checkpoint 2

## `persistence-and-recovery.md` (722 lines)
- L9 1. Schema overview
- L60 2. Extensions and conventions
- L68 3. Tables (draft DDL)
  - L70 3.1 Identity (D-54, SEC-1)
  - L139 3.2 Conversation
  - L226 3.3 Live progress
  - L260 3.4 Budgets (ADR-005)
  - L301 3.5 Shared collection (FR-2, FR-12, FR-20, D-32, D-43, D-51)
  - L387 3.6 Run-to-collection links and evidence snapshots (D-38, D-52, ADR-011)
  - L424 3.7 Results and research map (FR-4, FR-11, FR-16, D-52, D-57)
  - L495 3.8 Delivery (FR-6, FR-9, FR-10, REL-4, D-54)
  - L536 3.9 Limits and operations
  - L562 3.10 LangGraph checkpoint tables
- L566 4. Migrations (Alembic)
- L579 5. Idempotency and recovery
  - L581 5.1 Idempotency map
  - L598 5.2 Crash recovery procedure (REL-2)
  - L616 5.3 Paused runs after a deploy
- L620 6. Retention and background jobs
  - L641 6.1 Index purge procedure (D-51, FR-20)
- L668 7. Collection reset (FR-13, D-26)
- L689 8. Backup implications (OPS-2)
- L704 Open questions
- L711 Decisions needed
  - L715 Resolved at checkpoint 2

## `state-machine.md` (259 lines)
- L7 1. Model: coarse status, phase, reasons
- L20 2. Run state machine
  - L22 2.1 Diagram
  - L43 2.2 Allowed transitions
  - L64 2.3 Terminal reasons
  - L85 2.4 Invariants
- L103 3. Stage headlines (FR-19, D-39)
- L134 4. Clarification sub-state
- L155 5. Notification sub-state (FR-6, FR-9, FR-10, REL-4)
- L190 6. Article (collection) state (FR-12, FR-20, NFR-2)
- L208 7. Chat lifecycle (FR-17)
- L227 8. User account state (D-54)
- L241 Open questions
- L247 Decisions needed
  - L251 Resolved at checkpoint 2

