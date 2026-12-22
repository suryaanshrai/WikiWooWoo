# M6 Frontend SPA progress

## Built (frontend/)
- Stack: React 19, Vite, TS strict, react-router 7, TanStack Query, zustand, plain CSS tokens (Geist, light-dark(), accent hue 262, marker-yellow evidence trace). No Tailwind/shadcn/motion/cmdk/RHF: deliberate simplification.
- `src/lib/api/generated.ts` from backend OpenAPI (`openapi.json` dumped by `e2e/backend/serve.py --dump-openapi`; `npm run gen:api`). Needs `typescript@5` (openapi-typescript breaks on TS 7).
- `lib/auth` (in-memory token, Web Locks + BroadcastChannel refresh, 90s proactive refresh), `lib/api/client.ts` (401 -> single refresh + retry), `lib/sse` (parser, fetchStream: Last-Event-ID, 35s watchdog, reauth, backoff, 429 -> limited), `lib/notifications/coordinator.ts` (ring dedupe, lock, ACK with retry, toast, OS notification).
- Screens: login/register(+Turnstile)/verify/forgot/reset, AppShell (sidebar rename/archive, banners), Composer (fast/detailed, stable request_id), RunBlock (timeline, budget, queue, clarification, cancel, Try again/Ask again), AnswerView (claims, chips, popover, SourcesRail, gaps), Settings (account, prefs, theme, notifications, API tokens), Ctrl/Cmd+K palette.
- E2E backend: `e2e/backend/serve.py` runs real API + RunWorker + EmailDispatcher with the real agent on scripted Wikipedia and model answers, on DB `wikiwoowoo_e2e`, port 18080.

## Tests
- `npm test` (Vitest + MSW): 15 tests (parser, fetchStream reauth/401/429, api client 401 refresh, ACK dedupe, evidence trace, Try again prefill + request_id reuse).
- `WK_PW_CHROMIUM=<path to chrome.exe> npx playwright test` (or `npx playwright install chromium` first): 4 journeys incl. axe (wcag2a/aa/21aa/22aa) on login, register, home, answer, settings, dark.

## Not done / deviations
- Clarification, cancel, inactivity, 2-tab ACK are covered by unit tests only (no E2E); no E2E script asks for clarification.
- No CSP check in E2E: SPA is served by `vite preview`, not FastAPI.
- Sidebar hidden under 800px (no mobile drawer). No research-map (post-v1).

## Backend gaps found
- API does not serve the SPA (`/app/static` copied by Dockerfile but no StaticFiles/SPA fallback mount in `api/app.py`).
- Turnstile site key not exposed by any endpoint; SPA uses build-time `VITE_TURNSTILE_SITE_KEY`.
- `RunDetail.answer` and `clarification` are untyped dicts in OpenAPI; claims carry `evidence_labels` (E1..) not citation numbers, SPA maps via `citations[].evidence_label`.
- `/v1/stream` `hello.pending_notifications` uses `id`, while `notification.due` uses `notification_id`.
