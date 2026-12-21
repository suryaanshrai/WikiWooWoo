# Outline of 10-ui-design/ (generated; do not edit)

Read slices with offset = L-number.

## `accessibility.md` (239 lines)
- L9 Target standard
- L29 1. Keyboard navigation and shortcut map (`direction.md` 5)
  - L31 1.1 Landmarks and skip links (SC 2.4.1)
  - L40 1.2 Global and screen shortcuts
- L60 2. Focus management and visibility
  - L62 2.1 Focus ring appearance (SC 2.4.7, 2.4.11, 2.4.13)
  - L74 2.2 Focus movement and restoration rules
- L86 3. `aria-live` strategy for live streaming without screen-reader spam (FR-5, FR-19, SC 4.1.3)
  - L90 3.1 Dedicated live announcer architecture
  - L96 3.2 Exact SSE event -> screen-reader announcement map
  - L115 3.3 Clearing announcements
- L118 4. Colour-independent states and contrast verification (SC 1.4.1, 1.4.3, 1.4.11)
  - L132 Additional contrast verification (completing `tokens.md` 3.3)
- L145 5. Hover/focus popovers and target sizing (SC 1.4.13, SC 2.5.8)
  - L147 5.1 Citation popover & tooltips (SC 1.4.13 Content on Hover or Focus)
  - L153 5.2 Minimum target size (SC 2.5.8)
- L157 6. Reduced motion and animation safety (`motion.md` 6, WCAG 2.3.3)
- L164 7. Research map accessibility (FR-16, `visualization.md` 7)
- L172 8. Theme, Forced Colors (`forced-colors`), and Zoom/Reflow (`tokens.md` 10)
  - L174 8.1 Zero-JS system theme + `<meta name="color-scheme">` override (D-58)
  - L178 8.2 Windows High Contrast / `forced-colors: active`
  - L201 8.3 Text resize (200%) and Reflow (400% at `320 CSS px`, SC 1.4.4, 1.4.10, 1.4.12)
- L210 9. Verification and testing checklist (aligned with `03-frontend/testing.md`)
- L220 Open questions
- L225 Decisions needed

## `components.md` (335 lines)
- L9 1. Shared component rules
- L20 2. Anatomy of a RunBlock
- L41 3. Component specifications
  - L43 3.1 Composer and mode toggle (FR-1, FR-18, D-27, D-61)
  - L63 3.2 Run timeline item (FR-5, FR-19, D-39)
  - L74 3.3 Stage headline (FR-19, D-39)
  - L93 3.4 Collapsible step (internal details, D-39, NFR-4, SEC-3)
  - L110 3.5 Citation chip and popover (FR-4, D-52, signature move)
  - L131 3.6 Gaps block (FR-4, `completed_with_gaps`, D-41)
  - L144 3.7 Source card and sources rail (FR-4, FR-12, `direction.md` 4 & 5)
  - L162 3.8 Clarification card (FR-7, FR-21, D-53, D-66)
  - L176 3.9 Queue banner, Wikipedia wait, and budget meter (NFR-1, NFR-3, D-34, D-40)
  - L200 3.10 Notification status pill and toast (FR-6, FR-9, FR-10, D-66)
  - L222 3.11 Empty states
  - L234 3.12 Skeletons
  - L242 3.13 Run error, cancellation, and global shell callouts
  - L260 3.14 Command palette (`Ctrl/Cmd+K`, Arc/Raycast reference, `direction.md` 5)
  - L271 3.15 Research map graph nodes, edges, and cluster palette (FR-16, D-57, `tokens.md` 3.2)
- L311 Open questions
- L317 Decisions needed

## `direction.md` (117 lines)
- L9 1. What we are designing
- L17 2. Mood in one paragraph
- L21 3. What "minimal premium" means here, concretely
- L33 4. Signature move: the evidence trace
- L43 5. How each reference informs a specific choice
- L54 6. Do and don't
- L67 7. Anti-slop rules (binding)
- L87 8. Voice in the UI
- L95 Open questions
- L101 Decisions needed

## `motion.md` (208 lines)
- L9 1. Motion principles
- L23 2. Duration, easing, and spring tokens
  - L27 2.1 Duration scale
  - L38 2.2 Easing curves
  - L48 2.3 Spring tokens (`motion/react`)
- L59 3. Composited-properties discipline (`transform` and `opacity` only)
- L73 4. Per-interaction motion specifications
  - L77 4.1 Composer & mode toggle
  - L82 4.2 Stage headline arrival (FR-19, D-39)
  - L87 4.3 Collapsible internal step
  - L92 4.4 Budget meter pips (NFR-3)
  - L96 4.5 Queue & Wikipedia wait transitions (NFR-1, D-40)
  - L100 4.6 Clarification card (FR-7, D-53)
  - L106 4.7 Citation chip, popover & evidence trace (signature move, `direction.md` 4)
  - L114 4.8 Timeline auto-fold on completion (D-39)
  - L120 4.9 The answer reveal after validation (the one authored moment, `direction.md` 3 & 5)
  - L136 4.10 Toasts, dialogs, and mobile drawers
  - L141 4.11 Research map motion (aligned with `11-research-map/visualization.md` 8)
- L152 5. View Transitions API (progressive enhancement)
- L164 6. Reduced motion (`prefers-reduced-motion: reduce`)
- L187 Open questions
- L192 Decisions needed

## `screens.md` (481 lines)
- L11 1. Global shell anatomy (`>=1280 px`)
- L39 2. Chat screen — Idle / empty state (`/` or new chat)
- L69 3. Chat screen — Streaming & wait states (`/chats/:chatId`)
- L123 4. Chat screen — Clarification & inactivity-ended states
  - L125 4.1 Awaiting clarification (`status === 'awaiting_clarification'`, FR-7, D-53)
  - L159 4.2 Ended due to inactivity (`cancelled` / `inactivity_timeout`, D-53, D-66)
- L176 5. Chat screen — Answered state (evidence trace, popover, gaps, sources rail)
- L221 6. Chat screen — Error, cancelled, and archived states
  - L223 6.1 Failed run (`status === 'failed'`)
  - L244 6.2 Archived chat banner (D-70)
- L255 7. Chat list / sidebar states (FR-17)
- L284 8. Research map screen (`/map` and `/chats/:chatId/map`, FR-16, D-57)
  - L286 8.1 Graph view (`>=1024 px`)
  - L315 8.2 Accessible List view (toggle or default `<768 px`)
- L334 9. Responsive behaviour across breakpoints (`tokens.md` 8)
  - L344 9.1 Mobile Chat answered (`375 px`) & Mobile Map List (`375 px`)
- L378 10. Auth screens (`/login`, `/register`, `/verify`, `/forgot-password`, `/reset-password`, D-54)
- L409 11. Settings screen (`/settings`, D-54, D-58, FR-1, FR-9, FR-18)
- L462 Open questions
- L467 Decisions needed

## `tokens.md` (279 lines)
- L7 1. Font choices and licences
- L19 2. Type scale
- L43 3. Colour system
  - L45 3.1 Approach
  - L52 3.2 Semantic tokens
  - L86 3.3 Contrast checks (WCAG 2.2 AA)
- L108 4. Spacing
- L128 5. Radii
- L140 6. Elevation and shadows
- L153 7. Z-index
- L169 8. Breakpoints
- L184 9. Icons
- L188 10. CSS variables and Tailwind sketch
- L251 Open questions
- L257 Decisions needed

