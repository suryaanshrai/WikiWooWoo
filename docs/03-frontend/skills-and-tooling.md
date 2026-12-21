# Frontend skills, tooling, and developer workflow

Status: draft v0.1 (2026-12-21). Owner: frontend (`docs/03-frontend/`).

Requirements: FR-5, FR-16, NFR-1, SEC-1, SEC-3, OPS-1. Decisions: D-15, D-16, D-54, D-56, D-58, D-64, D-69.

Related docs: `stack.md`, `prebuilt-options.md`, `screens.md`, `testing.md`, `../10-ui-design/direction.md`, `../10-ui-design/tokens.md`, `../07-deployment/reverse-proxy.md`.

## 1. Local development workflow

In production, FastAPI serves the built SPA from the same origin as `/v1/*` (`01-architecture/overview.md` 3). Local development mirrors that exact same-origin topology so `SameSite=Strict` refresh cookies, `X-WK-CSRF` checks, and `Notification` API (`http://localhost` is a secure context) behave identically to production.

### 1.1 Vite dev proxy (same-origin `/v1` + unbuffered SSE)
Illustrative `vite.config.ts` proxy setup:

```ts
// Illustrative Vite dev config — no CORS needed in dev or prod
server: {
  port: 5173,
  proxy: {
    '/v1': {
      target: 'http://localhost:8000',
      changeOrigin: false,
      // Keep SSE connections open without proxy timeouts or compression buffering
      timeout: 0,
      proxyTimeout: 0,
    },
  },
}
```

- **Backend + frontend together:** Run local Docker Compose (Postgres + pgvector + Mailpit) + FastAPI `api` and `worker` on `:8000`, and `pnpm dev` on `:5173`.
- **Frontend-only offline mode (`VITE_MSW=true`):** Enables MSW browser worker (`src/mocks/browser.ts`) with scripted REST + SSE fixtures so UI screens (streaming timelines, waiting for Wikipedia, clarification expiry, Research Map with 300 nodes) can be built and visually tuned before backend endpoints finish.

## 2. Backend-to-frontend type synchronization

Keeping TypeScript aligned with FastAPI (`02-backend/api-contracts.md`) without manual duplication:

| Artifact | Source | Generator | Verification |
|---|---|---|---|
| REST endpoints, request/response DTOs, error shapes | FastAPI OpenAPI 3.1 JSON (`python -m wikiwoowoo.cli export-openapi`) | `openapi-typescript` -> `frontend/src/lib/api/generated.ts` ([openapi-ts.dev](https://openapi-ts.dev/), MIT) | CI runs `pnpm api-types:check` (fails if generated file has git diff) |
| SSE event payloads (`RunEvent`, `UserStreamSignal`) | Exported Pydantic JSON Schema (`export-event-schemas`) | `json-schema-to-typescript` (or `openapi-typescript` via OpenAPI `components.schemas` registration) | Included in `pnpm api-types:check` |

Why register SSE event schemas inside FastAPI's OpenAPI `components.schemas` (recommended): one single generator (`openapi-typescript`) produces both REST and SSE discriminated unions with zero extra tooling.

## 3. Component registry & styling tooling

- **shadcn CLI (`npx shadcn@latest add <component>`):** Used to scaffold Radix primitives into `src/components/ui/`. After adding any component:
  1. Replace default Tailwind color classes with semantic tokens from `src/styles/tokens.css` (`10-ui-design/tokens.md`).
  2. Replace any `.dark` variant assumptions with `light-dark()` / `color-scheme` compatibility.
  3. Verify `lucide-react` stroke widths (`1.5 px` at 16 px, `1.75 px` at 20 px).
  4. Verify zero runtime `<style>` tag injection (CSP `style-src 'self'`).
- **Tailwind CSS v4 (`@tailwindcss/vite`):** CSS-first `@theme inline` block in `src/styles/globals.css`. No `tailwind.config.js` needed.
- **Font self-hosting:** Import `geist/font/sans` and `geist/font/mono` (or vendor the WOFF2 files directly from `vercel/geist-font`) and preload only the variable Geist Sans WOFF2 in `index.html`; Geist Mono loads lazily (`tokens.md` 1).

## 4. Browser verification & MCP tooling for implementation agents

When implementing or reviewing frontend features, agents and developers should use browser automation tools directly instead of guessing visual or runtime behavior:

| Tool / MCP | When to use | Concrete checks |
|---|---|---|
| **Playwright MCP** (`browser_navigate`, `browser_snapshot`, `browser_take_screenshot`, `browser_network_requests`, `browser_console_messages`) | Every new screen or interactive state | Verify interactive flows (composer, collapsible timeline, citation popover, clarification card, Research Map); capture Light + Dark screenshots at `375px`, `768px`, and `1280px`; inspect console for zero errors. |
| **Chrome DevTools MCP** (`list_network_requests`, `get_network_request`, `lighthouse_audit`, `performance_start_trace`, `take_screenshot`) | SSE debugging, CSP verification, performance & accessibility passes | Inspect `GET /v1/runs/{id}/events` response headers (`Content-Type: text/event-stream`, `X-Accel-Buffering: no`, `Last-Event-ID` on reconnect); verify zero CSP violations; run Lighthouse Accessibility & Performance audits; profile Sigma.js WebGL FPS at 1,600 nodes. |
| **Mailpit Web UI / API** (`http://localhost:8025`) | Auth & email fallback flows | Inspect verification, password reset, and run-finished fallback emails locally without real SMTP credentials (D-12). |

## 5. Design & engineering review gates (skills checklist)

Every frontend PR is checked against four lightweight gates derived from our agreed docs:

1. **Anti-slop craft gate (`10-ui-design/direction.md` section 7 — binding):**
   - No eyebrows/ALL-CAPS kickers, no gradients/glass, no violet/terracotta, no KPI hero tiles, no thick colored `border-left`, no SaaS card grids, no middle-dot metadata strings, no `→` text arrows, no emoji icons, no shimmering "thinking" text, no scroll fade-ins, no token-streamed answer text (D-39).
   - Evidence trace works across claim -> popover -> source card -> timeline step -> map node.
2. **Security & CSP gate (`multi-user-and-security.md` 8, `reverse-proxy.md` 7):**
   - Zero `dangerouslySetInnerHTML`, zero `<img>` rendering from untrusted text, external links strictly validated to `https://en.wikipedia.org/`.
   - Access token never touches `localStorage`/`sessionStorage`; refresh/logout always send `X-WK-CSRF: 1`.
   - Zero `securitypolicyviolation` events in Playwright.
3. **Accessibility gate (`testing.md` 5, `10-ui-design/tokens.md` 3.3):**
   - Zero `eslint-plugin-jsx-a11y` errors, zero critical/serious `@axe-core/playwright` violations in Light and Dark themes, full keyboard operability, `prefers-reduced-motion` honored.
4. **Bundle & performance budget:**
   - Checked via `vite build` + `rollup-plugin-visualizer` (or `vite-bundle-visualizer`) on PRs touching dependencies:

| Asset | Target budget (gzipped) | Notes |
|---|---|---|
| Initial chat route JS (React + Router + Query + Zustand + shadcn + Motion `LazyMotion`) | **<= 180 KB** | Keeps cold load fast on mobile & VPS |
| Initial CSS (Tailwind v4 + `tokens.css`) | **<= 25 KB** | Single hashed stylesheet |
| Preloaded Geist Sans variable WOFF2 | **<= 50 KB** | Subset to Latin if full variable file exceeds target (`re-check at implementation`) |
| Lazy `/map` chunk (`sigma` + `graphology` + ForceAtlas2 worker) | **<= 160 KB** | Loaded only when user navigates to Research Map |
| Lighthouse scores (desktop, built preview) | Performance >= 95, Accessibility >= 95, Best Practices >= 95 | Measured via Chrome DevTools MCP or Lighthouse CI |

## 6. Package scripts and static tooling

Illustrative `frontend/package.json` scripts:

```json
{
  "scripts": {
    "dev": "vite",
    "dev:mock": "VITE_MSW=true vite",
    "build": "tsc -b && vite build",
    "preview": "vite preview",
    "typecheck": "tsc --noEmit",
    "lint": "eslint .",
    "format:check": "prettier --check .",
    "test": "vitest",
    "test:ci": "vitest run --coverage",
    "test:e2e": "playwright test",
    "api-types:gen": "openapi-typescript ../backend/openapi.json -o src/lib/api/generated.ts",
    "api-types:check": "pnpm api-types:gen && git diff --exit-code src/lib/api/generated.ts",
    "analyze": "ANALYZE=true vite build"
  }
}
```

Linting stack recommendation: **ESLint v9 (flat config)** + `typescript-eslint` + `eslint-plugin-react-hooks` + `eslint-plugin-jsx-a11y` + **Prettier** (`prettier-plugin-tailwindcss`).

| Option | Pros | Cons | Verdict |
|---|---|---|---|
| **ESLint v9 flat config + `eslint-plugin-jsx-a11y` + Prettier** | Full WCAG/ARIA JSX lint coverage, mature React Hooks lint rules, Tailwind class sorting | Two tools, slightly slower than Rust linters | **Recommended** |
| Biome | Single fast Rust tool for lint + format | Narrower JSX a11y rule set and fewer React-specific plugins than ESLint (`re-check at implementation`) | Viable runner-up |

## Open questions

1. Will `frontend/` live inside the same monorepo as `backend/` (assumed here so `api-types:gen` reads `../backend/openapi.json` directly), or in a separate repository? (Assumed monorepo per `01-architecture/overview.md` 3: single Docker image or multi-stage Dockerfile building SPA into FastAPI static files.)
2. Should `pnpm dev` also support running Storybook for isolated component development, or is MSW dev mode (`pnpm dev:mock`) + Vitest enough for a small team? (Recommendation: skip Storybook at launch—MSW dev mode covers every state in the real app shell with less maintenance.)

## Decisions needed

1. **Linter & formatter: ESLint v9 (+ `jsx-a11y`) + Prettier, or Biome?**
   - (a) ESLint v9 flat config (`typescript-eslint`, `react-hooks`, `jsx-a11y`) + Prettier.
   - (b) Biome (single binary for lint + format).
   - **Recommendation: (a).** Comprehensive `eslint-plugin-jsx-a11y` rules directly reinforce our WCAG 2.2 AA commitment (`testing.md` 5) without relying solely on runtime Axe tests.

2. **How are SSE event TypeScript types shared with the Python backend?**
   - (a) Register every SSE event payload Pydantic model in FastAPI's OpenAPI `components.schemas`, and generate both REST and SSE types with `openapi-typescript` in one pass.
   - (b) Maintain handwritten TypeScript interfaces in `src/lib/sse/types.ts` validated only by contract tests.
   - **Recommendation: (a).** Single source of truth in Python Pydantic models; schema drift breaks `pnpm api-types:check` in CI before merge.
