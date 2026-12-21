# Outline of 02-backend/ (generated; do not edit)

Read slices with offset = L-number.

## `agent-and-tools.md` (406 lines)
- L9 1. Runtime architecture and two modes (ADR-001, D-27, D-36)
  - L16 1.1 Fast-mode graph
  - L42 1.2 Detailed-mode graph
- L67 2. State schema (primitive-only, strict msgpack, D-45)
- L137 3. Clarification and interrupts (FR-7, FR-8, D-11, D-35, D-46, D-53)
  - L139 3.1 Ambiguity detection before search (detailed mode, D-35)
  - L147 3.2 Interactive pause (`clarify` node, FR-7)
  - L175 3.3 Non-interactive ambiguity (FR-8, D-46)
- L181 4. Budget ledger and cost cap integration (NFR-3, NFR-4, D-34, D-41, ADR-005)
- L198 5. Tool schemas and contracts (SEC-3, `09-sources/`)
  - L202 5.1 `search_wikipedia`
  - L215 5.2 `lookup_titles` (free, max 3/run, D-50)
  - L220 5.3 `fetch_article`
  - L229 5.4 `retrieve_passages`
  - L235 5.5 `finish_research`
- L240 6. Prompt outlines and prompt-injection guards (SEC-3)
- L266 7. Claim-level answer JSON schema (FR-4, D-52, D-57)
- L300 8. Code citation validator algorithm (FR-4, D-39, D-52, D-65)
- L371 9. Gaps taxonomy and terminal status decision (`completed` vs `completed_with_gaps`)
- L391 Open questions
- L397 Decisions needed

## `api-contracts.md` (513 lines)
- L9 1. General conventions
  - L11 1.1 Base URL, versioning, content types, and OpenAPI
  - L20 1.2 Authentication and scopes (SEC-1, D-54, D-69)
  - L32 1.3 Standard error envelope and status codes
  - L59 1.4 Rate-limit and caching headers (SEC-5)
  - L70 1.5 Pagination
- L84 2. Endpoint summary
- L120 3. Auth, profile, and personal tokens (D-54, SEC-1)
  - L122 3.1 Auth routes
  - L135 3.2 User profile and settings
  - L167 3.3 Personal API tokens (FR-1, D-54)
- L179 4. Chats (FR-17, D-29, D-70)
- L192 5. Runs (FR-1, FR-7, FR-8, FR-11, FR-14, FR-18, NFR-1..4)
  - L194 5.1 Submit a run: `POST /v1/runs`
  - L255 5.2 List runs: `GET /v1/runs`
  - L259 5.3 Get run detail: `GET /v1/runs/{run_id}`
  - L339 5.4 Reply to clarification: `POST /v1/runs/{run_id}/clarification` (FR-7, D-53, D-66)
  - L365 5.5 Cancel a run: `POST /v1/runs/{run_id}/cancel` (FR-14, D-70)
  - L376 5.6 Acknowledge a notification: `POST /v1/notifications/{notification_id}/ack` (FR-9, REL-4)
- L386 6. Streaming endpoints (SSE) (FR-5, FR-9, FR-19, ADR-006, ADR-012, D-39, D-69)
  - L404 6.1 Run event stream: `GET /v1/runs/{run_id}/events`
  - L453 6.2 User signal stream: `GET /v1/stream`
- L474 7. Research map endpoints (FR-16, D-25, D-57)
- L488 8. Health, readiness, and proxy self-test (OPS-3, D-64)
- L498 Open questions
- L504 Decisions needed

## `indexing-and-retrieval.md` (319 lines)
- L9 1. End-to-end ingestion pipeline (D-28)
- L28 2. Extraction and chunking specification (D-32, D-50, `09-sources/extraction.md`)
  - L30 2.1 Parsoid extraction rules (CPU-bound -> `asyncio.to_thread`)
  - L42 2.2 Section-first token chunking (D-32)
- L63 3. Embeddings and pgvector storage (D-62, `embeddings-benchmark-plan.md` 4)
  - L65 3.1 Storage format: `halfvec(1536)`
  - L71 3.2 DDL sketch for collection tables
- L107 4. Claim-row deduplication and waiting protocol (NFR-2, ADR-010)
- L168 5. 7-day TTL, nightly purge, and reset (FR-13, FR-20, D-26, D-51, D-70)
- L198 6. Pluggable retrieval strategies (D-33, D-38, `embeddings-benchmark-plan.md` 3)
  - L221 6.1 Exact Hybrid RRF SQL (`R3`) with pgvector iterative scan
  - L276 6.2 Neighbour expansion SQL (`R4`)
- L292 7. `run_evidence` snapshots and purge safety (D-52, ADR-011)
- L304 Open questions
- L310 Decisions needed

## `llm-providers.md` (234 lines)
- L9 1. Design principles
- L15 2. Operator preset configuration (`config/model-presets.yaml`)
- L103 3. Model factory (`init_chat_model`) and provider quirks (`pitfalls.md` 7)
  - L113 3.1 Structured output discipline (D-45, `pitfalls.md` 7)
- L126 4. Cross-provider fallback chain and circuit breaker (D-68, ADR-015)
- L151 5. Prompt caching discipline (`../05-performance/optimizations.md` 3.2)
- L157 6. Token and cost accounting (`cost-guardrails.md` 5, OBS-2)
  - L159 6.1 Extended `llm_usage` schema (mutually exclusive buckets)
  - L173 6.2 Provider `usage_metadata` normalizer
  - L183 6.3 Pre-call reservation and settlement transaction
- L190 7. Timeouts, retries, and concurrency semaphores (REL-3, `pitfalls.md` 5.3–5.4, D-78)
- L202 8. Embedding provider wrapper (D-09, D-62)
- L212 9. Tracing integration (OBS-3, D-72, ADR-008)
- L220 Open questions
- L225 Decisions needed

## `notifications.md` (231 lines)
- L9 1. Design overview
- L31 2. Which run outcomes notify
- L42 3. Browser delivery, multi-tab coordination, and ACK (FR-9, D-70)
  - L44 3.1 Delivery to any open tab (D-70)
  - L54 3.2 Client ACK and race handling
  - L79 3.3 OS Notification payload contract (FR-9)
- L106 4. Clarification expiry reminder (D-66, FR-21)
- L113 5. SMTP fallback and outbound email dispatcher (FR-10, D-54, REL-3, REL-4)
  - L115 5.1 Browser-deadline escalator (maintenance leader, every 5 s)
  - L137 5.2 Email worker loop (all workers, every 5 s)
  - L172 5.3 Retry backoff schedule
- L185 6. Email catalogue and security rules (D-54, D-70, T13)
- L200 7. Local development and test delivery (D-12, D-05)
- L205 8. Metrics and observability (OBS-1, OBS-2, OPS-3)
- L216 Open questions
- L222 Decisions needed

## `project-layout.md` (291 lines)
- L9 1. Repository and Python package layout
- L110 2. Pinned dependencies (`backend/pyproject.toml`, Python 3.12)
  - L114 2.1 Runtime dependencies
  - L147 2.2 Dev and test dependencies
  - L151 2.3 Explicitly excluded packages
- L155 3. Configuration and environment variables (`config/app.env` + `WK_SECRETS_DIR`)
  - L159 3.1 Required settings (startup refuses if missing or invalid)
  - L180 3.2 Optional settings and defaults
- L213 4. Local development Docker Compose (`compose.dev.yaml`, D-05, D-12)
- L253 5. CLI command reference (`wikiwoowoo`)
- L276 Open questions
- L282 Decisions needed

