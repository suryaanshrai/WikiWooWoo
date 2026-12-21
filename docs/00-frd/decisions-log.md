# Decisions log

Append-only. Each entry: date, decision, reason or source. Later entries override earlier ones; mark overridden entries instead of deleting them.

## 2026-12-21: planning session

| # | Decision | Notes |
|---|---|---|
| D-01 | Scope: live hosted multi-user service from day one. Docs depth: exhaustive. | User intends to deliver a live service right after implementation starts. |
| D-02 | Backend: Python, FastAPI + asyncio. | |
| D-03 | Prefer LangChain / LangGraph built-ins (checkpointer, interrupts, streaming, tool calling) over custom code for major choices. | Researched in `08-langgraph/`. |
| D-04 | Postgres is the primary DB for everything: runs, events, articles, chunks + embeddings (pgvector), LangGraph checkpoints (PostgresSaver), notification outbox. | User already runs Postgres on their server. |
| D-05 | Dev, tests and evals run Postgres + pgvector in local Docker. | Evals start from an empty DB. |
| D-06 | Auth: simple API keys; user identity derived from key. | No login / OAuth in v1. |
| D-07 | Concurrency: max 2 active runs per user + configurable global cap `GLOBAL_MAX_ACTIVE_RUNS` (default 2). Extra runs queue. | Deviation from problem statement NFR-1 (2 global) recorded in FRD. |
| D-08 | LLM providers: Anthropic Claude, Google Gemini, OpenAI. Selectable per stage and via `/eval --models`. | |
| D-09 | Embeddings via provider API, pluggable. Default chosen between Gemini and OpenAI by the performance doc. | |
| D-10 | Search / source: compare MediaWiki API, Tavily and other search APIs, Wikipedia MCP servers; recommend one. | `09-sources/`. |
| D-11 | Clarification: both modes, configurable. Interactive pauses the run (`awaiting_clarification`, LangGraph interrupt), releases slot, resumes on reply. Non-interactive answers with interpretations. | |
| D-12 | Notifications: deliver to a browser tab holding the run's SSE stream (in-app toast + OS Notification API, ACK marks delivered); otherwise email via SMTP. Mailpit for tests. Status visible in UI. | |
| D-13 | Collection: shared across runs and users, persistent across restarts. Reset command. | |
| D-14 | Continuation: resume from last checkpoint without re-spending budget. | |
| D-15 | Frontend: React + Vite. Prefer ready-made chat/agent UI building blocks (Open WebUI features, shadcn, libraries.dev/orbs, assistant-ui, LangGraph Agent Chat UI, Vercel AI Elements). | `03-frontend/`. |
| D-16 | UI design is a separate step: minimal, premium look; subtle animation everywhere; rich feel. | `10-ui-design/`. |
| D-17 | Evals: ~50 seed cases growing to ~150; smoke suite ~10; edge-case breadth and quality are top priority. | |
| D-18 | Eval judging: panel of Claude Code judge subagents (user's subscription), not provider APIs. API cost only for the pipeline under test. | |
| D-19 | Design review challenges the user's pipeline hard: compare against a single tool-using LangGraph agent loop. | |
| D-20 | Docs live in `docs/`, one folder per aspect. Many questions to the user are welcome; checkpoint after each wave. | |

## 2026-12-21: FRD open questions

| # | Decision | Notes |
|---|---|---|
| D-21 | Interactive clarification never times out. Paused run frees its slot and in-memory state (checkpoint only); user can reply any time and the run resumes. | Overrides design-review recommendation of a 15-min auto-assume. |
| D-22 | Failed fetches do not consume fetch budget (NFR-4). | Safeguard against loops pending, see checkpoint 1. |
| D-23 | Already-indexed articles are always reused; no re-fetch for freshness in v1. | FR-12. |
| D-24 | Keep durable per-user research history: questions, response summaries, run-to-article mappings, sub-questions, topics. Feeds new feature FR-16. | |
| D-25 | New feature FR-16 "Research map": Obsidian-style graph of a user's questions, articles, topics and answers, plus an LLM summary of what the user is exploring. Generated on request, per chat/run or across all of the user's runs. Gets its own doc folder `11-research-map/`. | Planned and documented now; implemented later. |
| D-26 | Collection reset (FR-13) is operator CLI only; refuses while runs are active unless `--force`. No HTTP endpoint. | |

## 2026-12-21: checkpoint 1 (wave 1: design review, LangGraph, sources)

| # | Decision | Notes |
|---|---|---|
| D-27 | Two answer modes: **fast** and **detailed**. User picks per question before submitting (not changeable after). Toggle shows tooltips: fast = quicker, less grounded; detailed = slower, better quality. | Detailed = design-review hybrid (research loop -> writer with claim-level JSON citations -> code validator -> judge). Fast = minimal flow: retrieve from collection, index article if missing, clarify if needed, answer. |
| D-28 | Indexing is identical for both modes (best available). Only retrieval/answering differ per mode. | |
| D-29 | Chats: a user has many chats; each chat holds many questions (runs). Chats segregate research topics. Runs belong to a chat. New requirement FR-17. | Feeds FR-16 research map (per chat or across chats). |
| D-30 | Fast-mode step set is decided by evals: candidates are clarification, code citation validator, lightweight judge, sub-question decomposition. Fast mode must still meet the problem statement minimally (citations, gaps, budget, progress, notification). Evals compare quality/cost/latency of fast vs detailed across models; if detailed wins on quality-per-cost, reconsider. | |
| D-31 | Judge: at most 1 revision loop, back to the research step, within remaining budget. | |
| D-32 | Chunking: section-first, then token-based split 300-450 tokens (max 512), 1-2 sentence overlap. | Replaces 512/50-char in diagram. |
| D-33 | Retrieval baseline: hybrid pgvector similarity + Postgres full-text (BM25-like) fused with RRF. LLM re-ranking is a candidate for detailed mode. Final retrieval strategy per mode chosen by evals (vector / FTS / hybrid / hybrid+rerank). | |
| D-34 | Failed fetches are free but capped at 3 per run; definitive failures (404, disambiguation, too large) are not retried for the same article. | Refines D-22. |
| D-35 | Detailed flow: clarification happens before any search (ambiguity judged from the question text). | Design review recommended after first search; user chose before. Choices may still be grounded with a cheap title/opensearch lookup, see open items. |
| D-36 | Runtime: open-source LangGraph (MIT) inside FastAPI. No Agent Server. Queue, slots, idempotency, SSE replay are our code. | `08-langgraph/adoption-plan.md`. |
| D-37 | Tracing: self-hosted Langfuse on the user's server (OBS-3). User content stays on our infrastructure. | Needs ClickHouse, Redis, S3-compatible storage; deployment doc sizes it. |
| D-38 | Retrieval searches the whole shared collection; any article cited is linked to the run and shown as "reused" if not fetched by it. | |
| D-39 | Live UX: everything streams. Each pipeline stage shows a plain-language headline; internal steps (agent reasoning, tool calls, retrieved passages) sit in collapsible drop-downs. The final answer text appears only after citation validation (no token streaming of the answer). | |
| D-40 | Concurrency: per-user 2, global cap configurable with target 50. Wikipedia access through one shared Postgres-backed limiter (3 concurrent, ~150/min) with collection reuse; UI shows "waiting for Wikipedia". Launch default global cap ~10, raised toward 50 as Wikimedia limits (OAuth / higher-limit request) and evals allow. Tavily (include_domains en.wikipedia.org) as a flagged search fallback. | Interpretation of user answer "all of these"; confirm at checkpoint 2. |
| D-41 | Per-run LLM spend cap USD 0.50; on hit, run finishes with gaps. | MU-2. |
| D-42 | No latency SLOs until the first eval baseline is measured. | |
| D-43 | Store raw article HTML gzipped in Postgres next to extracted sections. | |
| D-44 | Server: no PgBouncer; app connects with its own pools. Python 3.12. | |
| D-45 | Accept LangGraph agent defaults: checkpoint `durability="sync"`, AsyncConnectionPool, `setup()` in migrations; NFR-3 via Postgres budget ledger reserved before each external call with fixed keys; idempotent `run_events` table with SSE `Last-Event-ID` replay; raw pgvector SQL on own tables (no langchain-postgres); `with_structured_output(method="json_schema")` with flat all-required schemas; pin majors + lockfile, weekly upgrade gated by smoke evals; strict msgpack, primitive-only state. | |
| D-46 | Non-interactive ambiguous question with no clear winner: answer the top 2 meanings briefly, each cited, and invite resubmission. | FR-8. |
| D-47 | Provider choice is user-facing: per question the user picks Claude, Gemini or OpenAI; all stages (incl. runtime judge) use that provider's tiers. Evals may later define curated mixed-model presets per mode so users avoid configuration paralysis. | FR-15. |
| D-48 | Detailed mode decomposes into at most 3 sub-questions. | |
| D-49 | LangGraph checkpoints kept 30 days after run end, then pruned. Run events, answers, chats kept for history and research map. | |
| D-50 | Sources defaults (from `09-sources/`): Wikimedia Action API `generator=search` for search (intros, disambiguation flag, rev id in one call), revision-pinned Parsoid HTML for content, TextExtracts fallback; raw `httpx`, no MCP or wrapper library; proper User-Agent, no Wikimedia auth at launch; `selectolax` parser; infobox kept as its own section; tables as row lines (max 50 rows); figure captions dropped; long articles truncated in section order at 200k chars; title lookups free but capped at 3 per run. | Agent recommendations accepted by default; override any. |

## 2026-12-21: index freshness and inactivity (user, mid-wave 2)

| # | Decision | Notes |
|---|---|---|
| D-51 | Indexed content expires after 7 days (`INDEX_TTL`, default 7d). A background job (nightly + on startup) purges chunks, embeddings, sections and raw HTML of expired articles. Retrieval also filters out expired chunks so stale content is never used even before the job runs. A slim article record (page_id, title, URL, rev_id, ingested_at, purged_at) is kept for history. Articles linked to non-terminal runs are never purged. | **Overrides D-23** (always reuse) and limits D-43 (raw HTML kept only until expiry). Re-asking after expiry means a new fetch (costs budget). |
| D-52 | Citations snapshot the cited passage text + article title + URL (with section anchor) + rev_id at answer time, so past answers and the research map stay intact after purge. | FR-4, FR-16. |
| D-53 | Runs paused for clarification expire after inactivity (`CLARIFICATION_TTL`, default 3h). The run ends in a terminal state with reason `inactivity_timeout`, its checkpoint is released, a notification is sent (FR-6), and the chat shows "ended due to inactivity". | **Overrides D-21** (never times out). Whether the chat itself becomes read-only or accepts new questions: pending confirmation (proposed: chat stays usable, only the run ends). |

## 2026-12-21: auth, deployment, research map (pre wave 3)

| # | Decision | Notes |
|---|---|---|
| D-54 | Auth: open self-registration with email + password (argon2), email verification link required before any run. Password reset flow. Client-server calls use bearer tokens (short-lived access token + refresh). Users may also create personal API tokens in settings for external senders (FR-1). | **Overrides D-06** (operator-issued API keys only). Verified email is the fallback notification address (FR-10). |
| D-55 | Abuse guardrails day one: email verification required; daily per-user run quota (configurable, e.g. 20/day); global daily LLM spend cap that pauses new runs and alerts the operator. No CAPTCHA at launch. | MU-2, SEC-5. |
| D-56 | Deployment: Linux VPS with Docker (Compose). Served on a subdomain of the user's existing site behind its existing reverse proxy (HTTPS required for OS notifications). | `07-deployment/`. |
| D-57 | Research map graph nodes: chats, questions, cited articles, LLM-extracted topics/concepts, key answer claims. | FR-16, `11-research-map/`. |
| D-58 | UI themes: light + dark, follows system preference, with toggle. Visual references: Linear, Perplexity, Vercel/Geist, Arc/Raycast. | `10-ui-design/`. |
| D-59 | `/eval` network mode: live Wikipedia + live pipeline LLMs for progressive/new cases; regression suite replays recorded Wikipedia + LLM cassettes (deterministic, zero cost). | `06-evals-tests/`. |
| D-60 | Judge calibration: Claude drafts labels + rationale for ~20 cases; user reviews and corrects; judge panel calibrated against user labels. | EVAL-3. |

## 2026-12-21: checkpoint 2 (architecture)

| # | Decision | Notes |
|---|---|---|
| D-61 | Users choose only the answer mode (fast / detailed). They do not pick an LLM provider. Operator config sets provider + model per stage per mode, using presets derived from evals (may mix providers). Runtime judge model is part of the preset. | **Overrides D-47.** |
| D-62 | One operator-chosen embedding model (Gemini or OpenAI, picked by performance doc) for the whole shared collection. | Refines D-09. |
| D-63 | Wikipedia load: accept "waiting for Wikipedia" queueing at peak; when limiter wait exceeds a threshold, discovery (search only) falls back to Tavily restricted to en.wikipedia.org; fetches always use Wikimedia. | Refines D-40. |
| D-64 | Streaming through the existing reverse proxy: docs ship config snippets (nginx / Caddy / Traefik: no buffering, long timeouts) and the app self-tests streaming at startup and warns. | |
| D-65 | Fast mode: both clarification timing and whether the code citation validator runs are decided by evals (D-30 stands). FR-4 compliance of fast mode must be proven by evals. | Architecture recommended validator always on; user deferred to evals. |
| D-66 | Resumed run (after clarification reply) keeps its original queue place. After inactivity expiry the chat stays usable. Expiry reminder before `CLARIFICATION_TTL`: browser notification only, never email. Run time limits: fast 5 min, detailed 15 min (REL-5). | |
| D-67 | Global daily spend cap hit: new submissions rejected (503, "paused until 00:00 UTC"), operator alerted. | D-55. |
| D-68 | LLM provider down / rate-limited: fall back across providers via an operator-configured fallback chain per stage. | |
| D-69 | Browser auth for live stream: fetch-based streaming with `Authorization: Bearer`; access tokens live 10 min with silent refresh. | ADR-012. |
| D-70 | Architecture defaults accepted: browser notification to any open tab of the user; no notification on user cancel; inactivity = `cancelled` + reason `inactivity_timeout`; 3h limit not extended by activity; submit to archived chat = 409; passages snapshotted at retrieval (`run_evidence`) and at answer; single-article purge CLI; collection + checkpoints excluded from logical backups; reuse does not extend expiry; no per-user spend cap at launch; Postgres RLS later, cross-user isolation tests now; abuse playbook ready (email-domain allowlist / invite codes, then CAPTCHA); password reset keeps personal tokens and emails user; ADR-004 (Postgres queue, serialized admission), ADR-009 (api + worker processes, elected maintenance worker), ADR-010 (claim-row ingestion dedupe), ADR-012 confirmed. | |

## 2026-12-21: checkpoint 3 (wave 3: backend, frontend, UI, performance, evals, deployment, research map)

| ID | Decision | Reason / source |
|---|---|---|
| D-71 | Production VPS is the user's existing box: 2 vCPU / 8 GB RAM, shared with the existing site and Postgres. Overrides the 8 vCPU / 16 GB recommendation in `05-performance/budgets-and-slos.md` and `07-deployment/topology.md`. App is I/O bound (LLM, Wikipedia, embedding APIs), so it fits; nothing heavy runs on the box. | User. |
| D-72 | Tracing uses Langfuse Cloud (free tier) instead of self-hosted Langfuse. Overrides D-37 hosting; same SDK. Redact user emails and tokens before export (SEC-4). Self-hosted Langfuse questions (own DB, operator access, ClickHouse/MinIO retention, Langfuse backups) are void. | Self-hosted Langfuse v3 needs ~4 vCPU / 16 GB; does not fit D-71. |
| D-73 | Prometheus + Grafana do not run on the VPS (checkpoint-3 05-performance #11 option a, 8 GB branch): leader-based Postgres alerts via `OPS_WEBHOOK_URL` / email; remote collector optional later. | D-71. |
| D-74 | `GLOBAL_MAX_ACTIVE_RUNS` launches at 10 (confirms D-40 launch value). Raising above 10 needs the M6 load test on the real box plus provider tier capacity. | User; gate = checkpoint-3 05-performance #3 (a). |
| D-75 | Rollout: operator private smoke test, then `REGISTRATION_MODE=open` directly (no invite-only beta). | User; overrides checkpoint-3 07-deployment #15 recommendation. |
| D-76 | CAPTCHA fully implemented in v1: Cloudflare Turnstile on registration (and password reset), verified server-side, enabled at launch, with a kill switch flag. | User: "if we are going to implement captchas, then better implement them fully". Interpretation: build and enable, not a dormant hook. |
| D-77 | UI: signature move = evidence trace (marker-yellow claim/passage/source/timeline/map link); accent = reference blue (OKLCH hue 262); Geist Sans everywhere, answer 16/26 px; Ctrl/Cmd+K command palette in v1; failed-run "Try again" prefills the composer. | User. |
| D-78 | All other checkpoint-3 questions take the doc's recommended option (`checkpoint-3-questions.md`), for 03-frontend, 10-ui-design, 02-backend, 06-evals-tests, 05-performance, 07-deployment, 11-research-map. Where a recommendation assumed 16+ GB RAM or self-hosted Langfuse, D-71..D-73 win. | User: accept defaults for all sections. |
| D-79 | Spec conflicts C-1..C-7 (`spec/README.md` section 20) take the recommended option: `WIKIMEDIA_RATE_PER_MIN=150`; env var `WIKIMEDIA_USER_AGENT_CONTACT`; `/v1/_selftest/stream` ticks at 0/2/4 s; worker metrics port 9091; gauge `wk_email_outbox_backlog{status}`; full `07-deployment/` CLI surface with `users` (plural); Tavily hits resolved to `page_id`/`rev_id` at Wikimedia fetch time. Overrides the losing doc text. | User: accept all recommended. |
| D-80 | Email verification is off for now: `EMAIL_VERIFICATION_ENABLED=false` (default). Registration creates an active account and signs in directly; run-finished emails go to unverified addresses. `email_verified_at` stays NULL, so turning the flag on gates those accounts again. Overrides the verified-email requirement wherever docs state it. | User asked to disable it for now. Known risk while off: anyone can register an address they do not own and it can receive run-finished mail. |
| D-81 | UI redesign, direction lock in `frontend/design/art-direction.md`: "blue link, yellow marker". Overrides D-77 on type (Libertinus serif for research content, Geist Sans for controls; answer 20/32 px instead of 16/26) and on the neutral grey tokens and marker values (now `frontend/src/styles/tokens.css`). Keeps the evidence trace, blue accent, command palette and Try again prefill. | User asked for a premium, more expressive UI (2026-12-22); user confirmed Libertinus for research text (2026-12-22). |
| D-82 | Email verification is on by default again: `EMAIL_VERIFICATION_ENABLED=true`. The flag stays for local use. Overrides D-80. | User: without it, anyone can register an address they do not own and send it run-finished mail. |
| D-83 | Eval harness fixes: judges see whole passages and must return `bundle_key`; incomplete judging, crashed runs and a significant Q drop fail the report; `completed` accepts `completed_with_gaps`; `must_not_claim` is judged by meaning only; concurrency, isolation and crash cases moved to backend tests; `--record` and `--concurrency` removed (they did nothing); cases live only in `evals/cases/` (was `cases.draft.yaml`). Scores from rubric v1.0.0 are not comparable. | User: fix the eval review findings. |
| D-84 | At most 2 research runs are active at once across the whole service, as the problem statement says. `GLOBAL_MAX_ACTIVE_RUNS` defaults to 2 and the app refuses to start with more. Extra runs queue. Runs waiting for a clarification are not active. Overrides D-07 (configurable above 2), D-40 and D-74 (10 at launch, 50 later). | User: follow the problem statement strictly. |
| D-85 | Queue order: users with fewer active runs go first, then the oldest run. The shown queue position uses the same order. | With a cap of 2, plain age order let one user take every free slot. Refines D-07. |
| D-86 | An operator `spend-cap set` applies until 00:00 UTC, then the configured cap is back. | Before, the command had no effect. Refines D-67. |
| D-87 | Fast mode does one extra round (search, read, rewrite) when its draft misses something the question asked for. Round one reads at most 2 articles so a fetch is left, unless 3 subjects are compared. A complete draft costs the same as before. | The problem statement asks the assistant to look for another article when evidence is not enough. Refines D-30. |
