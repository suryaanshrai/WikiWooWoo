# Frontend screens, interactions, and states

Status: draft v0.1 (2026-12-21). Owner: frontend (`docs/03-frontend/`).

Requirements: FR-1, FR-4, FR-5, FR-6, FR-7, FR-8, FR-9, FR-10, FR-11, FR-12, FR-14, FR-16, FR-17, FR-18, FR-19, FR-20, FR-21, NFR-1, NFR-2, NFR-3, NFR-4, REL-5, SEC-1, SEC-2, SEC-3, MU-1, MU-2. Decisions: D-11, D-12, D-16, D-25, D-27, D-29, D-34, D-38, D-39, D-40, D-41, D-46, D-51, D-52, D-53, D-54, D-55, D-57, D-58, D-61, D-63, D-66, D-67, D-68, D-70.

Related docs: `stack.md` (routing, SSE, auth, notifications), `../10-ui-design/direction.md` (voice, evidence trace, anti-slop), `../10-ui-design/tokens.md` (breakpoints, spacing, typography), `../11-research-map/feature-spec.md`, `../11-research-map/visualization.md`. Note: ASCII wireframes and visual styling details belong to `../10-ui-design/screens.md`; this doc owns routes, functional behavior, state transitions, and edge states.

## 1. Route map and global shell

| Route | Auth guard | Purpose |
|---|---|---|
| `/login` | Public (redirects to `/` if signed in) | Email + password sign in |
| `/register` | Public | Self-registration + "Check your email" confirmation |
| `/verify` | Public | Consumes email verification token (`?token=...`) and signs in |
| `/forgot-password` | Public | Requests password reset email (generic 202) |
| `/reset-password` | Public | Consumes reset token (`?token=...`) and sets new password |
| `/` | Authenticated | New-chat landing / most recent active chat |
| `/chats/:chatId` | Authenticated | Chat view (optional `?run=<runId>` deep link scrolls & highlights) |
| `/map` | Authenticated (lazy chunk) | All-chats Research Map (FR-16) |
| `/chats/:chatId/map` | Authenticated (lazy chunk) | Single-chat Research Map |
| `/settings` | Authenticated | Account, preferences, notifications, personal API tokens |
| `*` | Any | Clean 404 screen ("Page not found" + link home) |

### Global shell banners (shown at top of main pane when active)
- **Email unverified (`users.status === 'unverified'`, D-54/D-55):** Persistent calm warning bar: "Verify your email to start research. Check `<email>` or resend the link." Button: **Resend link** (3/hr rate limit with cooldown feedback).
- **Global daily spend cap hit (`service.paused` signal or `503 service_capacity_reached`, D-67):** Calm warning bar: "Daily service capacity reached. New questions are paused until 00:00 UTC. Past answers and your research map remain available."
- **Offline / Reconnecting:** Subtle pill shown only when `navigator.onLine === false` or SSE disconnected for >3 s ("Offline — updates will resume when reconnected").

## 2. Auth screens (D-54, SEC-1, SEC-2)

All auth screens sit centered (`max-w: 400 px`) on `bg`, using `surface-2` card + `border-subtle`, crisp sentence-case headings (`text-2xl`), and no promotional graphics (`direction.md` 7).

### 2.1 Sign in (`/login`)
- Fields: Email (RFC 5322, max 254), Password (10–128 chars, show/hide toggle).
- Actions: **Sign in**, links to **Forgot password** and **Create an account**.
- States:
  - Submitting: button disabled with inline spinner label ("Signing in...").
  - Invalid credentials (`401`): generic message ("Incorrect email or password")—never reveals whether the email exists (`multi-user-and-security.md` T12).
  - Rate limited (`429`): "Too many sign-in attempts. Try again in a few minutes."
  - Account disabled (`403 account_disabled`): "This account has been disabled. Contact the service operator."

### 2.2 Register (`/register`)
- Fields: Email, Password (10–128 chars; live length indicator, no arbitrary symbol-composition rules per SEC-2; rejects breached passwords with server error message), Confirm password.
- Submit (`POST /v1/auth/register` -> `202`): transitions cleanly into confirmation view: "Check your email — if an account can be created for `<email>`, we sent a verification link (valid for 24 hours)." Same copy whether email is new or existing (no enumeration).

### 2.3 Verify email (`/verify`)
- Mounts with token read from URL and immediately scrubbed via `history.replaceState` (`Referrer-Policy: no-referrer`, `stack.md` 4.1).
- States:
  - Loading: "Verifying your email..."
  - Success (`200`): hydrates session, redirects to `/` with toast "Email verified — ready to research."
  - Expired / already used (`400` / `410`): "This verification link has expired or was already used." Offers **Sign in to resend** (or **Resend verification email** if already signed in as unverified).

### 2.4 Forgot & Reset password (`/forgot-password`, `/reset-password`)
- Request form always returns generic confirmation ("If an account matches `<email>`, a 1-hour reset link is on its way").
- Confirm form scrubs URL token on mount, accepts new password (10–128 chars), on `200` navigates to `/login` with banner: "Password updated. All browser sessions were signed out; any personal API tokens remain active (we emailed you a list)" (D-70).

## 3. Chat list and sidebar (FR-17, D-29)

Docked at `>=1024 px` (`248 px` wide, collapsible), slide-over drawer `<1024 px`. Sits on `surface-1` (one step quieter than the thread, `direction.md` 5).

- **Top row:** Small product wordmark + collapse sidebar toggle + **New chat** primary/subtle button.
- **Navigation links:** **Research map** (all chats) and **Settings**.
- **Search filter:** Compact input filtering loaded chats by title locally (and server search if paginated).
- **Chat list items:** Grouped by recency (Today, Yesterday, Last 7 days, Older), ordered by `last_run_at DESC`.
  - Each row shows: truncated title, live status dot if the chat has a non-terminal run (accent pulsing dot = running/queued; warning dot = awaiting clarification), and a hover/focus `...` menu (**Rename**, **Archive** / **Unarchive**).
  - Inline rename validates 1–120 chars; `Enter` saves, `Escape` cancels; optimistic TanStack Query update with rollback on error.
  - **Show archived** toggle at bottom of list reveals archived chats with a muted `Archived` tag.
- **Footer:** Theme switcher (System / Light / Dark, D-58), user email/avatar trigger -> **Settings** / **Sign out**.
- **States:**
  - Empty: "No chats yet. Ask a question to start your first research thread."
  - Loading: 6 shimmer-free pulse-muted skeleton bars (`sunken`, `radius-xs`).
  - Error: "Could not load chats" + **Retry**.

## 4. Chat view and composer (FR-1, FR-17, FR-18, D-27, D-61)

### 4.1 Chat header
- Left: Sidebar toggle (when collapsed/mobile), editable chat title (`text-xl`), run count badge if >0.
- Right: **Research map** button (opens `/chats/:chatId/map`), chat actions menu (**Rename**, **Archive** / **Unarchive**).
- **Archived banner (D-70):** If `chat.status === 'archived'`, displays a subtle bar: "This chat is archived. Unarchive it to ask new questions." Button: **Unarchive chat**. Composer is disabled (and server also enforces `409 chat_archived`).

### 4.2 Composer
Anchored at the bottom of the centre column (`max-w: 720 px`, `surface-2`, `radius-lg`, `elev-1`).

- **Question textarea:** Placeholder "Ask a research question...", auto-grows up to 6 lines, validates 3–2,000 chars (`SEC-2`). Character counter appears in `tabular-nums` once >=1,600 chars.
- **Mode toggle (FR-18, D-27):** Two-segment control: **Fast** | **Detailed**.
  - Default initialized from user settings; selectable per question before submit; immutable once submitted (recorded on the run).
  - **Tooltips** (accessible via hover and keyboard focus on each segment, plus subtle helper info icon):
    - **Fast:** "Quicker answer with a single search pass. Faster, less exhaustive verification."
    - **Detailed:** "Multi-step research loop with decomposition, claim-by-claim citation validation, and review. Slower, highest grounding."
  - **No provider or model picker (D-61):** Users never choose Claude/Gemini/OpenAI; operator presets control models per stage.
- **Interactive clarification indicator:** Uses user's setting (default On). Optional compact toggle or subtle badge when turned off ("Clarification off — ambiguous questions will answer top 2 meanings", FR-8, D-46).
- **Submit button:** Labelled **Ask** (verb + object, `direction.md` 6), disabled when empty/invalid/unverified/archived/service-paused. Keyboard: `Enter` submits, `Shift+Enter` inserts newline (configurable or standard—see Decisions needed 1).
- **Submit error handling:**
  - `403 email_unverified`: highlights unverified banner and inline helper.
  - `409 chat_archived`: shows inline alert with **Unarchive chat** button.
  - `409 request_id_conflict`: shows inline error and resets pending `request_id`.
  - `429 daily_quota_exceeded`: "You've reached your daily limit of 20 research runs. Resets at 00:00 UTC."
  - `429` submit rate limit: "Slow down — you can ask again in `<n>` seconds" (reads `Retry-After`).
  - `503 service_capacity_reached` (D-67): triggers global spend-cap banner ("Paused until 00:00 UTC").

### 4.3 Empty chat state (`/new`)
The one area with slightly larger type (`text-2xl` / `text-3xl` for brand-new accounts, `tokens.md` 2):
- Heading: "Ask a question, verified against Wikipedia."
- Subtext: "Every material claim links to the passage that supports it, and gaps are stated plainly."
- 3 clickable starter question pills (one straightforward, one comparative/detailed, one intentionally ambiguous like "Tell me about Mercury" to showcase clarification) that prefill the composer without auto-submitting.

## 5. Run block: timeline, budget, waits, clarification, cancel, and errors

Each submitted question renders a self-contained **RunBlock** inside the chat thread, ordered by `chat_ordinal`.

### 5.1 Question header
- Displays user's question (`text-lg`), mode pill (`Fast` or `Detailed`), timestamp, and **Cancel research** button while non-terminal (`queued`, `running`, `awaiting_clarification`).

### 5.2 Live run timeline (FR-5, FR-19, D-39)
- **Active state:** Vertical sequence with a 1 px subtle guide line (`direction.md` anti-slop #10: no big step numbers).
  - Each stage change renders a plain-language **headline** (`visibility = 'headline'`, `text-base`) straight from server templates (`state-machine.md` 3): e.g., *"Understanding your question"*, *"Searching Wikipedia for \"Treaty of Versailles\""*, *"Reading \"Treaty of Versailles\""*, *"Checking every citation"*.
  - Active headline shows the live activity dot (or optional orb, `prebuilt-options.md` Decisions needed 1); finished headlines show `CircleCheck` (`success`).
  - **Collapsible internal steps (`visibility = 'detail'`):** Collapsed by default (D-39). Clicking a stage row toggles its detail drawer, showing:
    - Search queries + candidate articles (with `Already saved` / `Disambiguation` badges, FR-12).
    - Articles `added` (fetched), `reused` (`Bookmark` icon, "Using saved article — 0 fetch budget"), `failed` (`CircleX` + explicit reason e.g. "404 Not found", "Disambiguation page", "Article too large", NFR-4), `skipped`, or `truncated` (>200k chars, D-50).
    - Retrieved passage snippets (title, section, short excerpt, score).
    - Agent loop decision rationale (plain text only, SEC-3).
    - Validation / judge notes and backup-model fallback notices ("Switched to backup model", D-68).
- **Completed state:** Timeline automatically folds into a single clickable summary row above the answer (e.g., `CircleCheck` *"Researched in 38 s using 2 searches and 3 articles"* + **Show steps** toggle). Remembers expand/collapse state if the user manually opened it (`direction.md` 6).

### 5.3 Budget meter (NFR-3, D-34)
Compact inline bar tucked beside/below the timeline header (never KPI hero tiles, `direction.md` anti-slop #4), using `tabular-nums`:
- **Searches:** 3 segmented pips + `1/3 searches`.
- **Fetches:** 3 segmented pips + `2/3 fetches`.
- **Reused count (when >0):** subtle chip `1 reused (free)` (FR-12).
- **Failed fetches (when >0):** warning chip `1 failed (free, max 3)` (D-34).
- Updates live on every `budget.updated` event.

### 5.4 Queue position and Wikipedia wait states (NFR-1, D-40, D-63)
- **Queued (`status === 'queued'`):** Displays exact headline for the three server conditions (`concurrency-and-budgets.md` 2.4):
  1. `"Waiting in line (position 3)"` — live-updated by user stream `queue.position`.
  2. `"Waiting: you already have 2 research runs going"` — no misleading position number.
  3. `"Paused: daily service capacity reached, resumes at 00:00 UTC"` — for runs already queued when the cap tripped.
  - Resumed runs show `"Got your answer, picking up where we left off"` (`resume_clarification`) or `"Resuming after an interruption"` (`resume_crash` / `resume_drain`).
- **Waiting for Wikipedia (`phase === 'waiting_wikipedia'`):** Shows `Clock` icon (`warning`) + *"Waiting for Wikipedia (busy right now)"* + elapsed wait timer (`tabular-nums`). If the limiter wait exceeds 5 s and search switches to Tavily (D-63), the collapsed detail records *"Wikipedia is busy; searched via fallback"*.

### 5.5 Clarification card (FR-7, FR-21, D-53, D-66)
When `status === 'awaiting_clarification'`, a raised card (`surface-2`, `radius-md`, `border-control`) appears below the timeline:
- Icon (`CircleHelp`) + heading from `clarification.prompt` (e.g., *"Need your input: which Mercury did you mean?"*).
- Radio-style option buttons (`option_id`, `label`, `description`) plus optional free-text input ("Other — specify in up to 200 characters") when offered.
- Expiry line (`tabular-nums`): *"Your research slot is paused. Reply within 2h 48m (expires at 14:30) or this question will end."*
- Primary button: **Continue research** (`POST /v1/runs/{id}/clarification` -> `202` -> run re-enters queue keeping its original `queue_ts`, D-66). Secondary button: **Cancel research**.
- Race handling:
  - `409 run_expired`: card transitions cleanly to the inactivity-ended state below.
  - `409 already_answered` (e.g., answered in another tab): refreshes run state and dismisses the card.

### 5.6 Inactivity-ended state (FR-21, D-53, D-66, D-70)
When `status === 'cancelled'` and `end_reason === 'inactivity_timeout'`:
- Calm neutral/warning callout: `Clock` icon + *"Ended due to inactivity — no reply received within 3 hours."* Shows original prompt timestamp.
- Action button: **Ask again** — prefills the composer in the **same chat** (which stays active, D-66) with the original question (and if the user had just clicked an option when 409 hit, appends that selection) with a new `request_id`.

### 5.7 Cancel flow (FR-14, D-70)
- Clicking **Cancel research** calls `POST /v1/runs/{id}/cancel`.
- While `queued` or `awaiting_clarification`: immediate `200`, settles to `Ban` icon + *"Cancelled"*.
- While `running`: `202` sets button to *"Cancelling..."* (disabled) until `run.finished` / cancelled event arrives.
- User-cancelled runs show no notification badge (`notifications.status === 'skipped'`, D-70).

### 5.8 Run error states (`status === 'failed'`, REL-5, NFR-4)
Error callout (`error-subtle`, 1 px `border-subtle`, `CircleX` icon—never a thick left border) maps `end_reason` (`state-machine.md` 2.3) to plain copy:
- `timeout`: *"Research timed out after 5 minutes (fast) / 15 minutes (detailed)."*
- `provider_unavailable`: *"Our AI models are temporarily unavailable after trying backups. Please try again shortly."*
- `invalid_model_output`: *"Could not produce a verifiable answer format. Please try again."*
- `crash_loop` / `internal_error`: *"Something went wrong while running this research."* + support reference `error_id` in `Geist Mono`.
- `collection_reset`: *"Interrupted by an operator maintenance reset. Please try again."*
- Every failed run keeps its partial timeline visible above the error and offers **Try again** (creates a new run with a new `request_id`, Decisions needed 2).

## 6. Answer view, citations, popovers, sources rail, gaps, and notification status

### 6.1 Post-validation answer reveal (FR-4, D-39)
- During `writing`, `validating`, and `judging`, the answer area shows a calm 4-line text skeleton (`sunken`) beneath the active headline—never streamed answer tokens.
- Once `answer.ready` arrives, the validated answer composes cleanly in `text-prose` (`16/26 px`, `max-w: 68ch`).
- **Non-interactive ambiguity (FR-8, D-46):** If `answers.other_interpretations` is non-empty, displays a calm info block naming the interpretations covered (top 2 brief cited answers) with one-click follow-up buttons ("Focus on `<meaning>`") that prefill the composer.

### 6.2 Inline citation chips, popovers, and the evidence trace (FR-4, D-52, `direction.md` 4)
Each material claim renders inline numbered citation chips (`[1]`, `[2]`, `text-2xs`, `sunken`, `radius-xs`, full `aria-label="Citation 1: Treaty of Versailles, Section: Territorial changes"`).

**Evidence trace interaction (signature move):**
1. **Hover or keyboard focus** on chip `[1]`:
   - Tints the parent claim span in `cite-highlight` (marker yellow).
   - Opens the **Citation Popover** (`surface-2`, `elev-2`, `radius-md`) after a 150 ms hover delay (instant on click/Enter/Space).
   - Highlights source card `[1]` in the right **Sources rail** (`>=1280 px`) or inline sources strip (`<1280 px`).
   - If the timeline is expanded, highlights the `"Reading ..."` step for that article.
2. **Citation Popover contents (all from D-52 snapshot — works identically even after 7-day purge, FR-20):**
   - Article title (`text-base`, `weight 500`) + section breadcrumb (`text-xs`, `text-secondary`).
   - Snapshotted passage quote (`sunken` inset block, `text-sm`) with the supporting excerpt highlighted.
   - Footer row: revision permalink (`rev_id`) + external link **"Open on Wikipedia"** with `ArrowUpRight` icon (`https://en.wikipedia.org/...`, `target="_blank"`, `rel="noopener noreferrer"`).
3. **Click / Enter** on chip `[1]` pins the popover (`cite-highlight-strong`) so the user can select quote text or click the Wikipedia link; `Escape` or outside click unpins and restores focus.

### 6.3 Sources rail and inline sources strip
- Desktop (`>=1280 px`): Sticky `320 px` right rail (`surface-1`) listing every cited article for the active/focused run in the viewport, showing citation number(s), article title, `Added` vs `Reused` (`Bookmark`) tag, section count, and external link. Clicking a source card highlights all claims in the answer that cite it.
- Narrower viewports (`<1280 px`): Compact collapsible **Sources (n)** strip directly beneath the answer and gaps block.

### 6.4 Gaps block (FR-4, `completed_with_gaps`)
Rendered below the answer in `warning-subtle` with 1 px `border-subtle` and `TriangleAlert` icon:
- Heading: *"What could not be verified"* (or *"Stopped early: research budget reached"* / *"Stopped early: USD 0.50 run cost limit reached"* / *"No matching Wikipedia evidence found"* depending on `end_reason`).
- Bulleted list of `answers.gaps` (`detail` text, linked to uncovered sub-questions in detailed mode).
- Helpful next-step hint: *"You can ask a follow-up question in this chat to dig deeper into any of these points."*

### 6.5 Notification status pill (FR-6, FR-9, FR-10)
Shown subtly in the run footer once terminal (omitted for `user_cancelled` / `skipped`):

| Backend `notifications.status` | Pill icon & label |
|---|---|
| `pending_browser` | `Clock` — "Sending alert..." |
| `delivered_browser` | `CircleCheck` — "Delivered in browser" |
| `pending_email`, `sending` | `Clock` — "Sending email..." |
| `delivered_email` | `CircleCheck` — "Emailed" |
| `pending_retry` | `TriangleAlert` — "Email retrying (attempt `<n>` of 5)" |
| `failed` | `TriangleAlert` — "Email delivery failed — your answer is saved here" |

## 7. Settings screen (`/settings`) (D-54, D-58, FR-1, FR-9, FR-18)

Single-column sectioned layout (`max-w: 680 px`, no card grid per `direction.md` anti-slop #6).

1. **Account:**
   - Verified email address (read-only in v1) + status badge (`Verified` / `Unverified` + **Resend verification**).
   - **Change password** form (current password, new password 10–128 chars).
   - Daily run quota meter: *"Used `6` of `20` research runs today (resets 00:00 UTC)"*.
2. **Research preferences:**
   - Default answer mode: **Fast** | **Detailed** (with trade-off descriptions).
   - Interactive clarification default: Switch (**Ask me to clarify ambiguous questions**; when off, answers top 2 meanings automatically, FR-8).
   - Appearance: **System** | **Light** | **Dark** segmented control (D-58).
3. **Notifications:**
   - Desktop alerts status + contextual **Enable notifications** / **Send test alert** button (`stack.md` 6.2).
   - Read-only note explaining the 30-second browser ACK window and automatic SMTP email fallback to the user's verified email (FR-10).
4. **Personal API tokens (D-54, FR-1 external senders):**
   - Disabled with notice if email is unverified.
   - Header with count (`3 of 10 active tokens`) + **Create token** button.
   - Table/list of tokens: Name, masked prefix (`wwt_3f9a1c2b...` in `Geist Mono`), scopes (`runs:write`, `runs:read`, `stream`), created date, `Last used` (or "Never"), expiry date, **Revoke** button (opens confirmation `<dialog>`).
   - **Create token dialog:** Name (1–60 chars), scope checkboxes, expiry select (30 d, 90 d default, 1 year, No expiry). On `201`, transitions to a **one-time secret reveal** box (`Geist Mono` + **Copy token** button + warning *"You won't be able to see this token again"*).
   - Empty state: *"No personal API tokens yet. Create one to submit research questions from scripts or external tools."*

## 8. Research map screen (`/map`, `/chats/:chatId/map`) (FR-16, D-25, D-57)

Full specification in `../11-research-map/feature-spec.md` and `../11-research-map/visualization.md`. Frontend screen contract:

- **Top toolbar:**
  - Scope toggle: **This chat** (when entered from a chat) / **All chats**.
  - Filter chips: node types (**Chats**, **Questions**, **Articles**, **Topics**, **Claims** — Claims off by default in All-chats scope, on in Chat scope), Date range (`7d`, `30d`, `All`, custom), Chat multi-select + **Include archived** toggle (All-chats scope).
  - Type-ahead **Search** input (filters and zooms camera on Enter).
  - View toggle: **Graph** | **List** (remembered per user; defaults to **List** `<768 px`).
- **Main canvas (Graph view):**
  - Lazy-loaded `SigmaCanvas` (`sigma` v4 + `graphology` + ForceAtlas2 web worker).
  - Shape + size + cluster-color encoding (never color alone); merged topic+article nodes show a thin "read" ring (`feature-spec.md` 4).
  - Hover dims unrelated nodes to 15% and shows a 1-line tooltip; click selects node and opens right detail panel; Alt-click or **Focus** button enters local-graph mode (depth 1–3 selector).
  - Bottom **Timeline bar**: date slider over `first_seen_at` + **Play** button (Play disabled under `prefers-reduced-motion`; slider always works).
  - Accessible `role="img"` summary + visible **"View as list"** link before the canvas in tab order.
- **Accessible List view:**
  - Same filtered data grouped by cluster -> topic -> questions & articles (plus flat sortable table toggle: Type, Label, Chat, First seen, Connections). Arrow-key navigation, `/` focuses search; selecting an item and switching to Graph focuses that node.
- **Right panel (`360 px` desktop, bottom sheet `<1024 px`):**
  - **Insights Summary tab (default when no node selected):**
    - If never generated: **Generate summary** button ("Takes about 10 seconds").
    - If generating (`map.progress` via user stream): step progress list (`collecting`, `backfilling`, `linking`, `clustering`, `writing`, `validating`) with thin progress bar; graph remains interactive.
    - If ready: structured sections — **Overview**, **Themes** (clickable cluster filters), **How your interests evolved**, **Open threads and gaps**, **Suggested next questions** (clicking prefills the composer in the target chat without auto-submitting!). Hovering any statement highlights its referenced `refs` nodes on the graph.
    - If stale: badge *"3 new questions since this summary"* + **Refresh** button.
  - **Node detail tab (when a node is clicked):** Shows full details for `chat`, `question` (incl. sub-questions + coverage), `article` (snapshotted passages from `GET /v1/me/articles/{page_id}/citations`), `topic`, or `claim`, with primary action (**Open chat**, **Open question**, **Open on Wikipedia**, **Focus**, **Open in answer**).
- **Edge states (from `feature-spec.md` 9):**
  - No runs: empty state + **Ask a question** CTA.
  - 1 run only: graph works; **Generate summary** disabled ("Ask at least 2 questions for a summary").
  - Active runs in progress: note above map ("2 questions still running; they will appear when finished").
  - Daily map quota hit (`429`, 10/day): inline notice with 00:00 UTC reset; graph still usable.
  - Global daily spend cap hit (`503`): summary paused until 00:00 UTC; graph still usable (no LLM needed).
  - Truncated (>400 runs): note *"Showing the latest 400 questions — narrow the date filter to view older ones."*

## 9. Responsive behavior summary

| Breakpoint | Sidebar | Main workspace | Sources rail / Map right panel | Research map default |
|---|---|---|---|---|
| `<640 px` (mobile) | Off-canvas drawer (sheet) | Single column, `16 px` gutters, sticky composer | Sources inline under answer; Map details in bottom sheet | **List view** (Graph behind button) |
| `640–767 px` (`sm`) | Off-canvas drawer | Single column, `20 px` gutters | Same as mobile | **List view** |
| `768–1023 px` (`md`) | Collapsible overlay drawer | Centered thread (`max-w: 720 px`), `24 px` gutters | Sources inline; Map panel as slide-over | **Graph view** |
| `1024–1279 px` (`lg`) | Docked (`248 px`, collapsible) | Centered thread (`max-w: 720 px`) | Sources inline; Map panel docked (`340 px`) | **Graph view** |
| `>=1280 px` (`xl`, `2xl`) | Docked (`248 px`, collapsible) | Centered thread (`max-w: 720 px`); extra width goes to margins | Sources rail docked right (`320 px`); Map panel docked (`360 px`) | **Graph view** |

## Open questions

1. Should the run metadata footer show the operator's frozen preset / answering model names (aligning with `01-architecture/overview.md` open question 3), or hide model names completely since users do not choose providers (D-61)?
2. Should the chat sidebar support pinning favorite chats, or keep v1 strictly to rename + archive per FR-17?
3. When a user clicks a source card in the right Sources rail, should it scroll the first citing claim into view if it is off-screen, in addition to highlighting all citing claims? (Recommended: yes.)

## Decisions needed

1. **Composer submit shortcut: `Enter` to send or `Cmd/Ctrl+Enter` to send?**
   - (a) `Enter` submits, `Shift+Enter` inserts a newline (standard across Perplexity, ChatGPT, and Claude).
   - (b) `Cmd/Ctrl+Enter` submits, `Enter` inserts a newline (safer for multi-paragraph research prompts).
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Matches muscle memory from Perplexity/Linear/chat tools; fastest for 1–2 line questions | Occasional accidental submit if user hits Enter mid-thought |
   | (b) | Prevents accidental submits on long multi-part questions | Feels sluggish for short questions; surprises users expecting Enter |
   - **Recommendation: (a)** (`Enter` submits, `Shift+Enter` newline), with a subtle `Enter to ask` hint in the composer footer.

2. **One-click "Try again" on failed runs (`state-machine.md` open question 1)?**
   - (a) Show a **Try again** button on failed runs that creates a new run in the same chat with the same question and mode (new `request_id`).
   - (b) Prefill the composer with the failed question so the user reviews/edits and presses **Ask**.
   - **Recommendation: (b).** Prefilling the composer keeps retry behavior consistent with suggested questions in the Research Map (`feature-spec.md` 8) and "Ask again" on inactivity expiry (`state-machine.md` 4), and avoids accidentally spending the user's daily run quota (`20/day`, D-55) on an unfixable prompt.
