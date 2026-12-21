# Component specifications

Status: draft v0.1 (2026-12-21). Owner: UI design (`docs/10-ui-design/`).

Requirements: FR-1, FR-4, FR-5, FR-6, FR-7, FR-8, FR-9, FR-10, FR-12, FR-14, FR-16, FR-17, FR-18, FR-19, FR-20, FR-21, NFR-1, NFR-3, NFR-4, SEC-2, SEC-3. Decisions: D-11, D-12, D-16, D-27, D-34, D-38, D-39, D-40, D-41, D-46, D-52, D-53, D-54, D-57, D-58, D-61, D-63, D-66, D-67, D-68, D-70.

Related docs: `direction.md` (signature move, voice, anti-slop), `tokens.md` (semantic tokens, spacing, radii, shadows, icons), `motion.md` (durations, springs, answer reveal), `screens.md` (wireframes, responsive), `accessibility.md` (ARIA, focus, keyboard), `../03-frontend/screens.md` (functional states), `../11-research-map/visualization.md`.

## 1. Shared component rules

Every component in `src/components/ui/` and `src/features/` obeys these invariants:

1. **Semantic tokens only:** Components reference `--bg`, `--surface-1`, `--surface-2`, `--sunken`, `--border-subtle`, `--border-control`, `--text-primary`, etc. Never raw hex/OKLCH values (`tokens.md`).
2. **Anti-slop enforcement (`direction.md` 7):** No thick coloured `border-left` (>1 px), no ALL-CAPS eyebrow labels, no middle-dot meta strings (`"A · B · C"`), no `→` text arrows, no emoji icons, no shimmering text, no KPI hero tiles.
3. **Icons:** `lucide-react` only (`16 px` / `1.5 px` stroke in UI rows; `20 px` / `1.75 px` stroke in composer and empty states). Every status pairs **icon + text + colour** (`accessibility.md` 4).
4. **Untrusted text safety (SEC-3):** Wikipedia titles, snippets, search queries, and agent reasoning are rendered as plain React text nodes — never `dangerouslySetInnerHTML`, never raw Markdown HTML, never `<img>`. External URLs are built exclusively from server-verified `https://en.wikipedia.org/...` fields (`03-frontend/stack.md` 2.3).
5. **Container queries:** Components rendered in multiple slots (Source Card, Budget Meter) adapt via `@container` rather than viewport breakpoints.
6. **Minimum target size:** All interactive controls meet `>= 24 × 24 px` CSS hit area (`32 px` height default, `36 px` in composer; citation chips pad their hit box invisibly, `accessibility.md` 5).

## 2. Anatomy of a RunBlock

Each question in a chat thread is one self-contained `RunBlock` (`max-w: 720 px`, separated from siblings by `space-stack-lg` = `32 px`, internal blocks separated by `space-stack-md` = `16 px`):

```mermaid
flowchart TD
  RB["RunBlock (one question / run)"]
  QH["Question header (text-lg + mode pill + timestamp + Cancel)"]
  BM["Budget meter (3 search pips + 3 fetch pips + reused/failed chips)"]
  TL["Run timeline (stage headlines + collapsible details OR folded summary)"]
  CL["Clarification card (when awaiting_clarification) OR Inactivity/Error callout"]
  AN["Answer view (skeleton while writing/validating -> validated prose + citation chips)"]
  GP["Gaps block (when completed_with_gaps)"]
  SR["Inline sources strip (<1280 px only; synced with right rail at >=1280 px)"]
  NF["Run footer (notification status pill + Ask again / Try again if terminal error)"]

  RB --> QH --> BM --> TL --> CL --> AN --> GP --> SR --> NF
```

Only blocks relevant to the run's current `status` render. Once terminal and answered, the RunBlock compresses visually so the **answer prose** is the calmest, largest element on screen (`direction.md` 6).

## 3. Component specifications

### 3.1 Composer and mode toggle (FR-1, FR-18, D-27, D-61)

Anchored at the bottom of the centre column (`max-w: 720 px`).

- **Container:** `surface-2`, `1 px solid border-subtle` (focus-within transitions border to `border-control` + `focus` ring on the active control), `radius-lg` (`12 px`), `elev-1`, `pad-panel` (`12 px 14 px`).
- **Textarea:** `text-base` (`14/22 px`) on light/dark, placeholder `"Ask a research question..."` (`text-tertiary`), auto-grows from 2 lines (`44 px`) to 6 lines (`132 px`) then scrolls. Validates `3–2,000` chars (SEC-2); character counter (`1,642 / 2,000`, `text-xs`, `tabular-nums`, `text-secondary` -> `error` at >2,000) appears only once `>= 1,600` chars.
- **Footer row (inside composer):**
  - **Left — Mode toggle (`Fast` | `Detailed`):** Two-segment `radiogroup` (`sunken` track, `1 px solid border-control`, `radius-sm`, `2 px` padding). Active segment uses `surface-2` (`elev-1` on light, `accent-subtle` border on dark) sliding via `spring-snappy` (`motion.md` 4.1).
    - Hovering or focusing either segment shows an accessible tooltip (`surface-2`, `elev-2`, `text-xs`, max-width `240 px`):
      - **Fast:** *"Quicker answer with a single search pass. Faster, less exhaustive verification."*
      - **Detailed:** *"Multi-step research loop with decomposition, claim-by-claim citation checks, and review. Slower, highest grounding."*
    - **No provider or model picker (D-61).**
  - **Middle-left (conditional) — Clarification indicator:** Hidden when interactive clarification is On (default). When the user has turned interactive clarification Off in Settings, displays a subtle `text-xs` pill (`sunken`, `text-secondary`): *"Clarification off"* with tooltip *"Ambiguous questions will briefly answer the top 2 meanings."* (FR-8, D-46).
  - **Right — Keyboard hint + primary button:** Subtle `Enter to ask` hint (`text-xs`, `text-tertiary`, hidden `<640 px`) + primary button **Ask** (`accent` fill, `accent-fg` text, `radius-sm`, height `32 px`, `pad-control`).
- **States:**
  - *Default / Ready:* **Ask** enabled once trimmed length is `3–2,000`.
  - *Submitting:* Textarea read-only, button shows `"Asking..."` (prevents double-submit; same `request_id` retained on network retry, FR-1).
  - *Blocked (unverified email / archived chat / 503 global cap):* Textarea disabled (`sunken` fill, `text-tertiary`), inline helper message directly above the composer pointing to the relevant action (**Resend link**, **Unarchive chat**, or *"Paused until 00:00 UTC"*).
  - *Rate limited (`429`):* Inline error line below composer with `tabular-nums` countdown from `Retry-After`.

### 3.2 Run timeline item (FR-5, FR-19, D-39)

Displays the vertical sequence of pipeline stages inside a `RunBlock`.

- **Active layout:** Vertical stack (`space-stack-sm` = `8 px`) with a continuous `1 px solid border-subtle` vertical guide line aligned beneath the `16 px` status icon column (`left: 7.5 px`). No large numbered markers (`direction.md` anti-slop #10).
- **Stage grouping:** Consecutive `visibility = 'detail'` events nest under the most recent `visibility = 'headline'` event.
- **Completed folded state:** When the run reaches `completed` or `completed_with_gaps` (and the user has not manually expanded a step), the timeline collapses into one interactive disclosure row (`surface-1`, `1 px solid border-subtle`, `radius-sm`, `pad-control`):
  - Left: `CircleCheck` (`success`) or `TriangleAlert` (`warning`) + summary sentence: *"Researched in 38 s using 2 searches and 3 articles"* (`text-sm`, `text-secondary`, `tabular-nums`).
  - Right: **Show steps** (`ChevronRight`) / **Hide steps** (`ChevronDown`) ghost button (`text-sm`, `text-primary`).
- **State persistence:** Manual expand/collapse choice is remembered per chat in Zustand (`direction.md` 6).

### 3.3 Stage headline (FR-19, D-39)

One row per pipeline phase change, rendered verbatim from server templates (`state-machine.md` section 3).

- **Typography:** `text-base` (`14/22 px`, weight `500` when active, `400` when completed), `text-primary` when active, `text-secondary` when completed, `text-wrap: balance`.
- **Leading status marker (`16 × 16 px` slot):**

| Stage state | Visual marker | Colour token | Accessible text |
|---|---|---|---|
| Active (`running` phase) | `6 px` circular dot centered in `16 px` box (calm opacity pulse, `motion.md` 4.2) | `accent` | `"In progress"` |
| Waiting (`queued` / `waiting_wikipedia`) | `Clock` (`16 px`) | `warning` (Wikipedia/paused) or `info` (queued) | `"Waiting"` |
| Needs input (`awaiting_clarification`) | `CircleHelp` (`16 px`) | `warning` | `"Needs your input"` |
| Completed stage | `CircleCheck` (`16 px`) | `success` | `"Completed"` |
| Failed stage / article | `CircleX` (`16 px`) | `error` | `"Failed"` |
| Cancelled | `Ban` (`16 px`) | `text-tertiary` | `"Cancelled"` |

- **Trailing affordance:** When detail events exist under this headline, shows a subtle count chip (`text-xs`, `text-tertiary`, e.g., `"4 details"`) and a `ChevronRight` (`14 px`) that rotates `90deg` when expanded. Whole headline row is a `<button aria-expanded="...">`.
- **Elapsed time:** For `waiting_wikipedia` and active stages lasting `>5 s`, a `tabular-nums` timer (`0:12`, `text-xs`, `text-tertiary`) sits to the left of the chevron.

### 3.4 Collapsible step (internal details, D-39, NFR-4, SEC-3)

Collapsed by default beneath its parent `Stage headline`. Indented `24 px` to align with headline text, bordered on the left only by the timeline's `1 px border-subtle` guide line.

Renders typed detail rows (`text-sm`, `13/20 px`, `space-stack-xs` = `4 px`):

| Detail event | Layout & content |
|---|---|
| **Search results (`searching`)** | Query text + compact list of returned Wikipedia candidates: title, 1-line truncated intro (`text-secondary`), plus badges: `Already saved` (`Bookmark`, `success-subtle`) or `Disambiguation` (`TriangleAlert`, `warning-subtle`). Fallback note if Tavily was used: *"Wikipedia was busy; found candidates via fallback search"* (D-63). |
| **Article read (`article.added`)** | `BookOpen` (`accent`) + title + *"Added to collection (12 sections)"* (`text-secondary`). When evidence-trace hover targets this article, row tints `cite-highlight`. |
| **Article reused (`article.reused`)** | `Bookmark` (`success`) + title + *"Reused saved article (0 fetch budget)"* (FR-12). |
| **Article failed (`article.failed`)** | `CircleX` (`error`) + title + explicit reason (*"Page not found (404)"*, *"Disambiguation page"*, *"Article exceeds size limit"*) + *"0 fetch budget used"* (NFR-4, D-34). |
| **Article truncated (`article.truncated`)** | `TriangleAlert` (`warning`) + title + *"Read first 200,000 characters"* (D-50). |
| **Retrieved passages (`retrieving`)** | List of passage rows: article title, section name (`text-xs`, `text-secondary`), 2-line plain-text snippet (`sunken` inset, `radius-xs`), optional rank score in `Geist Mono`. |
| **Agent decision / judge note** | Plain text block (`text-secondary`), never HTML (SEC-3). |
| **Model fallback (`D-68`)** | Subtle `text-xs` notice: *"Primary model timed out; continued with backup model."* (No raw provider stack traces.) |

### 3.5 Citation chip and popover (FR-4, D-52, signature move)

Implements the **evidence trace** (`direction.md` 4).

#### Inline citation chip
- **Visual:** Inline button immediately after the claim clause: `sunken` fill, `1 px solid border-subtle`, `radius-xs` (`4 px`), `text-2xs` (`11/14 px`, weight `500`, `tabular-nums`), `text-secondary`, min visual width `18 px`, height `18 px`, `padding: 0 5px`, vertical-align `1 px` above baseline.
- **Accessible hit target:** Invisible `::before` pseudo-element expands pointer/touch hit area to `24 × 24 px` without widening inline text spacing (`accessibility.md` 5, SC 2.5.8).
- **Accessible name:** `aria-label="Citation 1: Treaty of Versailles, section Territorial changes"` (never just `"1"`).
- **States:**
  - *Default:* `sunken` fill, `text-secondary`.
  - *Hover / Focus:* `accent-subtle` fill, `accent` text, `1 px solid accent`. Parent claim span tints `cite-highlight` (`#faedbc` light / `#3a2f0a` dark) with a `1 px` bottom underline in `warning`/`accent` for colour-independent verification (`accessibility.md` 4). Matching source card (3.7) and timeline step (3.4) highlight simultaneously.
  - *Pinned (clicked / Enter):* `accent` fill, `accent-fg` text. Parent claim span deepens to `cite-highlight-strong`.

#### Citation popover (Radix Popover / Floating UI)
- **Container:** `surface-2`, `1 px solid border-subtle`, `radius-md` (`8 px`), `elev-2`, `width: min(380px, calc(100vw - 32px))`, `pad-panel` (`16 px`). Flips automatically to avoid viewport collision; includes a safe hover bridge so moving the cursor from chip to popover never closes it (WCAG 1.4.13).
- **Contents (served from D-52 snapshot — works after 7-day index purge, FR-20):**
  1. **Header:** `BookOpen` (`16 px`, `accent`) + Article title (`text-base`, weight `500`, `text-primary`) + close `X` button when pinned.
  2. **Section breadcrumb:** `text-xs`, `text-secondary` (e.g., *"Section: Territorial changes"* or *"Infobox"*).
  3. **Snapshotted passage:** `sunken` inset block (`radius-xs`, `padding: 10px 12px`, `text-sm`, `max-height: 160px` scrollable). The specific supporting sentence(s) inside the passage carry `cite-highlight` (`<mark>` styled with `--cite-highlight` and `color: var(--text-primary)`).
  4. **Footer:** Left: revision reference (`rev 1248910234` in `text-xs`, `Geist Mono`, `text-tertiary`, tooltip *"Wikipedia revision captured when this answer was written"*). Right: link **"Open on Wikipedia"** (`text-sm`, `accent`, trailing `ArrowUpRight` `14 px` icon, `target="_blank"`, `rel="noopener noreferrer"`).

### 3.6 Gaps block (FR-4, `completed_with_gaps`, D-41)

Appears directly below the answer prose whenever `status === 'completed_with_gaps'`.

- **Container:** `warning-subtle` fill, `1 px solid border-subtle` (never a thick coloured left border, `direction.md` anti-slop #5), `radius-md` (`8 px`), `pad-panel` (`16 px`).
- **Header:** `TriangleAlert` (`16 px`, `warning`) + heading (`text-base`, weight `500`, `text-primary`) mapped from `end_reason`:
  - `gaps_reported`: *"What could not be verified"*
  - `budget_exhausted`: *"Stopped early: research budget reached"*
  - `cost_cap`: *"Stopped early: run cost limit ($0.50) reached"*
  - `no_evidence`: *"No matching Wikipedia evidence found"*
- **Body:** Clean bulleted list (`text-prose` or `text-base` `14/22 px`, `text-primary`) of each gap statement. In detailed mode, uncovered sub-questions appear clearly labelled beneath their gap.
- **Footer hint:** `text-xs`, `text-secondary`: *"Ask a follow-up question below to investigate any of these gaps further."*

### 3.7 Source card and sources rail (FR-4, FR-12, `direction.md` 4 & 5)

Lists every Wikipedia article cited (and optionally consulted) by the focused run.

- **Placement:**
  - `>=1280 px`: Sticky right **Sources rail** (`rail-w: 320 px`, `surface-1`, `1 px solid border-subtle` left divider, `pad-panel`). Shows sources for the run currently in view (or selected run); updates calmly as the user scrolls a multi-run chat.
  - `<1280 px`: Compact collapsible **Sources (`n`)** disclosure strip directly below the answer and gaps block inside the RunBlock (`screens.md` 9).
- **Source card (`@container` responsive):**
  - **Container:** `surface-2` (or `bg` inside the inline strip), `1 px solid border-subtle`, `radius-md` (`8 px`), `padding: 10px 12px`. Interactive button/card structure with a separate external-link anchor so nested interactive elements are avoided (`accessibility.md` 1).
  - **Top row:** Citation chip number badge(s) (`[1]`, `[3]`, `sunken`, `text-2xs`) + status badge:
    - Newly fetched: *"Added"* (`text-xs`, `text-secondary`).
    - Reused from collection (FR-12, D-38): `Bookmark` (`12 px`, `success`) + *"Reused"* (`success-subtle` ground, `success` text).
  - **Title:** Article title (`text-base`, weight `500`, `text-primary`, max 2 lines).
  - **Meta row:** Section count / cited passages count (e.g. *"Cited 2 times"* — plain phrase, no middle-dot string) + **"Open on Wikipedia"** icon link (`ArrowUpRight`, `aria-label="Open Treaty of Versailles on Wikipedia"`).
  - **Bidirectional evidence trace:**
    - Hovering a citation chip highlights its matching Source Card (`accent-subtle` fill, `1 px solid accent` border) and scrolls the rail gently if needed.
    - Hovering or clicking a Source Card highlights **all** claims in the answer that cite that article (`cite-highlight`) and on click scrolls the first citing claim into view (`03-frontend/screens.md` open question 3).

### 3.8 Clarification card (FR-7, FR-21, D-53, D-66)

Appears in the RunBlock when `status === 'awaiting_clarification'`.

- **Container:** `surface-2`, `1 px solid border-control` (slightly stronger border to signal required action), `radius-md` (`8 px`), `elev-1`, `pad-panel` (`16 px`).
- **Header:** `CircleHelp` (`18 px`, `warning`) + prompt from server (`text-prose`, weight `500`, `text-primary`, e.g., *"Need your input: which Mercury did you mean?"*).
- **Options list:** Vertical radio group (`space-stack-sm` = `8 px`). Each option is a full-width clickable tile (`radius-sm`, `1 px solid border-subtle`, `pad-control`):
  - Radio indicator + bold option label (`text-base`, weight `500`) + 1-line description (`text-sm`, `text-secondary`, e.g., *"The innermost planet in the Solar System"*).
  - Selected state: `accent-subtle` fill, `1 px solid accent` border.
- **Optional free-text option:** When offered by the server, final radio choice *"Something else"* reveals a single-line input (`maxlength="200"`, placeholder *"Clarify what you mean..."*, `text-base`).
- **Expiry notice:** `Clock` (`14 px`, `text-secondary` -> `warning` in final 30 min) + `tabular-nums` countdown: *"Your research slot is paused. Reply within 2h 48m (expires at 14:30) or this question will end."* (`text-xs`). Note: timer does not reset on activity (D-70).
- **Actions row:** Primary **Continue research** (`accent` fill, disabled until an option is chosen or free text >= 2 chars) + ghost **Cancel research** (`text-secondary`).
- **Race & expiry transition:** On `409 run_expired` or `run.expired`, transitions smoothly into the **Inactivity-ended callout** (3.13) with **Ask again** button prefilling the composer with the original question + selected option (`state-machine.md` 4).

### 3.9 Queue banner, Wikipedia wait, and budget meter (NFR-1, NFR-3, D-34, D-40)

#### Budget meter (compact inline bar, never KPI hero tiles)
Sits in the RunBlock sub-header while active, and inside the expanded timeline when completed. Uses `text-xs`, `tabular-nums`, `space-inline-sm`:

```text
Searches [■][■][□] 2/3    Fetches [■][□][□] 1/3    [Bookmark] 1 reused (free)    [TriangleAlert] 1 failed (free, max 3)
```

- **Segmented pips:** Three `14 × 6 px` rounded-xs (`2 px`) pills per resource. Filled = `accent` (or `warning` at `3/3` when budget is full); unfilled = `sunken` with `1 px solid border-subtle`.
- **Reused chip (shown only when `>0`):** `Bookmark` (`12 px`, `success`) + `"{n} reused (free)"` (`success-subtle`, `success`).
- **Failed fetches chip (shown only when `>0`):** `TriangleAlert` (`12 px`, `warning`) + `"{n} failed (free, max 3)"` (`warning-subtle`, `warning`).
- **Accessible text:** Each meter carries `role="meter" aria-valuemin="0" aria-valuemax="3" aria-valuenow="2" aria-label="Wikipedia searches used: 2 of 3"`.

#### Queue banner (`status === 'queued'`)
Calm `surface-1` bar (`1 px solid border-subtle`, `radius-sm`, `pad-control`) with `Clock` (`info` or `warning`) and exact server headline:
- Global queue: *"Waiting in line (position 3)"* (`tabular-nums`).
- Per-user cap: *"Waiting: you already have 2 research runs going"*.
- Resuming after clarification/crash: `RotateCw` (`info`) + *"Got your answer, picking up where we left off"* / *"Resuming after an interruption"*.
- Spend cap hit while already queued: `TriangleAlert` (`warning`) + *"Paused: daily service capacity reached, resumes at 00:00 UTC"*.

#### Wikipedia limiter wait (`phase === 'waiting_wikipedia'`)
Inline stage headline with `Clock` (`warning`), *"Waiting for Wikipedia (busy right now)"*, and a live `tabular-nums` elapsed counter (`0:07`). If Tavily search fallback triggers after 5 s (D-63), the collapsed detail logs it cleanly.

### 3.10 Notification status pill and toast (FR-6, FR-9, FR-10, D-66)

#### Run footer notification status pill
Appears in the RunBlock footer once terminal (omitted for `user_cancelled` / `skipped`, D-70). Plain inline pill (`text-xs`, `radius-xs`, `padding: 2px 8px`):

| `notifications.status` | Ground / Text | Icon | Copy |
|---|---|---|---|
| `pending_browser` | `sunken` / `text-secondary` | `Clock` | *"Sending alert..."* |
| `delivered_browser` | `success-subtle` / `success` | `CircleCheck` | *"Delivered in browser"* |
| `pending_email`, `sending` | `sunken` / `text-secondary` | `Clock` | *"Sending email..."* |
| `delivered_email` | `success-subtle` / `success` | `CircleCheck` | *"Emailed"* |
| `pending_retry` | `warning-subtle` / `warning` | `TriangleAlert` | *"Email retrying (attempt {n} of 5)"* |
| `failed` | `warning-subtle` / `warning` | `TriangleAlert` | *"Email delivery failed — your answer is saved here"* |

#### In-app toast (Radix Toast, bottom-right, `z-toast`)
- **Container:** `surface-2`, `1 px solid border-subtle`, `radius-md` (`8 px`), `elev-2`, `max-width: 360 px`, `padding: 12px 14px`. No thick coloured left border (`direction.md` anti-slop #5).
- **Persistent-info rule (`direction.md` anti-slop #15):** Toasts **never** carry the only copy of information. Every run finish, error, or expiry is also permanently recorded in the RunBlock and sidebar.
- **Events triggering a toast:**
  1. Run finished in another chat/tab -> `CircleCheck` / `TriangleAlert` + *"Research finished: \"{truncated question}\""* + **Open** action button. Auto-dismiss `6 s` (paused on hover/focus).
  2. Clarification 30-min reminder (`clarification.reminder`, D-66, browser-only) -> `Clock` (`warning`) + *"Reply within 30 minutes to keep your question active"* + **Reply** action button. Persistent until dismissed or answered.
  3. Action feedback (e.g., *"Email verified"*, *"Token copied"*, *"Chat archived"* + **Undo**). Auto-dismiss `5 s`.

### 3.11 Empty states

Sentence-case, direct, inviting one clear action (`direction.md` 8). No illustrations or decorative gradients.

| Surface | Type scale | Copy & primary action |
|---|---|---|
| **Brand-new account (0 chats)** | `text-3xl` (`30/36 px`) heading | *"Ask a question, verified against Wikipedia."* Subtext: *"Every material claim links to a passage you can check, and gaps are stated plainly."* + 3 clickable starter question pills (one factual, one comparative, one ambiguous like *"Tell me about Mercury"*) that prefill the composer without auto-submitting. |
| **New chat (returning user)** | `text-2xl` (`24/32 px`) heading | *"Start a new research thread"* + same 3 starter pills (compact row). |
| **Empty chat sidebar** | `text-sm` (`text-secondary`) | *"No chats yet. Ask a question to begin."* |
| **Empty personal API tokens** | `text-sm` (`text-secondary`) | *"No personal API tokens yet. Create one to submit research questions from scripts or external tools."* + **Create token**. |
| **Empty Research Map (0 runs)** | `text-xl` heading | *"Your research map builds automatically as you ask questions."* + **Ask a question** button. |

### 3.12 Skeletons

Used instead of centred spinners for loading content (`direction.md` 6). Calm `sunken` rounded bars (`radius-xs`, `4 px`), **zero moving shimmer gradient** (`direction.md` anti-slop #14). Optional gentle opacity breathe (`0.65 <-> 1.0`, `1800 ms`, static under `prefers-reduced-motion`).

- **Answer slot skeleton (during `writing` / `validating` / `judging`):** 4 lines (`100%`, `96%`, `92%`, `64%` width, height `16 px`, `10 px` gap) within `max-w: 68ch`, accompanied by a subtle caption below (`text-xs`, `text-tertiary`): *"Answer appears once every citation is checked."* (D-39).
- **Chat list skeleton:** 6 rows alternating `60%–85%` width (`height: 14 px`, `padding: 8px 10px`).
- **Research Map summary skeleton:** 3 heading bars + 4 body bars in the right panel while `map.progress` runs.

### 3.13 Run error, cancellation, and global shell callouts

All callouts share the exact same grammar: tinted `-subtle` surface + `1 px solid border-subtle` + `radius-md` + `16 px` status icon + plain sentence + explicit next action.

- **Failed run (`status === 'failed'`):** `error-subtle`, `CircleX` (`error`). Maps `end_reason` (`state-machine.md` 2.3):
  - `timeout`: *"Research timed out after 5 minutes (fast) / 15 minutes (detailed)."*
  - `provider_unavailable`: *"AI models are temporarily unavailable after trying backups. Please try again shortly."*
  - `invalid_model_output`: *"Could not produce a verifiable answer format. Please try again."*
  - `crash_loop` / `internal_error`: *"Something went wrong while running this research."* + `Error ID: err_9f2a1c` in `Geist Mono` (`text-xs`).
  - `collection_reset`: *"Interrupted by an operator maintenance reset."*
  - Action: **Try again** button (prefills composer with same question & mode so user confirms before spending daily quota, `03-frontend/screens.md` Decisions needed 2). Partial timeline stays visible above the callout.
- **Inactivity-ended (`cancelled` / `inactivity_timeout`, D-53):** `surface-1` (or `warning-subtle`), `Clock` (`warning`), *"Ended due to inactivity — no reply received within 3 hours."* Action: **Ask again** (prefills composer in the same active chat, D-66).
- **User cancelled (`cancelled` / `user_cancelled`):** Compact muted row: `Ban` (`text-tertiary`) + *"Cancelled"*. No notification badge.
- **Global shell banners (full-width bar above main pane, `padding: 8px 16px`, `text-sm`):**
  - *Email unverified:* `warning-subtle`, `TriangleAlert` + *"Verify your email to start research. Check `alex@example.com`."* + **Resend link**.
  - *Daily capacity reached (503, D-67):* `warning-subtle`, `TriangleAlert` + *"Daily service capacity reached. New questions are paused until 00:00 UTC. Past answers remain available."*
  - *Offline / Reconnecting:* `surface-2`, `1 px solid border-subtle`, floating subtle pill at top-center (`"Offline — reconnecting..."`), appears only after `>3 s` disconnect.

### 3.14 Command palette (`Ctrl/Cmd+K`, Arc/Raycast reference, `direction.md` 5)

Keyboard-first power path for switching chats and jumping across surfaces.

- **Container:** Native `<dialog>` or Radix Dialog (`surface-2`, `radius-lg`, `elev-3`, `width: min(560px, calc(100vw - 32px))`, top-anchored `15vh`).
- **Input:** `Search` (`16 px`) + borderless `text-base` input (*"Search chats or run a command..."*) + `Esc` `kbd` chip (`Geist Mono`, `text-xs`, `sunken`, `radius-xs`).
- **Groups:**
  1. **Actions:** *New chat*, *Open research map (all chats)*, *Open this chat's research map*, *Switch theme (Light / Dark / System)*, *Settings*, *Sign out*.
  2. **Recent chats:** Up to 8 matching chats (shows live dot if active run, `Archived` tag if archived).
- **Navigation:** `ArrowUp`/`ArrowDown` moves active highlight (`accent-subtle`), `Enter` executes, `Esc` closes and restores previous focus. (See Decisions needed 1 for v1 vs v1.1 scope.)

### 3.15 Research map graph nodes, edges, and cluster palette (FR-16, D-57, `tokens.md` 3.2)

Implements the visual encoding requested by `11-research-map/visualization.md` sections 3 and 4, using OKLCH colours that pass WCAG 1.4.11 (`>= 3:1`, and in fact `>= 4.6:1` in both themes so they also serve as readable legend text) while avoiding violet/lavender and terracotta (`direction.md` anti-slop #3).

#### 8-cluster categorical palette (computed WCAG contrast vs `bg`)

| Token | Name | Light OKLCH / hex | Light CR vs `#f9fafb` | Dark OKLCH / hex | Dark CR vs `#141518` |
|---|---|---|---|---|---|
| `--cluster-1` | Cobalt | `0.52 0.15 258` / `#2a67bd` | 5.33:1 | `0.72 0.13 258` / `#70a6f5` | 7.36:1 |
| `--cluster-2` | Teal | `0.52 0.10 195` / `#007a7b` | 4.94:1 | `0.74 0.10 195` / `#50bfbe` | 8.29:1 |
| `--cluster-3` | Forest | `0.51 0.12 152` / `#1e7942` | 5.19:1 | `0.74 0.12 152` / `#6cc185` | 8.35:1 |
| `--cluster-4` | Ochre | `0.55 0.12 72` / `#9c6400` | 4.74:1 | `0.78 0.12 75` / `#e4ac59` | 8.99:1 |
| `--cluster-5` | Ruby | `0.51 0.16 355` / `#a7336b` | 6.04:1 | `0.72 0.14 355` / `#e87da9` | 6.90:1 |
| `--cluster-6` | Crimson | `0.52 0.16 16` / `#b23548` | 5.75:1 | `0.72 0.14 18` / `#ef7d83` | 6.90:1 |
| `--cluster-7` | Cerulean | `0.53 0.11 226` / `#00789c` | 4.82:1 | `0.75 0.10 226` / `#61bbde` | 8.41:1 |
| `--cluster-8` | Olive | `0.52 0.10 118` / `#647025` | 5.17:1 | `0.75 0.10 118` / `#a8b76c` | 8.39:1 |
| `--cluster-other` | Neutral | `0.55 0.012 262` / `#6e7279` | 4.62:1 | `0.65 0.012 265` / `#8c8f97` | 5.64:1 |

*CVD check note:* Cluster order prioritizes colour-vision-deficiency separation across the top 4 clusters first (Cobalt blue -> Ochre warm -> Teal -> Ruby), and every cluster is always named in the legend and filterable by click (`accessibility.md` 7). Re-check under deuteranopia/protanopia simulation at implementation.

#### Node encoding (shape + size + outline, never colour alone)

| Node type | Base radius / size | Shape & outline | Fill token | Label rule |
|---|---|---|---|---|
| `chat` | `14 px` | Rounded square / thick `2 px` ring in `text-secondary`, chat glyph | `surface-2` | Always visible (`text-sm`, weight `500`) |
| `topic` | `6–18 px` (by question count) | Circle; merged topic+article adds a `1.5 px` outer "read" ring in `accent` | `--cluster-k` | Progressive zoom fade, largest first |
| `question` | `8 px` | Circle with subtle inner dot; failed/cancelled = dashed ring, hollow `bg` fill | `--cluster-k` | On zoom / hover (max 40 chars) |
| `article` | `5–12 px` (by times cited) | Square marker with small `"W"` glyph | `sunken` + `border-control` outline | On hover / zoom |
| `claim` | `4 px` | Diamond marker (hidden by default in All-chats scope) | `--cite-highlight-strong` (links to evidence trace, `direction.md` 4) | On hover / focus only |

#### Edge encoding
- **Default:** `1 px` (`+0.5–1.5 px` by weight), `text-primary` at `28%` opacity (light) / `30%` opacity (dark). Arrows off.
- **`related` (semantic similarity) edges:** Dotted stroke.
- **Hover / Focus:** Connected edges step to `80%` opacity in the hovered node's `--cluster-k` (or `--accent` for cross-cluster edges); unrelated nodes and edges dim to `15%` opacity.
- **Selected node:** `2 px` ring in `--accent` + outer halo in `--bg` for crisp separation.

#### Research map side panel cards
- **Insights Summary tab:** Structured semantic sections (**Overview**, **Themes** as clickable cluster pills with colour swatch + name, **How your interests evolved**, **Open threads and gaps**, **Suggested next questions** as clickable prefill buttons). Hovering any statement highlights its referenced nodes on the canvas via Sigma reducers.
- **Node Detail tab:** Shows type badge (shape icon + label), title, metadata (chat, first seen, citation count), snapshotted passages for `article` nodes (`D-52`), and primary CTA (**Open chat**, **Open question**, **Open on Wikipedia**, **Focus neighbours** with depth `1 | 2 | 3`).

## Open questions

1. When a run is `completed_with_gaps` due to `cost_cap` (D-41), should the UI mention the exact `$0.50` cap in the Gaps heading, or keep it generic (*"Stopped early: run cost limit reached"*) in case the operator changes the env var? (Prefer reading the cap value from the run payload or keeping wording generic.)
2. Should Source Cards in the right rail show only *cited* articles or also *consulted-but-uncited* articles in a collapsed sub-section? Current spec shows cited articles prominently and leaves consulted/skipped articles in the collapsible timeline step.
3. Should the Citation Popover include a **Copy quote with link** icon button? Helpful for research workflows, low visual clutter.

## Decisions needed

1. **Include the `Ctrl/Cmd+K` Command Palette in v1?** (`direction.md` 5)
   - (a) Include in v1 (chat search, new chat, theme toggle, jump to Research Map and Settings).
   - (b) Defer to v1.1; rely on the sidebar search input and keyboard shortcuts (`accessibility.md` 1) in v1.
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Delivers the Arc/Raycast keyboard-first polish (D-58); small footprint using existing Radix Dialog | Extra component and test surface before first release |
   | (b) | Faster v1 shipping; sidebar already has search and New chat | Loses one of the signature Raycast/Linear power-user ergonomics |
   - **Recommendation: (a)** — built as a thin ~120-line overlay over already-loaded TanStack Query chat data, with zero new backend endpoints.

2. **Claim node colour on the Research Map.**
   - (a) Marker yellow (`--cite-highlight-strong`) diamond everywhere, extending the **evidence trace** signature move (`direction.md` 4) onto the map.
   - (b) Muted cluster colour diamond (`visualization.md` 3), matching its parent cluster.
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Consistent semantic meaning ("yellow = evidence/claim") across thread, popover, and map | Visually distinct from cluster colour when Claims chip is toggled on in all-chats view |
   | (b) | Keeps cluster visual grouping uniform | Breaks the "yellow = claim/evidence" rule from `direction.md` 4 |
   - **Recommendation: (a)** — especially because claims are hidden by default in All-chats scope and appear mainly in single-chat or focused views where distinguishing claims from topics/articles matters most.
