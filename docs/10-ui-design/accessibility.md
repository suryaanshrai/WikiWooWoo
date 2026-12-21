# Accessibility specification

Status: draft v0.1 (2026-12-21). Owner: UI design (`docs/10-ui-design/`).

Requirements: FR-4, FR-5, FR-6, FR-7, FR-9, FR-14, FR-16, FR-17, FR-18, FR-19, FR-21, NFR-1, NFR-3. Decisions: D-11, D-16, D-27, D-39, D-52, D-53, D-57, D-58, D-66.

Related docs: `direction.md`, `tokens.md` (contrast table, `<meta name="color-scheme">`), `motion.md` (reduced motion), `components.md`, `screens.md`, `../03-frontend/testing.md` (`@axe-core/playwright`, `jsx-a11y`), `../11-research-map/visualization.md` (section 7 list view).

## Target standard

**WCAG 2.2 Level AA** across every route, light and dark theme, and responsive breakpoint (`[W3C WCAG 2.2](https://www.w3.org/TR/WCAG22/)`, re-check errata at implementation).

Key WCAG 2.2 AA criteria that directly govern WikiWooWoo's distinctive UI:

| Criterion | Name | Where it bites in WikiWooWoo |
|---|---|---|
| SC 1.4.1 | Use of Color | Status badges, budget pips, evidence trace claim highlight, Research Map clusters |
| SC 1.4.3 | Contrast (Minimum) | Light/dark text tokens (`>= 4.5:1`), citation highlight text, warning text on `warning-subtle` |
| SC 1.4.10 | Reflow | `320 CSS px` (400% zoom at 1280 px) without horizontal scrolling |
| SC 1.4.11 | Non-text Contrast | `border-control`, focus ring, segmented pips, Research Map nodes (`>= 3:1`) |
| SC 1.4.13 | Content on Hover or Focus | Citation popover & mode-toggle tooltips (dismissible, hoverable, persistent) |
| SC 2.1.1 / 2.1.2 | Keyboard / No Keyboard Trap | Chat composer, timeline disclosures, citation popovers, dialogs, Research Map list view |
| SC 2.1.4 | Character Key Shortcuts | Single-key shortcuts (`/`, `j`/`k`) active **only** when focus is outside inputs/textareas |
| SC 2.2.1 | Timing Adjustable | Clarification 3-hour expiry (D-53) — explained clearly with live remaining time + browser reminder |
| SC 2.4.11 / 2.4.13 | Focus Not Obscured / Focus Appearance | Sticky header and composer never hide focused elements (`scroll-margin`); crisp 2 px `--focus` ring |
| SC 2.5.8 | Target Size (Minimum) | Inline `[1]` citation chips (`>= 24 × 24 px` hit area) and icon buttons (`32 × 32 px`) |
| SC 4.1.3 | Status Messages | Streaming stage headlines, queue updates, clarification needed, run finished without focus steal |

## 1. Keyboard navigation and shortcut map (`direction.md` 5)

### 1.1 Landmarks and skip links (SC 2.4.1)
Every authenticated page exposes semantic HTML5 landmarks in clean DOM order:
1. **Skip link** (first tabbable element, visually hidden until focused at `z-skip: 80`): `"Skip to main content"` -> focuses `<main id="main-content" tabindex="-1">`. On `/map`, a second skip link inside `<main>` jumps directly to **"View as list"**.
2. `<nav aria-label="Chats and navigation">` (sidebar).
3. `<header>` (chat/page title and primary actions).
4. `<main id="main-content">` (thread / map / settings).
5. `<aside aria-label="Sources">` (Sources rail on `>=1280 px`) or `<aside aria-label="Research map details">` (Map right panel).
6. Toast region (`role="region" aria-label="Notifications"`).

### 1.2 Global and screen shortcuts

Single-character shortcuts are **disabled whenever focus is inside `<input>`, `<textarea>`, `<select>`, or `[contenteditable]`** (WCAG 2.1.4). Modifier shortcuts (`Ctrl/Cmd+...`) work globally except where noted.

| Shortcut | Scope | Action |
|---|---|---|
| `Ctrl/Cmd + K` | Global | Open Command Palette (`components.md` 3.14; or focus sidebar search if palette deferred) |
| `Ctrl/Cmd + B` | Global | Toggle sidebar open / closed |
| `Ctrl/Cmd + Shift + O` | Global | Start a new chat |
| `Escape` | Global | Dismiss topmost popover / tooltip / menu / dialog / mobile drawer, or unpin citation popover |
| `Enter` | Composer | Submit question (`Shift + Enter` inserts newline, `03-frontend/screens.md` Decisions needed 1) |
| `Tab` / `Shift + Tab` | Thread | Moves logically: question header -> Cancel (if active) -> timeline step toggles -> inline citation chips -> Gaps links -> Sources -> Composer |
| `Enter` / `Space` | Citation chip | Pin / unpin Citation Popover and activate full evidence trace |
| `ArrowLeft` / `ArrowRight` | Mode toggle (`radiogroup`) | Switch between **Fast** and **Detailed** |
| `ArrowUp` / `ArrowDown` | Clarification options (`radiogroup`) | Select clarification option |
| `/` | Research Map (outside inputs) | Focus node search input (`visualization.md` 7) |
| `ArrowUp` / `ArrowDown` | Research Map List view | Move selection through clusters, topics, questions, and articles |
| `Enter` | Research Map List view | Open selected item's detail panel (and focus node if switching to Graph) |
| `g` then `m` / `g` then `s` | Global (outside inputs) | Go to Research Map / Go to Settings (optional power chords; never override browser shortcuts) |

## 2. Focus management and visibility

### 2.1 Focus ring appearance (SC 2.4.7, 2.4.11, 2.4.13)
- Use `:focus-visible` everywhere so mouse clicks stay clean while keyboard focus is unmistakable:
  ```css
  :focus-visible {
    outline: 2px solid var(--focus);
    outline-offset: 2px;
    border-radius: inherit;
  }
  ```
- `--focus` (`#326ad9` light, `#83b0ff` dark) achieves `4.79–8.36:1` against `bg` and `surface-2` (`tokens.md` 3.3), comfortably clearing SC 1.4.11 and SC 2.4.13 (`>= 3:1`, 2 px perimeter).
- **Never obscured (SC 2.4.11):** Apply `scroll-margin-top: 72px` (sticky header height + breathing room) and `scroll-margin-bottom: 140px` (sticky composer height + breathing room) to focusable elements inside `<main>` so `Tab` navigation never lands behind the header or composer.

### 2.2 Focus movement and restoration rules

| Trigger | Focus rule |
|---|---|
| **Dialog / Command palette / Mobile drawer opens** | Focus moves to the first interactive element inside (e.g., search input in Command Palette, close/first action in dialog); background marked `inert` (native `<dialog>.showModal()` or Radix Dialog focus trap). |
| **Dialog / Drawer / Pinned Citation Popover closes** | Focus returns strictly to the exact trigger element that opened it (e.g., the `[1]` citation chip or `Create token` button). |
| **Citation Popover opened via keyboard focus (unpinned)** | Focus stays on the `[1]` chip so `Tab` continues smoothly through the sentence; pressing `Enter` or `Space` pins it and moves focus into the popover so the user can activate **"Open on Wikipedia"**. |
| **Clarification card appears** | Do **not** steal focus if the user is typing in the composer or reading another block. Announce via `aria-live` (section 3) and place the Clarification card cleanly in DOM order directly under the timeline. |
| **Clarification expires while user is viewing card** | If focus was inside the now-removed option buttons, move focus cleanly to the replacement Inactivity callout's **Ask again** button (`tabindex="-1"` heading fallback) so focus never drops to `<body>`. |
| **Answer arrives (`answer.ready`)** | Never yank focus away from the composer or an expanded timeline step. Announce readiness via the live region (section 3). |
| **Route change (SPA navigation)** | Update `document.title` (e.g., `"Treaty of Versailles — WikiWooWoo"`, `"Research map — WikiWooWoo"`) and move focus to `<main tabindex="-1">` or the page `<h1>` without visible ring flash (`focus({ preventScroll: false })`). |

## 3. `aria-live` strategy for live streaming without screen-reader spam (FR-5, FR-19, SC 4.1.3)

A live SSE research run can emit 25–60 events in 40 seconds (`searching`, multiple `article.*`, `retrieving`, `budget.updated`, `queue.position`, `waiting_wikipedia`, `writing`, `validating`, `judging`, `answer.ready`). Putting `aria-live="polite"` on the timeline container would read every detail row, queue tick, and elapsed timer aloud — drowning the user.

### 3.1 Dedicated live announcer architecture
Never place `aria-live` directly on the scrolling RunTimeline DOM. Instead, mount two visually hidden (`sr-only`) announcer elements per active app shell:

1. **Polite progress announcer (`role="status" aria-live="polite" aria-atomic="true"`):** Receives **throttled, deduplicated** stage headlines only (minimum `2,000 ms` debounce/coalesce window; if 3 phases pass quickly, announce only the latest).
2. **Urgent state announcer (`role="alert" aria-live="assertive" aria-atomic="true"`):** Reserved strictly for terminal errors, 503 service capacity pause, and clarification input required / expired.

### 3.2 Exact SSE event -> screen-reader announcement map

| SSE Event / State change | Live region | Announced? | Spoken phrasing |
|---|---|---|---|
| `run.queued` (initial) | `polite` | Yes (once) | *"Question queued. Waiting in line, position 3."* (or *"Waiting: you already have 2 active runs."*) |
| `queue.position` updates | None | **No** (prevents spam) | Visual update only; user can inspect status bar anytime |
| `phase` headline change (`searching`, `reading`, `writing`, `validating`, etc.) | `polite` (throttled `>=2 s`, latest wins) | Yes | Exact plain-language server headline, e.g. *"Searching Wikipedia for Treaty of Versailles"*, *"Checking every citation"* |
| `phase === 'waiting_wikipedia'` | `polite` | Yes (once on entry) | *"Waiting for Wikipedia, busy right now."* (Elapsed timer ticks are **never** announced) |
| `visibility = 'detail'` events (search hits, passages, `article.reused`, `budget.updated`) | None | **No** | Inspectable on demand by expanding the collapsible step |
| `article.failed` | None (live) | **No** during stream | Visible in timeline & reflected in final gaps summary; avoids interrupting active reading |
| `clarification.requested` | `assertive` | Yes | *"Action needed: which Mercury did you mean? Reply within 3 hours."* |
| `clarification.reminder` (30 min left, D-66) | `assertive` | Yes | *"Reminder: reply within 30 minutes to keep your question active."* |
| `answer.ready` / `run.finished` (`completed`) | `polite` | Yes | *"Research finished. Verified answer is ready with 4 citations."* |
| `run.finished` (`completed_with_gaps`) | `polite` | Yes | *"Research finished with gaps. Answer is ready; review what could not be verified."* |
| `run.finished` (`failed`) | `assertive` | Yes | *"Research failed: {plain reason}."* |
| `run.expired` (`inactivity_timeout`) | `assertive` | Yes | *"Question ended due to inactivity after 3 hours."* |
| `service.paused` (503 spend cap, D-67) | `assertive` | Yes | *"Daily service capacity reached. New questions are paused until 00:00 UTC."* |
| Map `map.progress` step changes | `polite` | Start & finish only | *"Generating research map summary."* -> *"Research map summary ready."* |

### 3.3 Clearing announcements
Clear the hidden live-region text node `1,000 ms` after writing (or toggle between two alternating slots) so identical consecutive messages (e.g., *"Copied to clipboard"*) re-announce reliably across NVDA, JAWS, and VoiceOver.

## 4. Colour-independent states and contrast verification (SC 1.4.1, 1.4.3, 1.4.11)

Colour **never** acts as the sole indicator of state, status, budget, evidence linkage, or graph category:

| Feature | Colour cue | Non-colour cue(s) |
|---|---|---|
| **Run & stage statuses** | `accent`, `success`, `warning`, `error` | Distinct `lucide-react` icon (`CircleCheck`, `TriangleAlert`, `CircleX`, `Clock`, `CircleHelp`, `Ban`) + explicit text label |
| **Notification status pills** | `-subtle` ground + semantic text | Distinct icon + full text (*"Delivered in browser"*, *"Emailed"*, *"Email retrying (attempt 2 of 5)"*) |
| **Budget meter pips** | Filled `accent` / `warning` vs `sunken` | Filled solid rectangle vs hollow bordered rectangle + numeric ratio (`2/3 searches`, `1/3 fetches`) + `role="meter"` |
| **Evidence trace (signature move)** | `cite-highlight` / `cite-highlight-strong` yellow | `1 px` solid bottom underline on hovered claim (`2 px` when pinned), `aria-expanded="true"` on chip, solid border highlight + badge outline on matching Source Card |
| **Form validation errors** | `error` border + text | `CircleX` icon + `aria-invalid="true"` + `aria-describedby` linking explicit error message |
| **Research Map node types** | `--cluster-k` fill | Distinct geometric shape (`chat` rounded square + glyph, `topic` circle, `question` circle + inner dot / dashed if failed, `article` square + `"W"`, `claim` diamond) + size + text labels |
| **Research Map clusters** | 8 categorical OKLCH hues (`>= 4.6:1` CR) | Named cluster headings in Legend and List view + click-to-filter isolation |

### Additional contrast verification (completing `tokens.md` 3.3)
Computed with the WCAG 2.2 relative-luminance formula against the finalized tokens in `tokens.md` and `components.md` 3.15:

| Pair | Light CR | Dark CR | Requirement | Result |
|---|---|---|---|---|
| `text-secondary` on `sunken` | `6.25:1` | `8.86:1` | `4.5:1` | Pass |
| `text-secondary` on `accent-subtle` | `6.26:1` | `7.05:1` | `4.5:1` | Pass |
| `text-tertiary` on `sunken` | `4.54:1` | `6.35:1` | `4.5:1` | Pass |
| Research map `--cluster-1`..`--cluster-8` on `bg` | `4.74–6.04:1` | `6.90–8.99:1` | `3.0:1` (4.5 text) | Pass |
| Research map `--cluster-other` on `bg` | `4.62:1` | `5.64:1` | `3.0:1` (4.5 text) | Pass |

*(Note: `text-tertiary` on `sunken` in light mode is `4.54:1` — close to the 4.5 floor. Use `text-secondary` inside `sunken` passage quotes and citation chips; reserve `text-tertiary` on `sunken` only for large/decorative metadata or darken slightly if audited below 4.5 on rendered pixels.)*

## 5. Hover/focus popovers and target sizing (SC 1.4.13, SC 2.5.8)

### 5.1 Citation popover & tooltips (SC 1.4.13 Content on Hover or Focus)
Every hover/focus-triggered overlay (`CitationPopover`, mode toggle tooltips) satisfies all three WCAG 1.4.13 prongs:
1. **Dismissible:** Pressing `Escape` dismisses immediately without moving pointer or focus.
2. **Hoverable:** A transparent pointer-events safe corridor (`Floating UI safePolygon` or `8 px` bridge) connects trigger to popover so the user can move the mouse into the popover to scroll the passage quote or click **"Open on Wikipedia"** without it vanishing.
3. **Persistent:** Remains visible until hover/focus leaves both trigger and popover, or the user dismisses it. Clicking/pressing `Enter` pins the citation popover so screen-magnifier users can pan freely.

### 5.2 Minimum target size (SC 2.5.8)
- Standard buttons, inputs, sidebar rows, menu items: `>= 32 px` height (`36 px` in composer, `44 px` touch height on `<640 px` mobile drawers/sheets).
- **Inline citation chips (`[1]`):** Visual box is `18 × 18 px` to preserve clean `16/26 px` prose rhythm, with a non-overlapping transparent `::before` pseudo-element extending the clickable/touchable hit area to `24 × 24 px` (SC 2.5.8 pass). Adjacent chips (`[1][2]`) have `4 px` horizontal gap so hit areas remain distinct.

## 6. Reduced motion and animation safety (`motion.md` 6, WCAG 2.3.3)

- Root `<MotionConfig reducedMotion="user">` disables all transform translations, springs, and staggers when the OS reports `prefers-reduced-motion: reduce`.
- Static CSS `@media (prefers-reduced-motion: reduce)` suppresses pulsing dots, skeleton breathing, View Transitions, and smooth-scroll animations, leaving only brief (`<= 120 ms`) opacity fades for clarity.
- Research Map runs ForceAtlas2 silently in the web worker, displays settled positions with a `120 ms` fade, jumps camera focus instantly, and disables Timeline **Play** while keeping the date slider fully operable (`visualization.md` 7).
- Zero flashing content (>3 flashes/sec never exists anywhere, SC 2.3.1).

## 7. Research map accessibility (FR-16, `visualization.md` 7)

Because WebGL canvases cannot expose hundreds of interactive nodes to assistive tech cleanly:
- **First-class List view:** Every filter, scope, search query, cluster grouping, and flat sortable table is mirrored in semantic HTML List view (`Graph | List` toggle remembered per user; defaults to **List** `<768 px`).
- **Canvas wrapper:** `<canvas>` sits inside a container with `role="img"` and a dynamic summary `aria-label` (e.g., *"Research map showing 3 clusters, 18 topics, 12 questions, and 24 Wikipedia articles. Use View as list for keyboard and screen-reader access."*), immediately preceded in tab order by a visible **"View as list"** button.
- **Bi-directional state sync:** Selecting an item in List view or via Search opens the same labelled right-hand **Node details** `<aside>` and moves focus into its heading; switching to Graph centres the camera on that node.
- **Insights Summary:** Rendered entirely as semantic headings (`<h2>`, `<h3>`), lists, and buttons (never inside the canvas).

## 8. Theme, Forced Colors (`forced-colors`), and Zoom/Reflow (`tokens.md` 10)

### 8.1 Zero-JS system theme + `<meta name="color-scheme">` override (D-58)
- `index.html` ships `<meta name="color-scheme" content="light dark">` so `light-dark()` tokens match OS preference even if JavaScript fails or before hydration.
- Explicit Light/Dark choice updates `<meta name="color-scheme" content="light|dark">` via `public/theme-init.js` (external script, CSP `script-src 'self'` compliant, `03-frontend/stack.md` 2.2) and saves to `localStorage` + user settings.

### 8.2 Windows High Contrast / `forced-colors: active`
When `forced-colors: active` is detected, browsers replace background fills with system `Canvas`. Components must not lose borders, active states, or the evidence trace:
```css
@media (forced-colors: active) {
  .citation-chip, .source-card, .clarification-card, .gaps-block, .composer {
    border: 1px solid CanvasText;
  }
  .claim-highlighted {
    background-color: Mark;
    color: MarkText;
    text-decoration: underline 2px solid MarkText;
  }
  .budget-pip[data-filled="true"] {
    background-color: Highlight;
    forced-color-adjust: none;
  }
  :focus-visible {
    outline: 2px solid Highlight;
    outline-offset: 2px;
  }
}
```

### 8.3 Text resize (200%) and Reflow (400% at `320 CSS px`, SC 1.4.4, 1.4.10, 1.4.12)
- All font sizes use `rem`; root `16 px` is never locked with `px` on `html`.
- At `320 CSS px` viewport width (equivalent to 400% zoom on a 1280 px monitor):
  - Sidebar and Sources rail collapse out of the flow; thread runs single-column with zero horizontal page scroll.
  - Long Wikipedia URLs and `Geist Mono` API token prefixes use `overflow-wrap: anywhere`.
  - Budget meter wraps cleanly onto two compact rows (`flex-wrap: wrap`).
  - Settings token table switches to stacked key-value rows below `640 px`.
- Tested with WCAG SC 1.4.12 text-spacing bookmarklet (`line-height: 1.5`, `letter-spacing: 0.12em`, `word-spacing: 0.16em`, paragraph spacing `2em`) with zero clipped text or overlapping controls.

## 9. Verification and testing checklist (aligned with `03-frontend/testing.md`)

1. **Static linting (PR gate):** `eslint-plugin-jsx-a11y` strict ruleset on all `.tsx` files.
2. **Automated E2E audit (PR gate):** `@axe-core/playwright` (`wcag2a`, `wcag2aa`, `wcag21aa`, `wcag22aa` tags) executed in **both Light and Dark themes** across `/login`, `/` (empty), `/chats/:id` (streaming, clarification, answered with pinned popover, gaps, error), `/settings`, and `/map` (List + Graph). Zero serious/critical violations allowed.
3. **Manual pre-release walkthrough (required before v1 launch):**
   - Full keyboard-only run: sign in -> ask ambiguous question -> answer clarification -> inspect citation popover -> open Wikipedia link -> open Research Map List view -> generate summary -> create & revoke API token.
   - Screen reader smoke check: NVDA + Firefox/Chrome on Windows and VoiceOver + Safari on macOS verifying zero live-region spam during a full 30-second Detailed run.
   - `forced-colors: active` (Windows High Contrast) check on Answer + Evidence Trace + Budget Meter.
   - `200%` text zoom and `320 px` reflow check with zero horizontal scroll.

## Open questions

1. Should we expose a keyboard shortcuts cheat-sheet modal (`?` outside inputs) in v1, or document shortcuts inside the Command Palette hints only?
2. Should screen readers announce `budget.updated` only when a limit is **reached** (e.g., *"Search budget reached, 3 of 3"*), or keep budget strictly out of the live region and rely on the final `completed_with_gaps` summary? (Keeping it silent until terminal avoids clutter.)

## Decisions needed

1. **Non-colour cue for the evidence-trace claim highlight (`direction.md` 4, SC 1.4.1).**
   - (a) Pair the marker-yellow `cite-highlight` background with a subtle `1 px` underline (`2 px` when pinned) in both normal and `forced-colors` modes.
   - (b) Marker-yellow background only in normal themes; add underline only under `@media (forced-colors: active)`.
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Works immediately for users with low vision or achromatopsia without requiring Windows High Contrast; makes pinned vs hovered state doubly clear | Adds a faint underline beneath highlighted claims while hovering/pinning |
   | (b) | Cleanest visual look during hover on standard displays | Relies on yellow hue/luminance shift alone for users not in `forced-colors` mode |
   - **Recommendation: (a)** — the underline only appears while a citation is actively hovered, focused, or pinned, so resting prose remains completely clean while interactive verification strictly passes SC 1.4.1.

2. **Live-region throttling window for streaming stage headlines.**
   - (a) `2,000 ms` debounce/coalesce (announces the latest stage headline if stages flip faster than every 2 s; urgent events bypass immediately).
   - (b) Announce every `visibility = 'headline'` event without throttling.
   - **Recommendation: (a)** — Fast mode runs can step through `analyzing -> searching -> reading -> retrieving -> writing` in under 3 seconds; unthrottled announcements queue up behind the finished answer and read stale stages after the user already has the result.
