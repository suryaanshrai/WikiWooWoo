# Frontend stack and client architecture

Status: draft v0.1 (2026-12-21). Owner: frontend (`docs/03-frontend/`).

Requirements: FR-1, FR-4, FR-5, FR-6, FR-7, FR-9, FR-10, FR-11, FR-14, FR-16, FR-17, FR-18, FR-19, NFR-1, NFR-2, NFR-3, REL-4, SEC-1, SEC-2, SEC-3, SEC-4, MU-1. Decisions: D-12, D-15, D-16, D-27, D-36, D-39, D-52, D-53, D-54, D-56, D-58, D-61, D-66, D-67, D-69, D-70.

Related docs: `prebuilt-options.md`, `screens.md`, `testing.md`, `skills-and-tooling.md`, `../01-architecture/overview.md` (7.3–7.5), `../01-architecture/multi-user-and-security.md` (2–4, 8), `../07-deployment/reverse-proxy.md` (7), `../10-ui-design/tokens.md`.

## 1. Final stack and versions

Exact minor/patch versions must be verified and locked in `pnpm-lock.yaml` at implementation (`re-check at implementation`). Major targets below align with the rest of the docs.

| Layer | Package | Target major | Licence | Why | Source |
|---|---|---|---|---|---|
| UI runtime | `react`, `react-dom` | 19.x | MIT | Agreed in D-15; concurrent rendering, native metadata support | [react.dev](https://react.dev/) |
| Language | `typescript` | 5.x (strict mode) | Apache-2.0 | End-to-end type safety with FastAPI OpenAPI schema | [typescriptlang.org](https://www.typescriptlang.org/) |
| Build tool | `vite`, `@vitejs/plugin-react` | 6.x / 7.x (`re-check at implementation`) | MIT | Agreed in D-15; fast HMR, native ESM, static SPA build served by FastAPI | [vite.dev](https://vite.dev/) |
| Package manager | `pnpm` | 9.x / 10.x (`re-check at implementation`) | MIT | Strict dependency resolution, fast CI caching, deterministic lockfile | [pnpm.io](https://pnpm.io/) |
| Styling | `tailwindcss`, `@tailwindcss/vite` | 4.x | MIT | CSS-first `@theme` config matching `10-ui-design/tokens.md` section 10; compiles to one static CSS file (CSP-friendly) | [tailwindcss.com](https://tailwindcss.com/) |
| UI primitives | shadcn/ui (`@radix-ui/react-*`, `class-variance-authority`, `clsx`, `tailwind-merge`) | latest | MIT | Owned in `src/components/ui/`; accessible focus/keyboard semantics | [ui.shadcn.com](https://ui.shadcn.com/) |
| Icons | `lucide-react` | latest | ISC | Matches `10-ui-design/tokens.md` section 9 (1.5 px stroke at 16 px) | [lucide.dev](https://lucide.dev/) |
| Typography | `geist` (self-hosted WOFF2) | latest | SIL OFL 1.1 | Geist Sans + Geist Mono (`tokens.md` section 1); zero external font requests (CSP `font-src 'self'`) | [vercel.com/font](https://vercel.com/font) |
| Animation | `motion` (`motion/react`) | 12.x+ (`re-check at implementation`) | MIT | `LazyMotion` + `domAnimation`, `AnimatePresence`, `MotionConfig reducedMotion="user"` | [motion.dev](https://motion.dev/) |
| Routing | `react-router` (library mode) | 7.x | MIT | Lightweight SPA routing with nested layouts and URL search params; no Vite codegen plugin required | [reactrouter.com](https://reactrouter.com/) |
| Server state | `@tanstack/react-query` | 5.x | MIT | Caching, ETag/revalidation for chats, run history, and Research Map graph; clean invalidation on SSE signals | [tanstack.com/query](https://tanstack.com/query) |
| Client / live state | `zustand` | 5.x | MIT | Tiny, non-React-accessible store for in-memory access token, live run-event accumulator, evidence-trace hover/pin state, and UI prefs | [zustand-demo.pmnd.rs](https://zustand-demo.pmnd.rs/) |
| Forms & validation | `react-hook-form`, `zod`, `@hookform/resolvers` | 7.x / 3.x–4.x | MIT | Mirrors backend SEC-2 validation rules cleanly; zero unnecessary re-renders | [react-hook-form.com](https://react-hook-form.com/), [zod.dev](https://zod.dev/) |
| Graph (lazy chunk) | `sigma`, `graphology`, `graphology-layout-forceatlas2` | 4.x / 0.25+ (`re-check at implementation`) | MIT | Research map WebGL renderer (`11-research-map/visualization.md`); dynamically imported only on `/map` routes | [sigmajs.org](https://www.sigmajs.org/) |
| Testing | `vitest`, `@testing-library/react`, `msw`, `@playwright/test`, `@axe-core/playwright` | latest | MIT / Apache-2.0 | Covered in `testing.md` | [vitest.dev](https://vitest.dev/), [mswjs.io](https://mswjs.io/), [playwright.dev](https://playwright.dev/) |

### Key stack alternatives considered

| Choice | Recommendation | Alternatives | Why ours wins |
|---|---|---|---|
| Router | **React Router v7 (library mode)** | TanStack Router | Minimal ceremony, zero route-tree codegen, standard URLSearchParams + Zod helper for `/map` filters. TanStack Router is a strong alternative if strict compile-time search-param typing is preferred (Decisions needed 1). |
| Client state | **TanStack Query + Zustand** | Redux Toolkit; React Context only | Clean separation: REST cache in TanStack Query, high-frequency SSE run-event updates and non-React auth token access in Zustand without context re-render cascades. |
| Package manager | **pnpm** | npm, Bun | Deterministic strict `node_modules` without Bun runtime mismatches in Docker/CI. |
| Toast library | **Custom Radix Toast region (Tailwind)** | Sonner | Guarantees zero runtime `<style>` injection under CSP `style-src 'self'` and enforces persistent-accessible toast rules (`direction.md` anti-slop #15). |

## 2. CSP, theme, and safe content rendering

### 2.1 Strict CSP compatibility (`07-deployment/reverse-proxy.md` 7)
The reverse proxy / FastAPI serves `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; worker-src 'self'; frame-ancestors 'none'`.

Confirmations required by `reverse-proxy.md` line 191:
- **Static CSS only:** Tailwind v4 compiles into hashed `/assets/*.css`. No CSS-in-JS runtime, no inline `<style>` tags.
- **Motion and Radix:** Both `motion` and Radix/Floating UI update positioning and transforms via JavaScript CSSOM (`element.style.transform = ...`), which does **not** violate `style-src 'self'` (unlike `setAttribute('style', ...)` or injecting `<style>` elements). Any third-party widget that injects `<style>` tags is rejected; Playwright e2e enforces zero `securitypolicyviolation` events (`testing.md` 4).
- **Web workers:** ForceAtlas2 runs in a Vite module worker bundled under the same origin (`worker-src 'self'`).
- **Fonts:** `geist` WOFF2 files are imported locally so Vite bundles them into `/assets/` (`font-src 'self'`).
- **Same origin:** FastAPI serves the built SPA from the same subdomain as `/v1/*` (`overview.md` 3), so refresh cookies are first-party and CORS remains disabled.

### 2.2 Light / dark theme (`10-ui-design/tokens.md` 10, D-58)
- Default `<meta name="color-scheme" content="light dark">` in `index.html` lets CSS `light-dark()` follow the OS immediately with zero JS and zero flash of wrong theme.
- When the user picks `light` or `dark` explicitly in the UI, the preference is saved in `localStorage` (`wk_theme`) and applied by updating `<meta name="color-scheme">` (and mirrored to `users.settings` when signed in). To avoid inline scripts under `script-src 'self'`, a tiny external `<script src="/theme-init.js">` (or `<head>` module) syncs the meta tag before first paint.

### 2.3 Safe rendering of untrusted text (SEC-3, T10)
Article text, Wikipedia titles, search snippets, and LLM outputs are untrusted (`multi-user-and-security.md` 8):
- **Structured claim JSON, not arbitrary Markdown.** `answers.body` is a validated claim-level document (sections -> claims -> citation numbers, `persistence-and-recovery.md` 3.7). The answer component renders React text nodes directly—never `dangerouslySetInnerHTML`, never raw HTML, never images (`<img>` is disallowed so injected Markdown cannot exfiltrate data via image URLs).
- **Links built by code only.** External links in citation popovers and source cards are rendered only from `citations[].url` / `citations[].permalink`, validated client-side as defense-in-depth to start with `https://en.wikipedia.org/`, with `rel="noopener noreferrer"` and `target="_blank"`.
- **Internal steps & agent reasoning:** Rendered strictly as plain escaped text inside `<pre>` / `<p>` elements.

## 3. Folder structure

Feature-sliced layout inside `frontend/` (exact top-level directory aligned with `02-backend/project-layout.md` when it lands):

```text
frontend/
├── index.html                    # <meta name="color-scheme">, preloaded Geist Sans WOFF2
├── public/
│   ├── theme-init.js             # External (CSP-safe) theme meta sync before first paint
│   └── favicon.svg
├── src/
│   ├── main.tsx                  # StrictMode, QueryClientProvider, MotionConfig, RouterProvider
│   ├── app/
│   │   ├── router.tsx            # Route definitions + auth guards + lazy /map chunk
│   │   ├── AppShell.tsx          # Sidebar, main outlet, global banners, toast region
│   │   └── providers.tsx         # Auth boot, UserStream lifecycle, Notification coordinator
│   ├── styles/
│   │   ├── tokens.css            # OKLCH semantic tokens + light-dark() (from 10-ui-design/tokens.md)
│   │   └── globals.css           # @import "tailwindcss", @theme inline, focus/selection/scrollbar
│   ├── components/
│   │   └── ui/                   # Owned shadcn/ui primitives (button, dialog, popover, collapsible...)
│   ├── lib/
│   │   ├── api/
│   │   │   ├── client.ts         # Typed fetch wrapper, Bearer injection, 401 single-flight retry
│   │   │   ├── generated.ts      # Auto-generated from FastAPI OpenAPI schema
│   │   │   └── errors.ts         # Structured API error mapping (403/409/429/503 + Retry-After)
│   │   ├── auth/
│   │   │   ├── authStore.ts      # Zustand: in-memory accessToken, exp, user, status
│   │   │   └── refreshLock.ts    # Web Locks + BroadcastChannel cross-tab refresh coordination
│   │   ├── sse/
│   │   │   ├── parser.ts         # Incremental UTF-8 text/event-stream parser
│   │   │   ├── fetchStream.ts    # Fetch SSE client: Bearer, Last-Event-ID, watchdog, backoff, reauth
│   │   │   └── types.ts          # Discriminated union of RunEvent and UserStreamSignal payloads
│   │   └── notifications/
│   │       ├── coordinator.ts    # Cross-tab dedupe ring buffer, OS Notification API, ACK sender
│   │       └── permission.ts     # Capability check + contextual prompt state
│   ├── features/
│   │   ├── auth/                 # Login, Register, Verify, Forgot/Reset, UnverifiedBanner
│   │   ├── chats/                # ChatSidebar, ChatHeader, ChatThread, Composer, ModeToggle
│   │   ├── runs/                 # RunBlock, RunTimeline, StageGroup, BudgetMeter, QueueBanner,
│   │   │                         # ClarificationCard, AnswerView, CitationChip, CitationPopover,
│   │   │                         # SourcesRail, GapsCallout, NotificationBadge, runEventStore.ts
│   │   ├── settings/             # AccountSettings, PreferencesForm, NotificationSettings, ApiTokens
│   │   └── research-map/         # Lazy-loaded: MapPage, SigmaCanvas, layout.worker.ts,
│   │                             # MapListView, MapToolbar, InsightsPanel, NodeDetailPanel
│   └── test/                     # Vitest setup, MSW server/handlers, fixture factories
├── e2e/                          # Playwright specs + Mailpit helper
├── package.json
├── pnpm-lock.yaml
├── tsconfig.json
├── vite.config.ts
└── playwright.config.ts
```

## 4. Auth and token handling (ADR-012, D-54, D-69)

### 4.1 Storage and lifecycle
- **Access token (JWT, 10 min):** Held in `authStore` (JS memory) only. Never written to `localStorage`, `sessionStorage`, or cookies. Cleared on logout or tab close.
- **Refresh token (opaque, rotating):** Managed exclusively by the browser as `HttpOnly; Secure; SameSite=Strict; Path=/v1/auth`.
- **CSRF defense:** Every `POST /v1/auth/refresh` and `POST /v1/auth/logout` sends header `X-WK-CSRF: 1` (`multi-user-and-security.md` 3.3).
- **Boot hydration:** On app mount, `authStore` runs a silent refresh once. Success populates `{ accessToken, expiresAt, user }` and mounts the user SSE stream; `401` marks the user signed out and redirects protected routes to `/login?next=<encodedPath>`.
- **Proactive refresh:** A timer schedules a silent refresh 90 seconds before `expiresAt` (at ~8.5 min of a 10-min token) so routine API calls rarely hit `401`.
- **URL token scrubbing:** `/verify` and `/reset-password` read `?token=...` (or `#token=...`) into component state on mount and immediately call `window.history.replaceState({}, '', location.pathname)` so tokens do not linger in browser history or screenshots.

### 4.2 Multi-tab refresh rotation safety (critical)
The backend rotates refresh tokens on every use and **revokes the entire session family** if a rotated token is reused (`multi-user-and-security.md` 2.3). Without client coordination, two open tabs refreshing near minute 8.5 (or simultaneously on app reload) would send the same refresh cookie twice—the second request would trigger `reuse_detected` and sign out every tab.

**Solution: Web Locks API + `BroadcastChannel('wk-auth')`** (both Baseline across modern browsers; fallback to a `localStorage` lease lock if `navigator.locks` is unavailable):

```mermaid
sequenceDiagram
  autonumber
  participant T1 as Tab 1
  participant L as navigator.locks('wk-auth-refresh')
  participant BC as BroadcastChannel('wk-auth')
  participant T2 as Tab 2
  participant API as POST /v1/auth/refresh
  par both tabs need refresh
    T1->>L: request lock
  and
    T2->>L: request lock (waits)
  end
  L-->>T1: granted
  T1->>API: POST /v1/auth/refresh (cookie + X-WK-CSRF: 1)
  API-->>T1: 200 {access_token_new, exp} + Set-Cookie rotated
  T1->>BC: postMessage({type: 'token_refreshed', accessToken, expiresAt})
  BC-->>T2: updates in-memory token immediately
  T1->>L: release lock
  L-->>T2: granted
  T2->>T2: sees expiresAt > now + 120s -> skips network call!
  T2->>L: release lock
```

- On explicit logout or `401` refresh failure, the tab broadcasts `{ type: 'signed_out' }` on `BroadcastChannel('wk-auth')`; every tab immediately clears memory tokens, cancels TanStack Query caches, and aborts open SSE streams.

## 5. Fetch-based SSE streaming client (ADR-006, ADR-012, D-69)

Because native `EventSource` cannot send `Authorization: Bearer` headers, we implement a small, dedicated `fetchStream` module (~120 lines) on top of `fetch()` + `ReadableStream` + `TextDecoder({ stream: true })`.

### 5.1 Dual-stream architecture per tab

| Stream | Endpoint | Lifecycle | Replay | Responsibility |
|---|---|---|---|---|
| **User stream** | `GET /v1/stream` | Open while authenticated; 1 per tab | No (server sends `hello` with active runs + pending notifications; client invalidates relevant TanStack Query keys on reconnect) | Cross-run signals: `run.status_changed`, `queue.position`, `notification.due`, `clarification.reminder`, `chat.updated`, `service.paused`, `map.progress`, `map.ready`, `map.failed` |
| **Run stream** | `GET /v1/runs/{run_id}/events` | Open only while the user is viewing a **non-terminal** run (`queued`, `running`, `awaiting_clarification`); closed immediately when `run.finished` / `run.expired` / terminal event arrives | Yes, via `Last-Event-ID: <lastSeq>` | Full ordered timeline (`visibility: 'headline' | 'detail'`), `budget.updated`, `clarification.requested`, `answer.ready`, `run.finished` |

At most 2 streams are open per tab (staying well inside the backend's 6-streams-per-user limit across 3 tabs, `multi-user-and-security.md` 4). Historical/terminal runs are fetched once over REST (`GET /v1/runs/{id}`) and never open a stream.

### 5.2 Reconnect, `reauth`, watchdog, and deduplication

```mermaid
sequenceDiagram
  autonumber
  participant C as fetchStream (Run stream)
  participant A as authStore (refreshLock)
  participant S as GET /v1/runs/R/events
  C->>S: Authorization: Bearer <tok1>, Last-Event-ID: 41
  S-->>C: id: 42, event: stage.started, data: {...}
  S-->>C: :keepalive (every 15 s)
  S-->>C: event: reauth (access token expiring at ~10 min)
  S--xC: stream closes cleanly
  C->>A: ensureFreshToken(force=true)
  A-->>C: <tok2>
  C->>S: Authorization: Bearer <tok2>, Last-Event-ID: 42
  S-->>C: id: 43, event: answer.ready, data: {...}
  S-->>C: id: 44, event: run.finished, data: {notification_id: N}
  C->>C: close stream (terminal), hand N to NotificationCoordinator
```

Client rules:
1. **Incremental parsing:** `parser.ts` splits on `\r\n`, `\n`, or `\r`, buffers partial UTF-8 lines across chunks, concatenates multi-line `data:` fields with `\n`, tracks `id:` -> `lastEventId`, honors server `retry:` hints, and resets the watchdog on comment lines (`:keepalive`).
2. **Stall watchdog:** Server sends a keep-alive comment every 15 s (`overview.md` 7.5). If no bytes arrive for **35 s**, the client aborts the `AbortController` and reconnects with `Last-Event-ID`.
3. **Clean `event: reauth`:** Server closes at access-token expiry with `event: reauth` (`multi-user-and-security.md` 4). Client calls `ensureFreshToken()` and reconnects immediately (0 ms delay, no "Reconnecting" UI flash).
4. **Backoff on error:** Network errors and 5xx use exponential backoff with jitter: `min(30_000, base * 2^attempt) * (0.8..1.2)` where `base = serverRetryMs ?? 3000`. Resets to 0 on first valid event received.
5. **Auth errors (`401`):** Trigger one silent refresh and reconnect; if refresh fails, broadcast sign-out.
6. **Stream cap (`429 too_many_streams`):** Do not tight-loop reconnect. Fall back to 5-second REST polling for the active run and display a calm inline notice ("Live stream limit reached across open tabs; updating every 5 seconds").
7. **Offline / visibility:** Pause reconnect timers while `navigator.onLine === false`; reconnect immediately on `window` `online` event. Show a subtle "Reconnecting..." pill only if disconnected for >3 seconds.
8. **Idempotent event ingestion:** `runEventStore` indexes events by `seq` (and `event_key` as secondary guard). Initial `GET /v1/runs/{id}` seeds `lastSeq`; subsequent SSE events with `seq <= lastSeq` are ignored, guaranteeing zero duplicates after reconnect or crash resume (ADR-006, REL-2).

### 5.3 Request idempotency (`request_id`, FR-1, NFR-2)
When a user submits a question from the composer:
- The composer generates `request_id = crypto.randomUUID()` once on submit and keeps it in pending-submission state until the server returns `201` or `200` (or the user edits the question).
- Automatic network retries or accidental double-clicks reuse that exact `request_id`.
- A `409 request_id_conflict` mints a fresh `request_id` only after showing a clear error, never silently overwriting.
- Explicit "Ask again" (after inactivity expiry) or "Try again" (after run failure) always generates a brand-new `request_id`.

## 6. Notifications: ACK, multi-tab dedupe, and permission UX (FR-6, FR-9, FR-10, REL-4)

### 6.1 Multi-tab delivery and ACK protocol
Because any open tab of the user holds the user stream and receives `notification.due` (D-70), and the tab viewing the run also receives `run.finished { notification_id }`, multiple tabs can receive the same `notification_id` within milliseconds.

Coordination rules in `src/lib/notifications/coordinator.ts`:
1. **Deduplication (REL-4):** Before firing an OS notification or sending an ACK, the tab checks a shared `localStorage` ring buffer (`wk_seen_notifications`, last 50 `{ id, ts }`, pruned after 10 min) and claims the `notification_id` inside `navigator.locks.request('wk-notif-' + id, ...)`.
2. **Single ACK sender:** The winning tab immediately sends `POST /v1/notifications/{id}/ack` (retrying up to 3 times with 2 s / 5 s backoff if the network blips, well inside the 30 s `BROWSER_ACK_SECONDS` window before SMTP fallback) and broadcasts `{ type: 'notif_claimed', id, runId, status }` on `BroadcastChannel('wk-notifications')`.
3. **Toast & OS notification:**
   - The active/focused tab (or the winning tab if none is focused) shows an in-app toast ("Research finished: <short question>" with "View answer" action; persistent-safe because the run card itself also carries the finished status, `direction.md` anti-slop #15).
   - **OS Notification API** fires only if `Notification.permission === 'granted'` AND `document.visibilityState === 'hidden'` (or the user opted into "Always show desktop notifications" in Settings). Clicking the OS notification calls `window.focus()` and navigates to `/chats/:chatId?run=:runId`.
4. **Clarification reminder (`clarification.reminder`, D-66):** Deduplicated by `reminder:<run_id>` using the same lock/ring buffer. Fires in-app toast + OS notification ("Your clarification expires in 30 minutes") with "Reply now" action. Never sends an ACK and never triggers email.
5. **Reconciliation:** On ACK success (`200`), TanStack Query updates the run's notification status to `delivered_browser`. If the run finished while all tabs were closed and the user opens the app later, the run's status reflects `pending_email`, `pending_retry`, `delivered_email`, or `failed` from REST.

### 6.2 Notification permission UX
Browsers penalize or silently block `Notification.requestPermission()` called outside a user gesture or on initial page load.

| Browser state | Where shown | UX behavior |
|---|---|---|
| API unsupported (`!('Notification' in window)`) | Nowhere | Hide desktop-notification controls; rely on in-app toasts + email fallback (FR-10). |
| `default` (not yet asked) | Contextual banner inside the active run header after the user's **first** submitted run (dismissible, remembered in `localStorage`) + Settings page | Plain copy: "Want a desktop alert when research finishes?" with button **Enable notifications** (calls `Notification.requestPermission()` on click) and **Not now**. Never auto-prompts on login. |
| `granted` | Settings page | Toggle for "Desktop alerts while tab is in background" (default on) + **Send test notification** button. |
| `denied` | Settings page only (never nag in chat) | Status badge "Blocked in browser" + one-line instruction ("Allow notifications for this site in your browser's address bar") + reassurance ("You'll still receive in-app alerts and email fallback"). |

Requires HTTPS in production (provided by the existing reverse proxy on the subdomain, D-56) and works on `http://localhost` during local development.

## Open questions

1. Will `02-backend/api-contracts.md` expose a `GET /v1/auth/me` endpoint returning `{ user, settings, quota_remaining_today, service_paused }`, or will `POST /v1/auth/refresh` return the user profile inline to save one round-trip on boot? (Recommendation: return `{ access_token, expires_in, user }` from both `/login` and `/refresh` so cold boot is a single HTTP request.)
2. Should `POST /v1/notifications/{id}/ack` return the updated notification status (`delivered_browser` vs `delivered_email` if the ACK arrived after email was sent, `state-machine.md` 5) so the UI updates the badge without an extra GET? (Recommendation: yes.)
3. Should the SPA expose a "Sign out all devices" button in Settings? `multi-user-and-security.md` 2.2/2.3 tracks `auth_sessions` families; exposing `POST /v1/auth/logout-all` is cheap and useful, pending `02-backend/api-contracts.md`.

## Decisions needed

1. **Client-side router: React Router v7 (library mode) or TanStack Router?**
   - (a) React Router v7 in library mode (`react-router`) + a small Zod helper for `/map` query params.
   - (b) TanStack Router (`@tanstack/react-router`) with Vite route-tree plugin and compile-time typed search params.
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Simple setup, zero codegen, universally familiar, small footprint | Search-param parsing is manual (easily covered by one Zod helper) |
   | (b) | End-to-end typed params/search across `/chats/:chatId` and `/map` | Extra Vite codegen plugin and steeper onboarding |
   - **Recommendation: (a).** The app has fewer than 10 routes; React Router v7 library mode keeps tooling lean while Zod gives runtime validation on `/map` URL filters.

2. **When should OS notifications fire when permission is `granted`?**
   - (a) Only when the WikiWooWoo tab is hidden (`document.visibilityState === 'hidden'`); when visible, show the in-app toast only (plus a toggle in Settings for "Always").
   - (b) Always fire both the in-app toast and the OS notification, even when the user is looking right at the tab.
   - **Recommendation: (a).** Prevents double-alerting a user actively watching the live timeline while still alerting them immediately if they switched tabs or apps.
