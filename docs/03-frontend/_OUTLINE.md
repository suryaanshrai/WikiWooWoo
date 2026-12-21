# Outline of 03-frontend/ (generated; do not edit)

Read slices with offset = L-number.

## `prebuilt-options.md` (154 lines)
- L9 1. Why WikiWooWoo is not a generic chat UI
- L18 2. Summary verdict matrix
- L37 3. Detailed evaluation: UI kits and registries
  - L39 3.1 shadcn/ui + registries — **Adopt**
  - L45 3.2 Vercel AI Elements — **Borrow**
  - L51 3.3 prompt-kit (`ibelick/prompt-kit`) — **Borrow**
  - L58 3.4 Open WebUI — **Borrow ideas only**
  - L68 3.5 assistant-ui — **Skip**
  - L74 3.6 LangGraph Agent Chat UI & `@langchain/react` — **Skip**
  - L78 3.7 CopilotKit / AG-UI — **Skip**
- L82 4. Detailed evaluation: motion and visual-effect libraries
  - L84 4.1 Motion (`motion` / `motion/react`) — **Adopt**
  - L91 4.2 motion-primitives (`ibelick/motion-primitives`) — **Borrow**
  - L96 4.3 libraries.dev / Thinking Orbs (`thinking-orbs`) — **Skip (optional opt-in)**
  - L103 4.4 Magic UI and Aceternity UI — **Skip**
- L107 5. Research map graph libraries (FR-16)
- L120 6. Recommended composition
- L144 Open questions
- L148 Decisions needed

## `screens.md` (293 lines)
- L9 1. Route map and global shell
  - L25 Global shell banners (shown at top of main pane when active)
- L30 2. Auth screens (D-54, SEC-1, SEC-2)
  - L34 2.1 Sign in (`/login`)
  - L43 2.2 Register (`/register`)
  - L47 2.3 Verify email (`/verify`)
  - L54 2.4 Forgot & Reset password (`/forgot-password`, `/reset-password`)
- L58 3. Chat list and sidebar (FR-17, D-29)
- L75 4. Chat view and composer (FR-1, FR-17, FR-18, D-27, D-61)
  - L77 4.1 Chat header
  - L82 4.2 Composer
  - L102 4.3 Empty chat state (`/new`)
- L108 5. Run block: timeline, budget, waits, clarification, cancel, and errors
  - L112 5.1 Question header
  - L115 5.2 Live run timeline (FR-5, FR-19, D-39)
  - L127 5.3 Budget meter (NFR-3, D-34)
  - L135 5.4 Queue position and Wikipedia wait states (NFR-1, D-40, D-63)
  - L143 5.5 Clarification card (FR-7, FR-21, D-53, D-66)
  - L153 5.6 Inactivity-ended state (FR-21, D-53, D-66, D-70)
  - L158 5.7 Cancel flow (FR-14, D-70)
  - L164 5.8 Run error states (`status === 'failed'`, REL-5, NFR-4)
- L173 6. Answer view, citations, popovers, sources rail, gaps, and notification status
  - L175 6.1 Post-validation answer reveal (FR-4, D-39)
  - L180 6.2 Inline citation chips, popovers, and the evidence trace (FR-4, D-52, `direction.md` 4)
  - L195 6.3 Sources rail and inline sources strip
  - L199 6.4 Gaps block (FR-4, `completed_with_gaps`)
  - L205 6.5 Notification status pill (FR-6, FR-9, FR-10)
- L217 7. Settings screen (`/settings`) (D-54, D-58, FR-1, FR-9, FR-18)
- L239 8. Research map screen (`/map`, `/chats/:chatId/map`) (FR-16, D-25, D-57)
- L271 9. Responsive behavior summary
- L281 Open questions
- L287 Decisions needed

## `skills-and-tooling.md` (132 lines)
- L9 1. Local development workflow
  - L13 1.1 Vite dev proxy (same-origin `/v1` + unbuffered SSE)
- L35 2. Backend-to-frontend type synchronization
- L46 3. Component registry & styling tooling
- L56 4. Browser verification & MCP tooling for implementation agents
- L66 5. Design & engineering review gates (skills checklist)
- L90 6. Package scripts and static tooling
- L121 Open questions
- L126 Decisions needed

## `stack.md` (246 lines)
- L9 1. Final stack and versions
  - L31 Key stack alternatives considered
- L40 2. CSP, theme, and safe content rendering
  - L42 2.1 Strict CSP compatibility (`07-deployment/reverse-proxy.md` 7, D-76)
  - L52 2.2 Light / dark theme (`10-ui-design/tokens.md` 10, D-58)
  - L56 2.3 Safe rendering of untrusted text (SEC-3, T10)
- L62 3. Folder structure
- L116 4. Auth and token handling (ADR-012, D-54, D-69)
  - L118 4.1 Storage and lifecycle
  - L126 4.2 Multi-tab refresh rotation safety (critical)
- L157 5. Fetch-based SSE streaming client (ADR-006, ADR-012, D-69)
  - L161 5.1 Dual-stream architecture per tab
  - L170 5.2 Reconnect, `reauth`, watchdog, and deduplication
  - L201 5.3 Request idempotency (`request_id`, FR-1, NFR-2)
- L208 6. Notifications: ACK, multi-tab dedupe, and permission UX (FR-6, FR-9, FR-10, REL-4)
  - L210 6.1 Multi-tab delivery and ACK protocol
  - L222 6.2 Notification permission UX
- L234 Open questions
- L240 Decisions needed

## `testing.md` (139 lines)
- L9 1. Testing pyramid
- L27 2. Unit tests (Vitest)
- L41 3. Component & stream integration tests (Testing Library + MSW v2)
  - L43 3.1 Mocking SSE streams with MSW v2
  - L79 3.2 Component test coverage matrix
- L91 4. End-to-end tests (Playwright + Mailpit)
  - L95 Required E2E journeys
- L111 5. Accessibility testing (WCAG 2.2 AA)
- L122 6. CI gating
- L130 Open questions
- L136 Decisions needed

