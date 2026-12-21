# Frontend testing strategy

Status: draft v0.1 (2026-12-21). Owner: frontend (`docs/03-frontend/`).

Requirements: FR-1, FR-4, FR-5, FR-6, FR-7, FR-8, FR-9, FR-10, FR-11, FR-14, FR-16, FR-17, FR-18, FR-19, FR-20, FR-21, NFR-1, NFR-2, NFR-3, NFR-4, REL-2, REL-4, SEC-1, SEC-2, SEC-3, MU-1. Decisions: D-12, D-15, D-39, D-52, D-53, D-54, D-58, D-61, D-66, D-67, D-69, D-70.

Related docs: `stack.md`, `screens.md`, `skills-and-tooling.md`, `../07-deployment/reverse-proxy.md` (7), `../10-ui-design/tokens.md` (3.3). (Aligns with `06-evals-tests/test-strategy.md` when written.)

## 1. Testing pyramid

```mermaid
flowchart TB
  E2E["Playwright E2E + Axe + Mailpit<br/>~15–20 critical browser journeys against real FastAPI + Postgres + Mailpit"]
  INT["Component & Stream Integration<br/>Vitest + React Testing Library + MSW v2 (REST + SSE streams)"]
  UNIT["Pure Unit Tests<br/>Vitest: SSE parser, refresh lock, notification dedupe, claim renderer XSS, reducers"]
  STAT["Static Gates<br/>tsc --noEmit, ESLint + jsx-a11y, OpenAPI type diff"]
  STAT --> UNIT --> INT --> E2E
```

| Layer | Runner & tools | Speed target | Runs on | What it proves |
|---|---|---|---|---|
| Static | `tsc`, ESLint (`eslint-plugin-jsx-a11y`), Prettier, `openapi-typescript` diff | <15 s | Every commit / PR | Type safety, API contract alignment, static a11y rules |
| Unit | Vitest (`node` / `jsdom`) | <5 s | Every commit / PR | Deterministic edge cases in SSE parsing, multi-tab locks, dedupe, XSS neutralization |
| Component + MSW | Vitest + React Testing Library + `@testing-library/user-event` + MSW v2 | <25 s | Every PR | Every screen state (loading/empty/error/streaming/clarification/gaps/map list) without a backend |
| E2E + A11y + CSP | Playwright + `@axe-core/playwright` + Mailpit | <3 min | PR merge & nightly | Full auth + refresh rotation + live SSE replay + OS notifications + email fallback + WCAG 2.2 AA + zero CSP violations |

## 2. Unit tests (Vitest)

Pure TypeScript modules under `src/lib/` are tested exhaustively without DOM overhead:

| Module | Required test cases |
|---|---|
| `lib/sse/parser.ts` | Multi-byte UTF-8 characters split mid-sequence across `ReadableStream` chunks; `\r\n` vs `\n` vs `\r` line endings; multi-line `data:` concatenation; `:keepalive` comments resetting watchdog without emitting events; `id:` tracking (`lastEventId`); `retry:` override; `event: reauth` dispatch; malformed JSON payload handled cleanly without crashing the stream loop. |
| `lib/sse/fetchStream.ts` | Sends `Authorization: Bearer` and `Last-Event-ID`; reconnects immediately on `event: reauth` after forcing token refresh; exponential backoff with jitter on 5xx/network drop; aborts and reconnects after 35 s stall watchdog; falls back to polling on `429 too_many_streams`; pauses when `navigator.onLine === false` and resumes on `online`; closes cleanly on terminal event or `AbortSignal`. |
| `lib/auth/refreshLock.ts` | Two concurrent callers in one tab share a single `POST /v1/auth/refresh`; simulated two-tab race via `navigator.locks` + `BroadcastChannel` issues exactly **one** refresh call and shares the new token (preventing refresh reuse-detection lockout, `multi-user-and-security.md` 2.3); logout broadcast clears tokens in sibling tabs; `X-WK-CSRF: 1` header always present. |
| `lib/notifications/coordinator.ts` | Duplicate `notification_id` arriving on both run stream and user stream triggers only **one** OS notification and **one** `POST /v1/notifications/{id}/ack`; ring buffer prunes entries >10 min old; ACK retries up to 3x on transient 5xx; `clarification.reminder` deduplicates by `run_id` and never POSTs ACK. |
| `features/runs/runEventStore.ts` | Replaying overlapping `seq` ranges (e.g., REST snapshot up to `seq 10` followed by SSE `seq 9..15`) produces a strictly ordered, gap-free, duplicate-free timeline; secondary deduplication by `event_key`; folding timeline on `run.finished`. |
| `features/runs/answerSanitizer.ts` | Prompt-injection payloads inside passage text, claim text, titles, or agent rationale (`<script>`, `<img src=x onerror=...>`, `![](https://evil.example/leak)`, `[click](javascript:alert(1))`) render strictly as harmless literal text; citation URLs not starting with `https://en.wikipedia.org/` are refused (SEC-3, T10). |
| `features/chats/requestId.ts` | Same `request_id` reused across network retries for an in-flight submit; new `request_id` minted after `201`, after editing, or on "Ask again" / "Try again". |

## 3. Component & stream integration tests (Testing Library + MSW v2)

### 3.1 Mocking SSE streams with MSW v2
MSW v2 intercepts `fetch()` natively in Node/Vitest (`setupServer`) and returns real `ReadableStream` responses with `Content-Type: text/event-stream`, letting us test the actual `fetchStream` parser, headers, reconnects, and React rendering end-to-end in milliseconds.

Illustrative handler pattern (not final implementation):

```ts
// Illustrative MSW v2 SSE stream helper
import { http, HttpResponse } from 'msw';

export function mockRunStream(runId: string, events: Array<{ seq: number; type: string; data: unknown }>) {
  return http.get(`/v1/runs/${runId}/events`, ({ request }) => {
    const auth = request.headers.get('authorization');
    if (!auth?.startsWith('Bearer ')) {
      return new HttpResponse(null, { status: 401 });
    }
    const lastId = Number(request.headers.get('last-event-id') ?? '0');
    const encoder = new TextEncoder();

    const stream = new ReadableStream({
      start(controller) {
        for (const ev of events.filter((e) => e.seq > lastId)) {
          controller.enqueue(
            encoder.encode(`id: ${ev.seq}\nevent: ${ev.type}\ndata: ${JSON.stringify(ev.data)}\n\n`)
          );
        }
        controller.close();
      },
    });

    return new HttpResponse(stream, {
      headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' },
    });
  });
}
```

### 3.2 Component test coverage matrix

| Component / Flow | Scenarios asserted |
|---|---|
| Auth forms (`Login`, `Register`, `Verify`, `Reset`) | Client validation (password 10–128 chars), generic `401` & `202` anti-enumeration copy, URL token scrubbing on `/verify` and `/reset-password`, `429` feedback, unverified banner + resend cooldown. |
| `Composer` + `ModeToggle` | Fast/Detailed toggle tooltips accessible on hover & keyboard focus; no provider picker present (D-61); character counter near 2,000; disabled states (`unverified`, `archived`, `503 service_capacity_reached`); `429 daily_quota_exceeded` message; `request_id` stable on retry. |
| `RunTimeline` + `BudgetMeter` | Headlines render in order; detail rows collapsed by default (D-39) and toggle open; reused articles show free badge (FR-12); failed fetches show reason + `max 3` cap (D-34, NFR-4); `waiting_wikipedia` + Tavily fallback note (D-63); queue position 3 exact variants; auto-folds on finish. |
| `ClarificationCard` + Inactivity | Option selection + optional free text (1–200 chars); expiry countdown; `202` transitions back to queued; `409 run_expired` switches to inactivity-ended state with **Ask again** prefilling composer in same chat (D-66). |
| `AnswerView` + `CitationPopover` + `SourcesRail` + `GapsCallout` | Skeleton shown until `answer.ready` (no token streaming, D-39); hovering/focusing `[1]` adds `cite-highlight` to parent claim, opens popover with snapshotted passage (D-52), and highlights source card; Escape closes pinned popover; gaps callout renders per `end_reason`; non-interactive top-2 meanings render cleanly (D-46); notification status pill renders all 6 states. |
| `Settings` + `ApiTokens` | Create token displays secret **once** with copy button; closing dialog removes secret from state; revoke dialog removes token from list; disabled when unverified. |
| `ResearchMap` (`MapListView` + `InsightsPanel`) | Scope switch, type/date filters, search highlight, keyboard arrow navigation in List view; `map.progress` -> `map.ready` updates summary sections; clicking a suggested question navigates to target chat with prefilled composer (no auto-submit); `429` and `503` degrade gracefully while keeping graph/list usable. |

## 4. End-to-end tests (Playwright + Mailpit)

Playwright runs against the full local Docker Compose stack (`api`, `worker`, Postgres + pgvector, **Mailpit** for SMTP per D-12) configured with deterministic Wikipedia/LLM cassettes (matching `D-59` / `06-evals-tests/`) and short test timers (e.g., `BROWSER_ACK_SECONDS=3`, short test access-token TTL in a dedicated auth-refresh spec, fake/short `CLARIFICATION_TTL` in the expiry spec).

### Required E2E journeys

| # | Journey | Assertions | Requirements |
|---|---|---|---|
| E1 | **Full registration & email verification** | Register -> poll Mailpit REST API (`GET /api/v1/messages`) -> extract `/verify?token=...` -> visit link -> verify URL token is scrubbed -> submit first question. | SEC-1, D-54 |
| E2 | **Live detailed run & evidence trace** | Submit question in Detailed mode -> assert live headlines appear -> expand a collapsed step to verify search/article details -> assert budget meter updates -> assert answer appears post-validation -> hover/click `[1]` -> verify claim tint, popover passage, Wikipedia link, and highlighted source card. | FR-1, FR-4, FR-5, FR-18, FR-19, NFR-3, D-39, D-52 |
| E3 | **Stream reconnect & `Last-Event-ID` replay** | Mid-run, drop network / abort stream route once via Playwright `page.route` -> verify automatic reconnect sends `Last-Event-ID` -> verify timeline finishes with zero duplicate or missing events; reload page mid-run and confirm seamless catch-up. | FR-5, REL-2, ADR-006 |
| E4 | **Silent refresh & multi-tab safety** | Open two browser pages in the same context -> trigger access-token expiry (`event: reauth`) -> assert both tabs stay signed in (no refresh reuse-detection logout) and continue receiving events. | SEC-1, D-69, ADR-012 |
| E5 | **Browser notification + ACK vs Email fallback** | (a) Tab open with granted Notification mock -> run finishes -> assert 1 toast, 1 OS notification across 2 tabs, badge becomes *"Delivered in browser"*, and Mailpit receives **0** emails. (b) Submit run, close all tabs -> wait past test ACK window -> assert Mailpit receives run-finished email -> reopen app -> badge shows *"Emailed"*. | FR-6, FR-9, FR-10, REL-4, D-12 |
| E6 | **Interactive clarification & inactivity expiry** | (a) Ask ambiguous question -> pause in `awaiting_clarification` -> reply with option -> run resumes and completes. (b) Ask ambiguous question -> let short test TTL expire -> assert *"Ended due to inactivity"* + notification + **Ask again** prefills composer in the same still-active chat. | FR-7, FR-21, D-53, D-66 |
| E7 | **Cancel & failed fetch resilience** | Cancel a queued/running run -> verify `Cancelled` headline and no notification; trigger a mocked fetch failure -> verify visible failed-article event and answer with gaps. | FR-14, NFR-4, D-70 |
| E8 | **Cross-user isolation in browser** | Sign in as User A, capture chat & run URLs; in a second browser context signed in as User B, navigate to User A's URLs -> assert clean 404 screen and zero leaked API/SSE data. | MU-1, SEC-1 |
| E9 | **Personal API token -> live browser view** | Create personal API token in Settings -> submit run via `fetch` with that token -> verify run appears live in the browser sidebar/chat and completes. | FR-1, D-54 |
| E10 | **Research map smoke** | After 2+ completed runs, open `/map` -> verify WebGL canvas mounts without console errors (or fallback notice in headless software WebGL), toggle to **List view**, verify node counts match, click a question node to navigate back to the run. | FR-16, D-57 |
| E11 | **CSP & security check (global fixture)** | Every E2E test attaches a `securitypolicyviolation` listener and `pageerror` listener; any CSP violation (e.g., runtime `<style>` injection) or uncaught console error fails the test immediately. | SEC-3, T10, `reverse-proxy.md` 7 |

## 5. Accessibility testing (WCAG 2.2 AA)

| Check | Tool / Method | Pass bar |
|---|---|---|
| Automated WCAG 2.2 AA audit | `@axe-core/playwright` (`withTags(['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa'])`) run across `/login`, `/chats/:id` (idle, streaming, clarification, answered with popover, gaps, error), `/settings`, and `/map` (List view) in **both Light and Dark themes** | **0** critical or serious violations; moderate issues triaged |
| Static JSX linting | `eslint-plugin-jsx-a11y` (recommended + strict rules) | 0 errors in CI |
| Full keyboard-only E2E spec | Dedicated Playwright spec using only `Tab`, `Shift+Tab`, `Enter`, `Space`, `Escape`, and arrow keys: submit question, toggle mode, expand step, open & dismiss citation popover, reply to clarification, navigate Research Map List view, create/revoke token dialog with focus trap and focus return | 100% pass without `page.mouse` |
| Live-region politeness | Assert `aria-live="polite"` is placed on a dedicated single-sentence status announcer updated only on **headline** changes (never on collapsed detail events or budget ticks) so screen readers are never spammed | Verified in component + E2E test |
| Reduced motion | Playwright `page.emulateMedia({ reducedMotion: 'reduce' })` verifies Motion transitions collapse to instant/opacity-only and Research Map timeline **Play** button is disabled while the slider stays operable | Verified in E2E |
| Color contrast | Automated axe contrast check across Light and Dark tokens plus manual spot-check of `warning` on `warning-subtle` (4.90:1 floor noted in `tokens.md` 3.3) | >=4.5:1 text, >=3:1 UI & focus |

## 6. CI gating

| Pipeline stage | Commands | Blocking? |
|---|---|---|
| PR fast check (<2 min) | `pnpm typecheck`, `pnpm lint`, `pnpm test --run` (Vitest + MSW), `pnpm build`, `pnpm api-types:check` | Yes (required on every PR) |
| PR full E2E (<5 min) | `docker compose -f compose.test.yml up -d` -> `pnpm test:e2e` (Playwright + Axe + Mailpit + CSP check) | Yes on frontend/API PRs |
| Visual / responsive check | Playwright screenshot capture on Chromium at `375x812` (mobile), `768x1024` (tablet), `1280x800` (desktop), Light + Dark, uploaded as CI artifacts | Advisory on PR; reviewed on UI changes |

## Open questions

1. Should Playwright run across Chromium only in PR CI and add Firefox + WebKit nightly, or run all three on every PR? (Recommended: Chromium on PR, Chromium + Firefox + WebKit nightly, since WebGL/Notification behavior differs subtly in WebKit.)
2. Does `06-evals-tests/test-strategy.md` expose a dedicated test-only endpoint or env flag to fast-forward `CLARIFICATION_TTL` for E6, or should E6 set `CLARIFICATION_TTL=5s` in `compose.test.yml`? (Recommended: env var `CLARIFICATION_TTL=5s` in a dedicated test profile—zero test-only production routes.)
3. Should we add visual regression diffing (`toHaveScreenshot`) from day one, or start with functional + Axe tests and enable screenshot diffs once `10-ui-design/` settles? (Recommended: enable screenshot diffs only after initial UI stabilization to avoid noisy font-rendering diffs across OSes.)

## Decisions needed

1. **Browser matrix for Playwright E2E in CI?**
   - (a) Chromium on every PR; Chromium + Firefox + WebKit nightly.
   - (b) Chromium + Firefox + WebKit on every PR.
   - (c) Chromium only for v1.
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Fast PR feedback (<5 min) while still catching Safari/Firefox `light-dark()`, SSE, and WebGL quirks nightly | Cross-browser regressions spotted a few hours later |
   | (b) | Immediate cross-browser coverage | 3x CI time and higher WebKit flakiness on PRs |
   | (c) | Simplest CI | Misses Safari `light-dark()` / WebGL / `Notification` edge cases |
   - **Recommendation: (a).** Best balance of PR speed and real cross-browser safety.
