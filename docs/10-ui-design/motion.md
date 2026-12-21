# Motion system

Status: draft v0.1 (2026-12-21). Owner: UI design (`docs/10-ui-design/`).

Requirements: FR-4, FR-5, FR-7, FR-9, FR-16, FR-19, NFR-1, NFR-3. Decisions: D-16 (minimal premium, subtle animation everywhere), D-27, D-39 (stage headlines live, answer revealed only after validation), D-58.

Related docs: `direction.md` (principles, anti-slop), `tokens.md` (easings, z-index, elevation), `components.md`, `accessibility.md` (reduced motion), `../03-frontend/stack.md` (`motion` v12+ with `LazyMotion` + `domAnimation`, strict CSP), `../11-research-map/visualization.md` (section 8 map motion).

## 1. Motion principles

Motion in WikiWooWoo answers one question: **"What just changed?"** It is an Operate tool, not a showcase. Every transition earns its milliseconds or is deleted.

| Principle | Concrete rule |
|---|---|
| **Short and routine** | Everyday UI transitions stay under `240 ms`. Users ask questions in rapid succession; motion must never lag behind typing or clicking. |
| **Explain state, never decorate** | Animate state transitions (stage headline advancing, step collapsing, budget pip filling, popover opening, answer arriving). Never animate page-load choreography, scroll reveals, or idle ambience (`direction.md` anti-slop #11, #14). |
| **Critically damped by default** | Springs settle cleanly with no visible overshoot (`direction.md` anti-slop #12). Exactly one exception carries gentle overshoot: the completion tick micro-animation when a run finishes cleanly. |
| **GPU-composited properties only** | Animate `transform` and `opacity` (plus `clip-path` only where layout is unaffected). Never animate `width`, `height`, `top`, `left`, `margin`, `padding`, or `box-shadow` directly. |
| **Interruptible** | Every enter/exit transition can reverse mid-flight (hovering quickly across citation chips, toggling a step open and closed, cancelling a run). Springs and Web Animations handle mid-flight reversals without jumping. |
| **One authored moment** | Routine steps are quiet so the **answer reveal after validation** (section 4.9) feels distinct, calm, and trustworthy. |
| **CSP-safe** | `motion/react` applies transforms via JS CSSOM (`element.style.transform`), which complies with `style-src 'self'` (`03-frontend/stack.md` 2.1). Never inject runtime `<style>` tags for keyframes; static CSS keyframes live in `globals.css`. |

## 2. Duration, easing, and spring tokens

All duration and easing values are defined once as CSS custom properties in `tokens.css` / `globals.css` and mirrored as typed constants in `src/lib/motion.ts` for `motion/react`.

### 2.1 Duration scale

| Token | Value | Use |
|---|---|---|
| `--dur-instant` | `80 ms` | Button press feedback, chip hover tint, badge colour shifts |
| `--dur-fast` | `120 ms` | Popover/tooltip exit, citation highlight tint, search filter fade, reduced-motion opacity fallback |
| `--dur-base` | `160 ms` | Popover/menu enter, segmented mode indicator, collapsible chevron, toast exit, source card highlight |
| `--dur-moderate` | `220 ms` | Stage headline settle, collapsible detail reveal, clarification card enter, dialog/sheet enter, timeline auto-fold |
| `--dur-reveal` | `280 ms` | Validated answer reveal (section 4.9), Research Map camera focus ease (up to `300 ms`) |
| `--dur-pulse` | `1600 ms` | Active-stage status dot calm opacity pulse (stops when paused, terminal, or reduced-motion) |

### 2.2 Easing curves

Aligned with `tokens.md` section 10:

| Token | Curve | Use |
|---|---|---|
| `--ease-out` | `cubic-bezier(0.16, 1, 0.3, 1)` | Default for entrances, settles, popovers, panels, camera ease (fast start, quiet arrival) |
| `--ease-in` | `cubic-bezier(0.7, 0, 0.84, 0)` | Exits and dismissals (leaves the user's way quickly) |
| `--ease-in-out` | `cubic-bezier(0.65, 0, 0.35, 1)` | In-place state morphs (chevron rotation, segmented control pill slide, View Transition cross-fade) |

### 2.3 Spring tokens (`motion/react`)

Used for layout moves and interactive drags/toggles where velocity continuity matters (Arc/Raycast reference, `direction.md` 5). Damping ratio $\zeta \ge 1$ (critically damped) everywhere except `spring-complete`.

| Token | Parameters (`stiffness` / `damping` / `mass`) | Character | Use |
|---|---|---|---|
| `spring-snappy` | `520 / 46 / 1` ($\zeta \approx 1.01$) | Crisp, zero overshoot | Mode toggle active pill (`layoutId`), tab indicator, checkbox/switch thumb |
| `spring-settle` | `380 / 39 / 1` ($\zeta \approx 1.00$) | Smooth, calm, zero overshoot | Stage headline push-in, timeline auto-fold, clarification card mount, sidebar drawer |
| `spring-float` | `460 / 42 / 1` ($\zeta \approx 0.98$) | Quick, taut | Citation popover open, dropdown menu, toast stack reposition |
| `spring-complete` | `420 / 26 / 1` ($\zeta \approx 0.63$) | Subtle single settle on scale `0.85 -> 1.0` | Completion tick (`CircleCheck`) stroke/scale when a run transitions to `completed` |

## 3. Composited-properties discipline (`transform` and `opacity` only)

Animating layout geometry (`height`, `margin`, `padding`) triggers main-thread layout recalculation on every frame, causes jank during live SSE streaming, and fights scroll anchoring.

| Pattern | Forbidden | Approved implementation |
|---|---|---|
| **Collapsible step drawer** | Animating `height: 0 -> auto` | CSS Grid wrapper (`grid-template-rows: 0fr -> 1fr`) **only** when the drawer is small (<300 px) with `opacity` + `translateY(-4px -> 0)` on the inner container, OR `motion` `AnimatePresence` using `clip-path: inset(0 0 100% 0) -> inset(0 0 0% 0)` + `opacity` for zero-reflow reveal. Prefer the CSS Grid technique for accessible disclosure (`data-state="open"`) and measure frame time on 20-step timelines (`05-performance/`). |
| **Popover / Menu** | Animating `top`/`left` or `width` | Floating UI / Radix computes final coordinates once; animate only `transform: translateY(4px) scale(0.98) -> none` and `opacity: 0 -> 1` from `transform-origin` matching placement. |
| **Segmented mode pill** | Animating `left`/`width` in CSS | `motion` shared `layoutId` pill (FLIP using `transform: translate3d(...) scaleX(...)`). |
| **Sidebar drawer (mobile)** | Animating `left: -248px -> 0` | Fixed container off-canvas with `transform: translateX(-100%) -> translateX(0)` + backdrop `opacity: 0 -> 1`. |
| **Evidence trace highlight** | Animating `border-width` or `padding` | Background `opacity` / `background-color` transition (`--dur-instant`, `--ease-out`) on a pre-reserved `2px` transparent `outline`/`border-radius` box so text never reflows by even 1 px. |
| **Skeleton loading** | Moving gradient shimmer (`background-position`) | Prohibited (`direction.md` anti-slop #14). Static `sunken` bar with optional gentle `opacity: 0.65 <-> 1.0` pulse over `1800 ms` (`prefers-reduced-motion`: static `opacity: 1`). |
| **GPU layer hygiene** | Sprinkling `will-change: transform` globally | Apply `will-change` only during active drag/pan or leave it to `motion`/compositor promotion to avoid GPU memory bloat on long chat threads. |

## 4. Per-interaction motion specifications

Every interactive element in WikiWooWoo maps to one row below.

### 4.1 Composer & mode toggle
- **Mode toggle (`Fast` | `Detailed`):** Active segment pill slides horizontally via `spring-snappy` (`layoutId="composer-mode-pill"`). Tooltip fades in after `200 ms` hover delay (`120 ms` on keyboard focus) with `opacity 0 -> 1` + `translateY(3px -> 0)` (`--dur-fast`, `--ease-out`); dismisses in `80 ms` (`--ease-in`).
- **Ask button press:** `transform: scale(0.98)` on `:active` (`--dur-instant`). Disabled -> enabled transition is `opacity` + `background-color` (`--dur-fast`).
- **Composer auto-grow:** Instantaneous (no CSS height transition) so typing and caret placement never lag.

### 4.2 Stage headline arrival (FR-19, D-39)
- When a new `visibility = 'headline'` event arrives, the new headline row enters with `opacity: 0 -> 1` and `translateY(6px -> 0)` (`--dur-moderate`, `--ease-out`).
- The previous stage's active dot swaps to `CircleCheck` (`success`) via a `140 ms` cross-fade + `scale(0.8 -> 1.0)`.
- **Active indicator:** Quiet `6 px` dot in `accent` pulsing `opacity: 1 -> 0.35 -> 1` over `--dur-pulse` (`1600 ms`, `ease-in-out`). No shimmering text (`direction.md` anti-slop #14).

### 4.3 Collapsible internal step
- Chevron rotates `0deg -> 90deg` (`--dur-base`, `--ease-in-out`).
- Detail list reveals via `opacity: 0 -> 1` and `translateY(-4px -> 0)` (`--dur-moderate`, `--ease-out`); exits in `--dur-fast` (`--ease-in`).
- If an internal detail arrives while a step is already expanded by the user, the new detail row fades in (`opacity: 0 -> 1`, `--dur-fast`) without shifting scroll if the user scrolled up.

### 4.4 Budget meter pips (NFR-3)
- When `searches_used` or `fetches_used` increments (`budget.updated`), the newly filled pip scales subtly `scale(0.82 -> 1.0)` + colour fill (`--dur-base`, `spring-snappy`).
- When a `reused (free)` or `failed (free)` chip first appears, it fades in (`opacity: 0 -> 1`, `translateX(-4px -> 0)`, `--dur-base`).

### 4.5 Queue & Wikipedia wait transitions (NFR-1, D-40)
- Queue position numeral swaps in place (`tabular-nums`, no rolling odometer animation).
- Switching between `queued` -> `running` -> `waiting_wikipedia` updates the headline cleanly via section 4.2; no bouncing clock icons.

### 4.6 Clarification card (FR-7, D-53)
- Enters below the active timeline with `opacity: 0 -> 1` and `translateY(8px -> 0)` (`--dur-moderate`, `spring-settle`).
- Option selection highlights border/fill immediately (`--dur-instant`).
- On submit (**Continue research**), the card folds down (`opacity: 1 -> 0`, `scale(1 -> 0.99)`, `--dur-fast`) and is replaced by a compact settled summary row: *"Clarified: Mercury (planet)"* so the user keeps a record of what they chose.
- On `inactivity_timeout` (D-53), the card cross-fades (`--dur-moderate`) into the muted inactivity callout.

### 4.7 Citation chip, popover & evidence trace (signature move, `direction.md` 4)
- **Hover / Focus on chip `[n]`:**
  - `0 ms`: claim span background shifts to `cite-highlight` (`--dur-instant`, `--ease-out`), matching source card in the right rail shifts to `accent-subtle` + subtle `cite-highlight` left indicator (`1 px` border tint, never a thick bar), and matching expanded timeline step tints `cite-highlight`.
  - `150 ms` hover intent delay (`0 ms` on keyboard focus/click): **Citation Popover** opens with `opacity: 0 -> 1` and `translateY(4px -> 0) scale(0.98 -> 1)` (`--dur-base`, `spring-float`).
  - Moving pointer from chip `[1]` to chip `[2]` within `200 ms` skips the hover delay so scanning citations feels instantaneous.
- **Pin on click / Enter:** Claim highlight deepens from `cite-highlight` to `cite-highlight-strong` (`--dur-instant`).
- **Dismiss (`Escape` / outside click / blur):** Popover exits in `--dur-fast` (`opacity: 1 -> 0`, `translateY(0 -> 2px)`, `--ease-in`).

### 4.8 Timeline auto-fold on completion (D-39)
- When `answer.ready` arrives and the user has **not** manually expanded the timeline during this run:
  1. The live timeline collapses (`--dur-moderate`, `spring-settle`) into the single summary row (*"Researched in 38 s using 2 searches and 3 articles · Show steps"* — rendered as separate labelled elements, no middle-dot string per anti-slop #7).
  2. The summary row's `CircleCheck` plays the single `spring-complete` scale tick (`0.85 -> 1.0`, `220 ms`).
- If the user **did** manually expand a step, the timeline stays open so we never yank text away from a reader; only the completion tick plays.

### 4.9 The answer reveal after validation (the one authored moment, `direction.md` 3 & 5)
Because WikiWooWoo validates every claim and citation before displaying the answer (D-39), the transition from *"Checking every citation"* + skeleton to the finished, verified answer is the emotional peak of a run:

1. **Skeleton out (`0–100 ms`):** The 4-line answer skeleton fades to `opacity: 0` (`--dur-fast`, `--ease-in`).
2. **Answer in (`60–340 ms`):** The validated answer prose container arrives with `opacity: 0 -> 1` and `translateY(6px -> 0)` (`--dur-reveal`, `280 ms`, `--ease-out`). **No word-by-word or character-by-character fake streaming.**
3. **Citation chips settle (`140–320 ms`):** Inline citation chips inside the answer fade slightly behind the prose (`opacity: 0 -> 1`, `scale(0.92 -> 1)`, `160 ms`, `--ease-out`), subtly reinforcing that the prose is anchored to verified sources.
4. **Gaps & sources accompany (`180–360 ms`):** If `completed_with_gaps`, the Gaps block fades in (`--dur-moderate`, `--ease-out`). The Sources rail populates its source cards with a `30 ms` stagger (capped at 4 cards so total stagger never exceeds `120 ms`).

| Window | Element | Motion |
|---|---|---|
| `0–100 ms` | Answer skeleton | `opacity: 1 -> 0` (`--dur-fast`, `--ease-in`) |
| `0–220 ms` | Run timeline (if not manually opened) | Auto-fold into summary row + `CircleCheck` `spring-complete` tick |
| `60–340 ms` | Validated answer prose | `opacity: 0 -> 1`, `translateY(6px -> 0)` (`--dur-reveal`, `--ease-out`) |
| `140–300 ms` | Inline citation chips | `opacity: 0 -> 1`, `scale(0.92 -> 1)` (`--dur-base`, `--ease-out`) |
| `180–360 ms` | Gaps block & Sources rail cards | `opacity: 0 -> 1`, `30 ms` stagger capped at 4 cards (`--dur-moderate`) |

### 4.10 Toasts, dialogs, and mobile drawers
- **Toast (Radix Toast):** Slides in from bottom-right (`translateY(12px -> 0)`, `opacity: 0 -> 1`, `--dur-moderate`, `spring-float`). Exits with `opacity: 1 -> 0` + `translateX(8px)` (`--dur-fast`, `--ease-in`).
- **Dialog / Command palette:** Backdrop `opacity: 0 -> 1` (`--dur-base`); panel `opacity: 0 -> 1`, `scale(0.97 -> 1)` (`--dur-moderate`, `--ease-out`). Native `<dialog>` uses `@starting-style` + `transition-behavior: allow-discrete` where supported, with a clean opacity fallback.
- **Mobile sidebar & bottom sheets:** `translateX(-100% -> 0)` or `translateY(100% -> 0)` (`--dur-moderate`, `spring-settle`).

### 4.11 Research map motion (aligned with `11-research-map/visualization.md` 8)

| Moment | Motion | Token / Timing |
|---|---|---|
| Open map | Canvas fades in (`--dur-moderate`, `200 ms`); ForceAtlas2 settles from cluster seeds in worker | `<= 2.5 s`, then completely still |
| Node hover | Dim unrelated nodes to 15% opacity, brighten neighbours; tooltip after `150 ms` | `--dur-base` (`150–160 ms`, `--ease-out`) |
| Select / focus node | Sigma camera eases to node (`280–300 ms`, `--ease-out`); detail panel enters (`--dur-moderate`) | `--dur-reveal` / `--dur-moderate` |
| Filter toggle | Filtered nodes fade out in place; surviving nodes stay put | `--dur-base` (`150 ms`) |
| Timeline play | Nodes fade + scale (`0.8 -> 1.0`) in `first_seen_at` order | `120 ms` per node, `~6 s` total |
| Insights ready | Summary sections fade up (`60 ms` stagger, max 5 sections); referenced graph nodes pulse once (`600 ms`) | `--dur-moderate` |

## 5. View Transitions API (progressive enhancement)

Use the browser-native Same-Document **View Transitions API** (`document.startViewTransition`) sparingly and strictly as progressive enhancement (feature-detected with `if ('startViewTransition' in document && !prefersReducedMotion)` — re-check Firefox/Safari stability at implementation):

| Navigation | Use View Transition? | Behaviour |
|---|---|---|
| Switching between chats in sidebar | **Yes** | `140 ms` cross-fade on main thread region (`view-transition-name: chat-thread`); sidebar and composer stay pinned (`view-transition-name: none`). |
| Switching Research Map **Graph \| List** | **Yes** | `160 ms` cross-fade between canvas and list container so the layout swap feels deliberate. |
| Entering `/chats/:id/map` from a chat | **Yes** | `180 ms` root cross-fade. |
| Live SSE events inside a run | **No** | Never wrap streaming updates in `startViewTransition`; it snapshots the DOM and blocks pointer/scroll responsiveness. |
| Theme toggle (Light / Dark) | **No** | Instantaneous `<meta name="color-scheme">` switch; no circular clip-path wipe gimmicks. |

## 6. Reduced motion (`prefers-reduced-motion: reduce`)

Non-negotiable across every component (`accessibility.md` 6, WCAG 2.3.3):

1. **Global React config:** Wrap the app root in `<MotionConfig reducedMotion="user">` (`03-frontend/stack.md` 1). Motion automatically disables transform displacements while keeping brief opacity cross-fades where needed.
2. **Global CSS rule:**
   ```css
   @media (prefers-reduced-motion: reduce) {
     *, *::before, *::after {
       animation-duration: 0.01ms !important;
       animation-iteration-count: 1 !important;
       transition-duration: 120ms !important;
       scroll-behavior: auto !important;
     }
   }
   ```
   (Specifically exempting `opacity` transitions up to `120 ms` so popovers and answers appear smoothly rather than blinking harshly; all `transform` slides, scales, pulses, and View Transitions are disabled.)
3. **Specific component overrides:**
   - **Active stage dot:** Static solid `accent` dot + explicit *"Working..."* aria/status text; no pulsing opacity animation.
   - **Answer reveal (4.9):** Single `120 ms` opacity fade; no vertical translate, no stagger.
   - **Completion tick:** Static `CircleCheck`; no overshoot spring.
   - **Research map:** ForceAtlas2 runs hidden in the worker until settled, then canvas appears via `120 ms` opacity fade; camera focus jumps instantaneously; Timeline **Play** button is disabled with tooltip *"Playback paused because Reduce Motion is enabled — drag the slider instead"* (`visualization.md` 7).

## Open questions

1. Should the app include an in-app "Reduce motion" override in Settings in addition to honoring OS `prefers-reduced-motion`, or rely purely on the OS setting for v1?
2. On low-end mobile devices, should `AnimatePresence` layout animations on the timeline auto-fold be simplified to an instant swap if the run has >15 events?

## Decisions needed

1. **Collapsible step expansion technique.**
   - (a) CSS Grid `grid-template-rows: 0fr -> 1fr` + inner `opacity`/`translateY` transition (`220 ms`).
   - (b) Instant disclosure (`<details>` / Radix Collapsible with `opacity`-only fade, no height animation).
   - (c) `motion` `layout` FLIP animation on the RunBlock container.
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Smooth, lightweight, works natively with Radix `data-state="open"`, zero JS measurement | Slightly triggers layout on sibling rows during the 220 ms frame window |
   | (b) | Zero layout cost ever; fastest feel | Abrupt jump on tall detail lists; feels less refined than Linear/Raycast references |
   | (c) | True FLIP transform-only | Can distort child text aspect ratios unless every child opts into `layout`, fragile with streaming rows |
   - **Recommendation: (a)** for routine steps, falling back to instant disclosure under `prefers-reduced-motion`.

2. **View Transitions API in v1.**
   - (a) Progressive enhancement for chat switching and Graph/List toggle only, guarded by feature detection and `prefers-reduced-motion`.
   - (b) Skip View Transitions in v1; use simple `motion` opacity transitions on route outlets.
   - **Recommendation: (a).** It is ~10 lines of code, degrades transparently to instant navigation on unsupported browsers, and avoids mounting duplicate React trees during chat switches.
