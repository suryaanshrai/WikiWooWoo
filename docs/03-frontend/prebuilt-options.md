# Prebuilt UI options and component evaluation

Status: draft v0.1 (2026-12-21). Owner: frontend (`docs/03-frontend/`).

Requirements: FR-4, FR-5, FR-7, FR-11, FR-16, FR-17, FR-18, FR-19, NFR-3, SEC-3. Decisions: D-15, D-16, D-27, D-36, D-39, D-52, D-57, D-58, D-61, D-69.

Related docs: `stack.md` (final stack), `screens.md` (screen behavior), `../10-ui-design/direction.md` (visual language and binding anti-slop rules), `../10-ui-design/tokens.md`, `../11-research-map/visualization.md`.

## 1. Why WikiWooWoo is not a generic chat UI

D-15 asks us to prefer ready-made React chat and agent UI building blocks where they fit. Before evaluating individual libraries, four agreed architectural decisions narrow what actually fits:

1. **Research timeline, not token-streamed chat (D-39, FR-19).** The live stream carries structured stage headlines (`visibility = 'headline'`) and collapsible internal steps (`visibility = 'detail'`). The final answer is revealed only *after* citation validation as claim-level JSON (`answers.body` + `citations` snapshots, D-52), never streamed token-by-token. Libraries optimized around Markdown token-streaming chat bubbles solve the wrong problem.
2. **Custom two-stream bearer SSE, no Agent Server (D-36, D-69, ADR-006, ADR-012).** We run open-source LangGraph inside FastAPI with our own Postgres queue, `request_id` idempotency, and two `fetch`-based SSE endpoints (`/v1/stream` and `/v1/runs/{id}/events` with `Last-Event-ID`). Libraries coupled to LangGraph Agent Server, Vercel AI SDK `useChat`, or AG-UI add an unnecessary translation layer.
3. **Mode-only user choice (D-61).** Users pick only **fast** or **detailed** per question (FR-18), never an LLM provider or model. Model-picker toolbars and multi-model comparison views from generic AI UIs do not apply.
4. **Minimal-premium craft and binding anti-slop rules (D-16, D-58, `10-ui-design/direction.md` section 7).** No shimmering "thinking" text, no gradients, no violet/lavender, no glassmorphism, no SaaS card grids, and one signature move (the **evidence trace** linking claim, popover passage, source card, timeline step, and research map node). Any adopted kit must let us own its markup and styling cleanly under our OKLCH tokens (`10-ui-design/tokens.md`) and strict CSP (`07-deployment/reverse-proxy.md` section 7).

## 2. Summary verdict matrix

| Candidate | Category | Licence | Verdict | Why |
|---|---|---|---|---|
| **shadcn/ui** (+ official registries) | Base primitives & registry | MIT | **Adopt** | Copy-paste source ownership on Radix UI + Tailwind v4; zero lock-in; restyles cleanly to `tokens.md` and CSP `style-src 'self'`. |
| **Motion** (`motion/react`) | Animation engine | MIT | **Adopt** | Best-in-class React layout transitions, collapsible height reveals, and `MotionConfig reducedMotion="user"` via lightweight `LazyMotion`. |
| **Sigma.js v4 + graphology** | Research map renderer | MIT | **Adopt** | WebGL headroom for ~3,200 nodes, reducer-based hover/filter/focus, ForceAtlas2 worker; aligns with `11-research-map/visualization.md`. |
| **Vercel AI Elements** | Agent UI registry (shadcn) | MIT (re-check at implementation) | **Borrow** | Copy structural markup for collapsible `Reasoning` / `Task` / `Tool` step blocks and composer ergonomics; strip AI SDK runtime and shimmer effects. |
| **prompt-kit** (`ibelick/prompt-kit`) | AI UI blocks (shadcn) | MIT | **Borrow** | Borrow smart auto-scroll (`ChatContainer` / "Jump to latest") and prompt-input / compact source-chip patterns; restyle to `tokens.md`. |
| **motion-primitives** (`ibelick/motion-primitives`) | Motion micro-blocks | MIT | **Borrow** | Borrow clean `Disclosure` / `TransitionPanel` patterns only; skip decorative text/scroll effects. |
| **Open WebUI** | Full AI web app (Svelte) | Open WebUI License / BSD-3-derived (re-check at implementation) | **Borrow ideas** | Different framework (Svelte), monolithic; borrow UX patterns for inline citation popovers, collapsible source drawers, sidebar chat management, and API key settings. |
| **libraries.dev / Thinking Orbs** (`thinking-orbs`) | Animated status orbs | MIT | **Skip (optional opt-in)** | Neat 9-state dotted orb indicator, but `direction.md` specifies a quiet pulsing dot next to the live headline. Kept as a clean optional swap (Decisions needed 1). |
| **assistant-ui** | Chat UI framework | MIT | **Skip** | Tightly coupled to streaming `Thread`/`Message` runtimes; fighting its abstractions for our structured timeline, clarification interrupts, and claim JSON costs more than shadcn primitives. |
| **LangGraph Agent Chat UI** & **`@langchain/react`** | LangGraph official UI/hook | MIT | **Skip** | Agent Chat UI is archived read-only (2026-11-03), Next.js, and Agent-Server-only (`08-langgraph/features.md` 11); `@langchain/react` requires implementing the Agent Streaming Protocol. |
| **CopilotKit / AG-UI** | Agent copilot framework | MIT | **Skip** | Heavy framework requiring an AG-UI backend protocol; built for embedded copilots and generative UI rather than a standalone durable research workspace. |
| **Magic UI** & **Aceternity UI** | Marketing / visual effect kits | MIT core + paid Pro | **Skip** | Spotlights, beams, gradient text, and card glow directly violate `10-ui-design/direction.md` anti-slop rules. |
| **react-force-graph (2D)** | Graph renderer (Canvas) | MIT | **Fallback** | Viable MVP fallback for Research Map if custom Sigma WebGL node programs slow Phase 1; Canvas 2D degrades with dense labels. |
| **Cytoscape.js** / **React Flow** | Graph renderers | MIT | **Skip** | Cytoscape WebGL is provisional; React Flow is DOM/SVG for editable node diagrams, wrong for 1,600–3,200 node force graphs. |

## 3. Detailed evaluation: UI kits and registries

### 3.1 shadcn/ui + registries — **Adopt**
- **What it is:** Copy-paste accessible React components built on headless primitives (Radix UI, or Base UI in newer registries) and Tailwind CSS ([ui.shadcn.com](https://ui.shadcn.com/), MIT).
- **What we adopt:** `Button`, `Input`, `Textarea`, `Dialog`, `Popover`, `Tooltip`, `Collapsible`, `DropdownMenu`, `Switch`, `Tabs`, `Badge`, `ScrollArea`, `Separator`, `Skeleton`, and `Command` (cmdk) for the optional `Cmd/Ctrl+K` palette (`direction.md` 5).
- **Why it fits:** We own every line of component code inside `src/components/ui/`. We map shadcn CSS variables directly to our OKLCH semantic tokens (`10-ui-design/tokens.md` section 10), swap its `.dark` class strategy to `<meta name="color-scheme">` + `light-dark()`, use `lucide-react` icons (matching `tokens.md` section 9), and audit every component against CSP `style-src 'self'`.
- **Watch-out:** Audit the toast component (`sonner` vs Radix Toast) before installing: if `sonner` injects a runtime `<style>` tag, it will trip `style-src 'self'` (`07-deployment/reverse-proxy.md` 7). Either import its static CSS stylesheet or use a minimal Tailwind-styled toast region built on Radix Toast.

### 3.2 Vercel AI Elements — **Borrow**
- **What it is:** A shadcn-compatible registry of composable AI components (`elements.ai-sdk.dev`, [github.com/vercel/ai-elements](https://github.com/vercel/ai-elements) — verify exact repo URL and licence at implementation) designed for the Vercel AI SDK (`useChat`). Includes `Conversation`, `Message`, `PromptInput`, `Reasoning`, `Tool`, `Task`, and `Sources`.
- **What we borrow:** Structural layout and ARIA patterns from its collapsible `Reasoning` / `Task` / `Tool` step components and `PromptInput` keyboard handling (Shift+Enter newline, Enter submit, auto-resize).
- **What we drop:** All `ai` / `@ai-sdk/react` runtime imports, token-streaming Markdown helpers, model-selector dropdowns (D-61), and any shimmering "Thinking..." animation (`direction.md` anti-slop #14).
- **How:** Copy only the 2–3 relevant component templates into `src/features/runs/` as plain React components typed against our own `RunEvent` schema, then restyle with `tokens.md`.

### 3.3 prompt-kit (`ibelick/prompt-kit`) — **Borrow**
- **What it is:** Open-source copy-paste AI building blocks for shadcn/Tailwind ([github.com/ibelick/prompt-kit](https://github.com/ibelick/prompt-kit), MIT). Includes `PromptInput`, `ChatContainer`, `ScrollButton`, `Reasoning`, `Source`, `Tool`, and `Loader`.
- **What we borrow:**
  - Smart auto-scroll behavior (`ChatContainer` + `ScrollButton`): sticks to the bottom while a run is emitting headlines unless the user scrolls up, then surfaces the `radius-full` "Jump to latest" pill (`tokens.md` 5).
  - Compact `Source` hover-card structure as a starting point for our citation popover (rebuilt around our claim-level evidence trace and D-52 passage snapshots).
- **What we drop:** Streaming Markdown components, file-upload widgets, and animated text loaders.

### 3.4 Open WebUI — **Borrow ideas only**
- **What it is:** Self-hosted AI web interface built on **Svelte + Vite + Tailwind CSS** ([openwebui.com](https://openwebui.com/), [github.com/open-webui/open-webui](https://github.com/open-webui/open-webui)).
- **Why we cannot adopt code:** Svelte framework (D-15 fixes React + Vite) and tightly integrated with its own Python backend/RAG stack.
- **UX ideas worth borrowing:**
  - **Inline numbered citation pills** paired with a clickable/hoverable source excerpt preview showing exact chunk text and source link (maps directly to FR-4 and D-52 snapshots).
  - **Collapsible tool/search drawers** keeping raw retrieval details tucked behind clean stage summaries (maps to FR-19 and D-39).
  - **Chat sidebar ergonomics**: quick filter/search over past chats, inline rename, archive toggle, and clean grouping by recency (Today, Yesterday, Previous 7 days, Older) (maps to FR-11, FR-17).
  - **Account Settings -> API keys panel**: clear copy-once secret reveal, prefix display, and revocation list (maps to D-54 personal API tokens).
- **Ideas explicitly skipped:** Multi-model parallel comparison (contradicts D-61), document/PDF uploads, voice STT/TTS, and sandboxed code execution.

### 3.5 assistant-ui — **Skip**
- **What it is:** Composable React library (`@assistant-ui/react`, [github.com/assistant-ui/assistant-ui](https://github.com/assistant-ui/assistant-ui), MIT) built around a `Thread` / `Message` / `Composer` runtime abstraction with adapters for Vercel AI SDK, LangGraph, and custom runtimes.
- **Why skip:**
  - Our primary unit inside a chat is a **Run** (`status`, `phase`, `queued_reason`, `budget`, `clarification`, `run_events`, structured `answer` with claim-level `citations` and `gaps`, and `notification` status), not a flat list of user/assistant text messages.
  - Implementing a custom `ExternalStoreRuntime` adapter to squeeze our two-stream SSE architecture, clarification interrupt cards, and post-validation claim JSON into `ThreadMessageLike` parts adds indirection without saving code—every domain widget (budget meter, Wikipedia wait state, clarification card, evidence-trace answer, gaps block) still has to be written by us.

### 3.6 LangGraph Agent Chat UI & `@langchain/react` — **Skip**
- **Agent Chat UI** ([github.com/langchain-ai/agent-chat-ui](https://github.com/langchain-ai/agent-chat-ui)): Archived (read-only) since 2026-11-03 (`08-langgraph/features.md` section 11), built on Next.js rather than Vite, and requires LangGraph Agent Server (rejected by D-36).
- **`@langchain/react` (`useStream`, v2.1.1, MIT):** Works in React, but its reconnect/rejoin (`hydrate()`) requires LangGraph Agent Server or implementing the Agent Streaming Protocol on our backend (`08-langgraph/features.md` 11). Our backend already exposes two tiny, standard SSE endpoints with `Last-Event-ID` replay (ADR-006, ADR-012); a ~120-line in-house `fetch` SSE reader is simpler, smaller, and matches our exact event schema and bearer-refresh lifecycle.

### 3.7 CopilotKit / AG-UI — **Skip**
- **What it is:** Open-source React framework (`@copilotkit/react-core`, `@copilotkit/react-ui`, [github.com/CopilotKit/CopilotKit](https://github.com/CopilotKit/CopilotKit), MIT) built around the bi-directional **AG-UI** agent-user protocol.
- **Why skip:** Designed for embedding AI copilots inside existing apps and streaming generative UI components over AG-UI. Adopting it would force our FastAPI backend to speak AG-UI in addition to our durable Postgres run API, while still not solving our custom requirements (per-user/global queue positions, `request_id` idempotency, 3 h clarification expiry, notification ACKs, or research map).

## 4. Detailed evaluation: motion and visual-effect libraries

### 4.1 Motion (`motion` / `motion/react`) — **Adopt**
- **What it is:** The React animation library formerly known as Framer Motion ([motion.dev](https://motion.dev/), npm `motion`, MIT core; verify exact latest major version at implementation — 12.x/15.x).
- **Why adopt:**
  - `AnimatePresence` + `layout` animations handle the exact subtle transitions D-16 and `direction.md` call for: settling stage headlines, smooth collapsible step expansion, the post-validation answer reveal, sliding side panels, and critically damped layout shifts (no bounce except the one completion tick).
  - `<MotionConfig reducedMotion="user">` enforces `prefers-reduced-motion` globally in one wrapper.
  - `LazyMotion` with `domAnimation` keeps the gzipped footprint small (~15–18 KB, re-check at implementation) compared to the full bundle, and animates via JS CSSOM `transform`/`opacity` without violating CSP `style-src 'self'`.

### 4.2 motion-primitives (`ibelick/motion-primitives`) — **Borrow**
- **What it is:** Copy-paste micro-interaction primitives built on Tailwind + Motion ([github.com/ibelick/motion-primitives](https://github.com/ibelick/motion-primitives), MIT).
- **What we borrow:** Lightweight structural recipes (`Disclosure` for smooth collapsible internal steps, `TransitionPanel` for switching between node-detail and summary views in the Research Map panel).
- **What we skip:** Text scramble, typewriter/word-by-word reveals (forbidden by D-39), border trails, glow effects, and scroll-triggered entrances (`direction.md` anti-slop #11).

### 4.3 libraries.dev / Thinking Orbs (`thinking-orbs`) — **Skip (optional opt-in)**
- **What it is:** Animated dotted thought-orb status indicators (`thinking-orbs`, MIT, from [libraries.dev](https://libraries.dev/) by Jakub Antalik; re-check package details and bundle weight at implementation) offering 9 tuned AI activity states (e.g., thinking, searching, compacting) with light/dark mode support.
- **Assessment against `10-ui-design/direction.md`:**
  - Pro: Could map neatly onto our active run phases (`analyzing`, `searching`, `reading`, `retrieving`, `writing`, `validating`) as a tiny 14–16 px monochrome/accent-tinted glyph next to the live stage headline, giving a refined, alive feel (D-16) without shimmering text.
  - Con: `direction.md` anti-slop #14 explicitly prescribes a small pulsing dot next to the live headline, and adding an animated orb dependency risks looking decorative if not strictly constrained to our neutral/accent palette and frozen under `prefers-reduced-motion`.
- **Recommendation:** Skip by default to keep the visual language strictly aligned with `direction.md` (CSS pulsing dot + crisp lucide icons), or allow it strictly as a drop-in swap for the single 16 px active-stage indicator if the user prefers it (see Decisions needed 1).

### 4.4 Magic UI and Aceternity UI — **Skip**
- **What they are:** Copy-paste Tailwind + Motion visual effect libraries ([magicui.design](https://magicui.design/), [ui.aceternity.com](https://ui.aceternity.com/); free tiers + paid Pro templates).
- **Why skip:** Their signature components (animated beams, meteors, aurora/gradient backgrounds, 3D hover cards, shimmering buttons, spotlight borders) are built for marketing hero pages and directly violate `10-ui-design/direction.md` anti-slop rules (#2 no gradients/glass, #3 no violet/neon, #11 no scroll choreography, #12 no decorative bounce).

## 5. Research map graph libraries (FR-16)

Evaluated in detail in `../11-research-map/visualization.md` section 1; summarized here from a frontend bundle and React integration perspective:

| Library | Rendering | Bundle impact | React integration | Verdict |
|---|---|---|---|---|
| **Sigma.js v4 + graphology + `graphology-layout-forceatlas2`** | WebGL | Lazy-loaded on `/map` route only (0 KB on chat route) | Thin ~60-line custom React wrapper around `new Sigma(graph, container)` (or `@react-sigma/core` if updated for Sigma v4; re-check at implementation) | **Adopt** |
| **react-force-graph (2D)** | Canvas 2D | Lazy-loaded on `/map` | Native React component | **Fallback** (Phase 1 MVP only if Sigma custom node programs prove slow to build) |
| **Cytoscape.js** | Canvas (WebGL preview) | Heavy | `react-cytoscapejs` (unmaintained) or custom wrapper | **Skip** |
| **React Flow (`@xyflow/react`)** | DOM / SVG | Medium | Native React | **Skip** (DOM bottleneck above a few hundred nodes; wrong interaction model) |

**Frontend integration rule:** `sigma`, `graphology`, and the ForceAtlas2 web worker are strictly code-split behind `React.lazy()` on the Research Map routes so the main chat bundle stays fast.

## 6. Recommended composition

```mermaid
flowchart TB
  subgraph Base["Adopted core"]
    SH["shadcn/ui (Radix + Tailwind v4)<br/>owned in src/components/ui/"]
    MO["Motion (LazyMotion + domAnimation)<br/>transform/opacity only"]
    SG["Sigma.js v4 + graphology<br/>lazy-loaded on /map only"]
  end
  subgraph Borrowed["Borrowed patterns (copied & restyled)"]
    AE["Vercel AI Elements<br/>collapsible step & tool blocks"]
    PK["prompt-kit<br/>smart auto-scroll & prompt input"]
    OW["Open WebUI ideas<br/>citation popovers, sidebar, API tokens"]
  end
  subgraph Domain["Custom WikiWooWoo domain UI"]
    TL["RunTimeline (headlines, budget, queue, Wiki wait)"]
    CL["ClarificationCard & Inactivity marker"]
    AN["Evidence-trace AnswerView (claim JSON + popovers + gaps)"]
    RM["ResearchMap (WebGL + accessible List view + Insights)"]
  end
  Base --> Domain
  Borrowed --> Domain
```

## Open questions

1. Does `@react-sigma/core` support Sigma.js v4 cleanly at implementation time, or should we write our own ~60-line `SigmaCanvas` wrapper directly on `sigma` + `graphology`? (Default plan: thin direct wrapper unless `@react-sigma/core` explicitly supports v4 and React 19.)
2. Will `10-ui-design/components.md` specify a `Cmd/Ctrl+K` command palette in v1 (`direction.md` 5 mentions it as a decision)? If yes, we include shadcn's `Command` (`cmdk`).
3. Does the chosen version of `shadcn/ui` at implementation default to Radix UI or Base UI? Both are accessible and MIT; check compatibility with React 19 and our CSP rules.

## Decisions needed

1. **Active-stage activity indicator: CSS pulsing dot (`direction.md`) or `libraries.dev` Thinking Orbs (D-15)?**
   - (a) Quiet CSS pulsing dot (accent/neutral) next to the live stage headline, matching `10-ui-design/direction.md` anti-slop #14.
   - (b) `thinking-orbs` (`libraries.dev/orbs`) constrained to a single 16 px monochrome/accent slot next to the live headline, mapping orb states to run phases (`analyzing`, `searching`, `reading`, `writing`), static under `prefers-reduced-motion`.
   - (c) Subtle rotating lucide icon per phase (`Search`, `BookOpen`, `CheckCircle`).
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Zero extra dependency; 100% consistent with `direction.md`; calm | Less visually distinctive than a phase-specific glyph |
   | (b) | Distinct, alive feel (D-16); uses a library the user flagged (D-15) | Extra dependency; needs palette restraint and reduced-motion verification |
   | (c) | Uses existing icon set; conveys phase clearly | Spinning icons can read as generic spinners |
   - **Recommendation: (a)** to stay strictly aligned with `10-ui-design/direction.md`; **(b)** is a clean, isolated single-component swap if the user wants the orb look.

2. **shadcn/ui headless primitive layer: Radix UI or Base UI?**
   - (a) Radix UI (`@radix-ui/react-*`), the mature shadcn default.
   - (b) Base UI (`@base-ui-components/react`), newer unstyled primitives by the MUI/Floating UI authors.
   - **Recommendation: (a).** Radix UI has the widest community battle-testing, matches `prompt-kit` and `Vercel AI Elements` snippets we borrow from, and works cleanly with Tailwind v4 and React 19 (verify peer deps at install).
