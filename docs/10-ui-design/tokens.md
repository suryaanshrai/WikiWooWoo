# Design tokens

Status: draft v0.1 (2026-12-21). Requirements: FR-4, FR-19, D-58 (light + dark, system default, toggle). Read `direction.md` first.

Tokens are named by role, not by value. Components use semantic tokens only; primitives exist so themes can be regenerated.

## 1. Font choices and licences

| Role | Family | Licence | Source | Notes |
|---|---|---|---|---|
| UI and answer text | **Geist Sans** (variable, weights 100 to 900) | SIL Open Font License 1.1 | [vercel.com/font](https://vercel.com/font), [github.com/vercel/geist-font](https://github.com/vercel/geist-font) (licence and weight range: re-check at implementation) | Self-host the variable WOFF2 (npm `geist` package or the repo release). Load weights 400, 500, 600 only (subset the variable axis if the tooling allows). |
| Ids, timestamps in details, keyboard hints, request ids | **Geist Mono** | SIL OFL 1.1 | same | Never for labels, headlines, counters or body. Counters use Geist Sans with `font-variant-numeric: tabular-nums`. |
| Fallback stack | `ui-sans-serif, system-ui, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif` | system | | Use `size-adjust` / `ascent-override` on a fallback `@font-face` to limit reflow (metric overrides; values measured at implementation). |

Loading: `font-display: swap`, preload the one variable Sans file, load Mono lazily (only detail views and settings use it).

Why not Inter: it is the default reach for this category and Linear already owns it; Geist matches the Vercel reference and has a matching mono. Why not a serif for the answer: see Decisions needed 1.

## 2. Type scale

Fixed rem scale (impeccable Operate guidance: no fluid type in product UI). Root 16 px. Ratio about 1.14 to 1.2 between steps.

| Token | Size / line height | Weight | Tracking | Used for |
|---|---|---|---|---|
| `text-2xs` | 11 / 14 px | 500 | +0.01em | Citation chip numerals only |
| `text-xs` | 12 / 16 px | 400, 500 | +0.005em | Metadata, timestamps, keyboard hints, tooltip text, badge text |
| `text-sm` | 13 / 20 px | 400, 500 | 0 | Default UI: sidebar items, buttons, menu items, timeline detail rows, form help |
| `text-base` | 14 / 22 px | 400, 500 | 0 | Stage headlines, form inputs, source card titles, toast body, settings body |
| `text-prose` | 16 / 26 px | 400 (600 for inline strong) | 0 | Answer prose, gaps list, clarification question, question text in thread |
| `text-lg` | 18 / 26 px | 600 | -0.01em | Question heading in the thread (the user's question), dialog titles |
| `text-xl` | 20 / 28 px | 600 | -0.012em | Page titles (Settings, Research map, Chat title) |
| `text-2xl` | 24 / 32 px | 600 | -0.015em | Auth headings, empty chat state heading |
| `text-3xl` | 30 / 36 px | 600 | -0.02em | Empty state of a brand-new account only |

Rules:

- Prose measure 60 to 72ch (`max-width: 68ch` on the answer). Line height 1.625 for prose on light; on dark add +0.02 line height and keep weight 400 (Geist renders slightly heavier on dark; re-check visually).
- `text-wrap: balance` on headings and headlines; `text-wrap: pretty` on prose.
- Numerals: `tabular-nums` on budget counts, queue position, elapsed time, countdowns, token counts.
- Weights in use: 400, 500, 600. No 700+ in UI.
- Minimum interactive label size 13 px. Minimum any text 11 px (citation numerals only, inside a 3:1+ chip with a full accessible name).

## 3. Colour system

### 3.1 Approach

- Authored in **OKLCH**, generated from three inputs per theme like Linear's base/accent/contrast model (re-check at implementation): neutral hue 260 to 265 with chroma 0.002 to 0.014, accent hue 262, and a contrast target.
- Accent hue sits close to Wikipedia's link blue (Wikimedia Codex "progressive" colour, `#36c` in light; [Codex design tokens](https://doc.wikimedia.org/codex/latest/design-tokens/), re-check at implementation). Blue on this product literally means "a link to Wikipedia". This is a subject-rooted choice, not a category habit.
- Evidence highlight is a low-chroma marker yellow (hue 92 to 95), used only behind text.
- Light and dark are each composed, not inverted: dark surfaces get lighter as they rise; light surfaces use white for the most raised layer.

### 3.2 Semantic tokens

All hex values are the sRGB conversion of the OKLCH value (computed, rounded).

| Token | Light OKLCH | Light hex | Dark OKLCH | Dark hex | Use |
|---|---|---|---|---|---|
| `bg` | 0.985 0.002 260 | `#f9fafb` | 0.195 0.006 265 | `#141518` | App canvas, thread background |
| `surface-1` | 0.97 0.003 260 | `#f4f5f7` | 0.215 0.007 265 | `#18191d` | Sidebar, sources rail, secondary panels |
| `surface-2` | 1 0 0 | `#ffffff` | 0.25 0.008 265 | `#202226` | Raised: composer, popovers, menus, dialogs, toasts, clarification card |
| `sunken` | 0.955 0.004 260 | `#eef0f3` | 0.175 0.005 265 | `#0f1013` | Inset: citation chip fill, code, passage quote, skeleton base |
| `border-subtle` | 0.915 0.005 260 | `#e1e3e6` | 0.305 0.009 265 | `#2d2f34` | Dividers, card and panel edges (decorative, no contrast requirement) |
| `border-control` | 0.64 0.012 262 | `#888c94` | 0.55 0.012 265 | `#6e7279` | Boundaries that identify a control (inputs, checkbox, segmented control track) |
| `text-primary` | 0.22 0.012 265 | `#181b20` | 0.955 0.004 265 | `#eff0f3` | Body, headlines, answer |
| `text-secondary` | 0.46 0.014 265 | `#545860` | 0.76 0.011 265 | `#aeb1b8` | Detail rows, metadata, help text |
| `text-tertiary` | 0.535 0.014 265 | `#696d76` | 0.67 0.012 265 | `#92959d` | Placeholders, timestamps, disabled-looking but still readable text |
| `accent` | 0.52 0.17 262 | `#2e62c9` | 0.74 0.12 262 | `#81aaf7` | Links, citation chip number on hover, primary button fill, selection |
| `accent-hover` | 0.47 0.17 262 | `#1f53b8` | 0.79 0.10 262 | `#97bbfb` | Hover / pressed of the above |
| `accent-fg` | 1 0 0 | `#ffffff` | 0.18 0.03 262 | `#0a111f` | Text and icons on `accent` fill |
| `accent-subtle` | 0.955 0.025 262 | `#e7f1ff` | 0.27 0.04 262 | `#1c263a` | Selected sidebar item, selected mode segment, active source card |
| `success` | 0.50 0.12 152 | `#1a763f` | 0.76 0.13 152 | `#6bc987` | Done, delivered |
| `success-subtle` | 0.96 0.03 152 | `#e4f8e8` | 0.25 0.04 152 | `#122718` | Success badge ground |
| `warning` | 0.53 0.12 62 | `#9c5906` | 0.81 0.12 75 | `#eeb563` | Gaps, waiting for Wikipedia, quota near limit, expiry soon |
| `warning-subtle` | 0.965 0.035 75 | `#fff1da` | 0.26 0.04 75 | `#2f210c` | Warning badge / notice ground |
| `error` | 0.53 0.19 27 | `#c22826` | 0.72 0.15 25 | `#f47b74` | Failed run, failed read, form errors |
| `error-subtle` | 0.96 0.025 27 | `#ffece9` | 0.26 0.045 25 | `#371b19` | Error notice ground |
| `info` | = `accent` | | = `accent` | | Neutral informative badges (queued, resuming) |
| `cite-highlight` | 0.945 0.065 95 | `#faedbc` | 0.31 0.055 92 | `#3a2f0a` | Evidence trace: claim tint on hover/focus, passage sentence in popover |
| `cite-highlight-strong` | 0.90 0.10 92 | `#f6dd90` | 0.37 0.075 92 | `#4e3e01` | Pinned citation (popover open by click), map claim node |
| `focus` | 0.55 0.18 262 | `#326ad9` | 0.76 0.13 262 | `#83b0ff` | Focus ring |
| `selection` | `accent` at 22% over bg | | `accent` at 35% over bg | | `::selection` background; text stays `text-primary` |
| `overlay` | `#181b20` at 32% | | `#000000` at 55% | | Dialog / sheet backdrop |

Graph colours for the research map live in `components.md` 3.15 and reuse these tokens plus shape coding.

### 3.3 Contrast checks (WCAG 2.2 AA)

Computed with the WCAG relative-luminance formula from the hex values above (script kept in the UI agent's scratchpad; re-run at implementation against the final CSS). Required: 4.5:1 for text, 3:1 for large text, UI component boundaries and focus indicators (SC 1.4.3, 1.4.11).

| Pair | Light | Dark | Need | Result |
|---|---|---|---|---|
| `text-primary` on `bg` / `surface-1` / `surface-2` | 16.52 / 15.83 / 17.26 | 16.02 / 15.41 / 13.98 | 4.5 | Pass |
| `text-secondary` on `bg` / `surface-1` / `surface-2` | 6.83 / 6.54 / 7.14 | 8.50 / 8.18 / 7.42 | 4.5 | Pass |
| `text-tertiary` on `bg` / `surface-1` / `surface-2` | 4.96 / 4.75 / 5.19 | 6.09 / 5.86 / 5.32 | 4.5 | Pass |
| `accent` (link text) on `bg` / `surface-2` | 5.42 / 5.67 | 7.85 / 6.85 | 4.5 | Pass |
| `accent-fg` on `accent` / `accent-hover` | 5.67 / 7.03 | 8.11 / 9.72 | 4.5 | Pass |
| `accent` on `accent-subtle` | 4.97 | 6.50 | 4.5 | Pass |
| `success` / `warning` / `error` text on `bg` | 5.42 / 5.23 / 5.54 | 8.98 / 9.93 / 6.90 | 4.5 | Pass |
| status text on its `-subtle` ground | 5.10 / 4.90 / 5.08 | 7.77 / 8.50 / 5.95 | 4.5 | Pass |
| `text-primary` on `cite-highlight` / `-strong` | 14.72 / 12.88 | 11.58 / 9.15 | 4.5 | Pass |
| `focus` on `bg` / `surface-2` | 4.79 / 5.00 | 8.36 / 7.30 | 3.0 | Pass |
| `border-control` on `bg` / `surface-2` | 3.23 / 3.37 | 3.78 / 3.30 | 3.0 | Pass |

Not checked yet (do at implementation): `text-secondary` on `sunken` and on `accent-subtle`; disabled states (WCAG exempts inactive components, but keep them at least 3:1 for legibility); every pair in forced-colors mode (system colours apply).

Warning text in light (`#9c5906`) is close to the floor on `warning-subtle` (4.90:1). Do not lighten it.

## 4. Spacing

4 px base, Tailwind's default spacing scale. Named rhythm tokens on top:

| Token | Value | Use |
|---|---|---|
| `space-inline-xs` | 4 px | Icon to label inside a chip |
| `space-inline-sm` | 8 px | Icon to label in buttons and rows |
| `space-stack-xs` | 4 px | Between detail rows in an expanded step |
| `space-stack-sm` | 8 px | Between timeline headlines |
| `space-stack-md` | 16 px | Between blocks inside a question block (timeline, answer, gaps, sources) |
| `space-stack-lg` | 32 px | Between question blocks in a chat |
| `space-stack-xl` | 48 px | Above a page title; empty state padding |
| `pad-control` | 8 px 12 px | Buttons and inputs (height 32 px default, 36 px for composer actions) |
| `pad-panel` | 16 px | Popovers, cards, sidebar sections |
| `pad-page` | 24 px (≥768 px), 16 px (<768 px) | Main region gutters |
| `thread-max` | 720 px | Centre column max width |
| `sidebar-w` | 248 px (collapsible to 0; rail of 52 px optional) | Chat list |
| `rail-w` | 320 px | Sources rail at ≥1280 px |

## 5. Radii

Hierarchy, not one radius on everything.

| Token | Value | Use |
|---|---|---|
| `radius-xs` | 4 px | Citation chips, badges, kbd, skeleton bars |
| `radius-sm` | 6 px | Buttons, inputs, menu items, segmented control segments, sidebar items |
| `radius-md` | 8 px | Popovers, menus, toasts, source cards, clarification card |
| `radius-lg` | 12 px | Composer, dialogs, sheets (top corners on mobile) |
| `radius-full` | 9999 px | Avatars, status dots, the "Jump to latest" pill |

## 6. Elevation and shadows

Borders do the separating; shadows only mark floating layers. Dark theme relies on surface lightness plus a 1 px top inner highlight because shadows read poorly on dark.

| Token | Light | Dark | Use |
|---|---|---|---|
| `elev-0` | none, 1 px `border-subtle` | none, 1 px `border-subtle` | Panels, cards, timeline block |
| `elev-1` | `0 1px 2px rgb(24 27 32 / 0.06), 0 2px 6px rgb(24 27 32 / 0.05)` | `inset 0 1px 0 rgb(255 255 255 / 0.04), 0 1px 2px rgb(0 0 0 / 0.4)` | Composer, sticky header when scrolled |
| `elev-2` | `0 2px 4px rgb(24 27 32 / 0.06), 0 8px 24px rgb(24 27 32 / 0.10)` | `inset 0 1px 0 rgb(255 255 255 / 0.05), 0 8px 24px rgb(0 0 0 / 0.5)` | Popovers, menus, hover cards, toasts |
| `elev-3` | `0 4px 8px rgb(24 27 32 / 0.08), 0 20px 48px rgb(24 27 32 / 0.16)` | `inset 0 1px 0 rgb(255 255 255 / 0.06), 0 20px 48px rgb(0 0 0 / 0.6)` | Dialogs, command palette, mobile sheets |

Every shadow has an offset and a soft blur (craft floor: no zero-offset halos, no hard offset block shadows).

## 7. Z-index

Native `<dialog>` and `[popover]` render in the top layer and ignore z-index; these values apply to non-top-layer layers and to library portals that do not use the top layer.

| Token | Value | Layer |
|---|---|---|
| `z-base` | 0 | Content |
| `z-raised` | 10 | Sticky question header, composer, "Jump to latest" pill |
| `z-sidebar` | 20 | Sidebar overlay on tablet |
| `z-dropdown` | 30 | Menus, selects |
| `z-popover` | 40 | Citation popover, hover cards |
| `z-sheet` | 50 | Sheets, dialogs, command palette |
| `z-toast` | 60 | Toast region |
| `z-tooltip` | 70 | Tooltips |
| `z-skip` | 80 | Skip link when focused |

## 8. Breakpoints

Tailwind defaults (min-width). Behaviour per breakpoint is in `screens.md` section 9.

| Token | Min width | Layout |
|---|---|---|
| (base) | 0 | One column; sidebar as sheet; sources inline under answer; composer full width |
| `sm` | 640 px | Same as base with wider gutters |
| `md` | 768 px | Sidebar collapsible overlay; centre column 720 px max |
| `lg` | 1024 px | Sidebar docked by default |
| `xl` | 1280 px | Sources rail docked on the right |
| `2xl` | 1536 px | Thread stays at 720 px; extra space goes to margins, never to line length |

Container queries for components that live in both the rail and the thread (source card, citation popover content).

## 9. Icons

lucide (shadcn default), 16 px in UI rows, 20 px in composer and empty states. Stroke 1.5 px at 16 and 1.75 px at 20. Icons inherit `currentColor`. Status icons: `CircleCheck` (done), `TriangleAlert` (gaps / warning), `CircleX` (failed), `Clock` (queued / waiting), `CircleHelp` (needs your input), `Ban` (cancelled), `RotateCw` (resuming), `BookOpen` (article), `Search` (search), `Recycle` is avoided for "reused" (reads as environmental); use `Archive` ... no: use `Bookmark` for "saved / reused" (re-check icon names against the lucide version installed).

## 10. CSS variables and Tailwind sketch

A sketch, not final code. Assumes Tailwind v4 CSS-first config with `@theme` and shadcn's variable naming where it overlaps (shadcn's `--background`, `--foreground`, `--primary`, `--ring` map to ours). Re-check Tailwind v4 and shadcn conventions at implementation.

```css
/* tokens.css */
:root {
  color-scheme: light dark; /* follows system; override via <meta name="color-scheme"> (see accessibility.md 8) */

  --bg:               light-dark(oklch(0.985 0.002 260), oklch(0.195 0.006 265));
  --surface-1:        light-dark(oklch(0.97 0.003 260),  oklch(0.215 0.007 265));
  --surface-2:        light-dark(oklch(1 0 0),           oklch(0.25 0.008 265));
  --sunken:           light-dark(oklch(0.955 0.004 260), oklch(0.175 0.005 265));
  --border-subtle:    light-dark(oklch(0.915 0.005 260), oklch(0.305 0.009 265));
  --border-control:   light-dark(oklch(0.64 0.012 262),  oklch(0.55 0.012 265));
  --text-primary:     light-dark(oklch(0.22 0.012 265),  oklch(0.955 0.004 265));
  --text-secondary:   light-dark(oklch(0.46 0.014 265),  oklch(0.76 0.011 265));
  --text-tertiary:    light-dark(oklch(0.535 0.014 265), oklch(0.67 0.012 265));
  --accent:           light-dark(oklch(0.52 0.17 262),   oklch(0.74 0.12 262));
  --accent-hover:     light-dark(oklch(0.47 0.17 262),   oklch(0.79 0.10 262));
  --accent-fg:        light-dark(oklch(1 0 0),           oklch(0.18 0.03 262));
  --accent-subtle:    light-dark(oklch(0.955 0.025 262), oklch(0.27 0.04 262));
  --success:          light-dark(oklch(0.50 0.12 152),   oklch(0.76 0.13 152));
  --warning:          light-dark(oklch(0.53 0.12 62),    oklch(0.81 0.12 75));
  --error:            light-dark(oklch(0.53 0.19 27),    oklch(0.72 0.15 25));
  --cite-highlight:   light-dark(oklch(0.945 0.065 95),  oklch(0.31 0.055 92));
  --cite-highlight-strong: light-dark(oklch(0.90 0.10 92), oklch(0.37 0.075 92));
  --focus:            light-dark(oklch(0.55 0.18 262),   oklch(0.76 0.13 262));

  &:has(> head > meta[name="color-scheme"][content="dark"])  { color-scheme: dark; }
  &:has(> head > meta[name="color-scheme"][content="light"]) { color-scheme: light; }
}

::selection { background: color-mix(in oklab, var(--accent) 25%, transparent); }
:root { accent-color: var(--accent); caret-color: var(--accent);
        scrollbar-color: var(--border-control) transparent; }
```

```css
/* Tailwind v4 */
@theme inline {
  --color-bg: var(--bg);
  --color-surface-1: var(--surface-1);
  --color-surface-2: var(--surface-2);
  --color-sunken: var(--sunken);
  --color-border-subtle: var(--border-subtle);
  --color-fg: var(--text-primary);
  --color-fg-muted: var(--text-secondary);
  --color-fg-subtle: var(--text-tertiary);
  --color-accent: var(--accent);
  --color-cite: var(--cite-highlight);
  --font-sans: "Geist", ui-sans-serif, system-ui, sans-serif;
  --font-mono: "Geist Mono", ui-monospace, monospace;
  --radius-xs: 4px; --radius-sm: 6px; --radius-md: 8px; --radius-lg: 12px;
  --text-prose: 1rem; --text-prose--line-height: 1.625rem;
  --ease-out: cubic-bezier(0.16, 1, 0.3, 1);
  --ease-in-out: cubic-bezier(0.65, 0, 0.35, 1);
  --ease-in: cubic-bezier(0.7, 0, 0.84, 0);
}
```

`light-dark()` is Baseline (re-check at implementation); if the support policy excludes older Safari, emit two blocks keyed on `color-scheme` instead. shadcn's default `.dark` class strategy must be replaced or mapped to the `<meta>` approach so the theme works without JS (modern-web-guidance `dark-mode-toggle`: "CSS MUST NOT depend on JS").

## Open questions

1. Does the frontend stack use Tailwind v4 (CSS-first `@theme`) or v3 (`tailwind.config`)? The sketch assumes v4.
2. Will Geist's variable font render 13 px UI text crisply on Windows at 100% scaling? Check on a real Windows machine before locking 13 px as default.
3. Is there an existing brand colour on the parent site (the service lives on a subdomain, D-56) that the app should echo?

## Decisions needed

1. **Answer prose typeface.**
   - (a) Geist Sans everywhere, answer at 16/26.
   - (b) A text serif for the answer only (Source Serif 4, SIL OFL 1.1), Geist for UI.
   - (c) Inter for UI and answer.
   | Option | Pro | Con |
   |---|---|---|
   | (a) | One family, fewer bytes, matches Vercel/Linear references, consistent | Answer looks like UI text |
   | (b) | Answer reads like reference text; clear Read vs Operate split | Second family; serif + premium reads close to a known generated-design look; mixing faces inside citations needs care |
   | (c) | Very familiar, great hinting | Category default; no matching mono |
   - **Recommendation: (a).** One well-tuned family carries product UI (impeccable Operate guidance); the larger prose size and 68ch measure already separate the answer.

2. **Accent hue.**
   - (a) Reference blue near Wikipedia's link colour (hue 262).
   - (b) Teal (hue ~190).
   - (c) Neutral-only accent (black / white primary buttons like Vercel), blue only for links.
   - **Recommendation: (a).** Blue means "goes to Wikipedia" in this product; a second hue for buttons would dilute the evidence trace. (c) is a strong runner-up if the team prefers monochrome buttons.

3. **Default UI text size.**
   - (a) 13 px (`text-sm`) for chrome, 14 px for headlines and inputs.
   - (b) 14 px for chrome, 15 px for headlines and inputs.
   - **Recommendation: (a)**, pending the Windows rendering check in Open question 2; fall back to (b) if 13 px looks thin.
