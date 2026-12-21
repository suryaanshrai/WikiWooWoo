# Screen wireframes and responsive layouts

Status: draft v0.1 (2026-12-21). Owner: UI design (`docs/10-ui-design/`).

Requirements: FR-1, FR-4, FR-5, FR-6, FR-7, FR-8, FR-9, FR-10, FR-11, FR-12, FR-14, FR-16, FR-17, FR-18, FR-19, FR-20, FR-21, NFR-1, NFR-3, NFR-4, SEC-1, MU-2. Decisions: D-11, D-12, D-16, D-25, D-27, D-29, D-39, D-40, D-41, D-46, D-52, D-53, D-54, D-55, D-57, D-58, D-61, D-63, D-66, D-67, D-70.

Related docs: `direction.md`, `tokens.md` (breakpoints, column widths, spacing), `components.md` (component specs), `motion.md`, `accessibility.md`, `../03-frontend/screens.md` (routes and functional state transitions), `../11-research-map/visualization.md`.

All ASCII wireframes depict the desktop layout (`>=1280 px`, `sidebar-w: 248 px`, `thread-max: 720 px`, `rail-w: 320 px`) unless marked as mobile/tablet. Icons are shown in brackets (e.g., `[Check]`, `[Alert]`, `[Clock]`, `[Bookmark]`, `[↗]`) and represent `lucide-react` icons (`tokens.md` 9), never literal emoji or text arrows.

## 1. Global shell anatomy (`>=1280 px`)

```text
+---------------------------------------------------------------------------------------------------+
| (Optional global banner: Email unverified / Daily service capacity reached 503 / Offline pill)    |
+----------------------+----------------------------------------------------+-----------------------+
| Sidebar (248 px)     | Main thread column (flex-1, centred max-w: 720 px) | Right rail (320 px)   |
| surface-1            | bg                                                 | surface-1             |
|                      |                                                    |                       |
| Wordmark    [Panel]  | Sticky Chat Header (title, Map link, Actions ...)  | Sources rail (Chat)   |
| [+ New chat]         | -------------------------------------------------- |   OR                  |
|                      |                                                    | Insights / Node       |
| [Map] Research map   | Scrollable thread:                                 | detail panel (360 px  |
| [Gear] Settings      |   RunBlock 1 (folded timeline + answer + gaps)     | on /map routes)       |
|                      |   RunBlock 2 (live streaming / clarification)      |                       |
| [Search chats...]    |                                                    |                       |
|                      |                                                    |                       |
| Today / Yesterday    |                                                    |                       |
|   chat items...      |                                                    |                       |
|                      | -------------------------------------------------- |                       |
| Show archived (v)    | Sticky Composer (max-w: 720 px, surface-2, elev-1) |                       |
| Theme | user@mail    | [Ask a research question...         Fast|Detailed] |                       |
+----------------------+----------------------------------------------------+-----------------------+
```

- Extra viewport width beyond `1536 px` (`2xl`) goes into balanced outer margins around the `720 px` thread — prose never stretches beyond `68ch` (`tokens.md` 2 & 8).
- Sidebar is collapsible to `0 px` via the `[Panel]` icon or `Ctrl/Cmd+B`.

## 2. Chat screen — Idle / empty state (`/` or new chat)

```text
+----------------------+----------------------------------------------------------------------------+
| WikiWooWoo  [Panel]  |                                                                            |
| [+ New chat]         |                                                                            |
|                      |                                                                            |
| [Map] Research map   |                Ask a question, verified against Wikipedia.                 |
| [Gear] Settings      |                Every material claim links to a passage you can check,      |
|                      |                and gaps are stated plainly.                                |
| [Search chats...]    |                                                                            |
|                      |        [ Why did the Treaty of Versailles fail? ]                          |
| Today                |        [ Compare fission and fusion power plants ]                         |
|   No chats yet.      |        [ Tell me about Mercury ]                                           |
|   Ask a question     |                                                                            |
|   to begin.          |                                                                            |
|                      |        +--------------------------------------------------------------+    |
|                      |        | Ask a research question...                                   |    |
|                      |        |                                                              |    |
|                      |        | [ Fast | Detailed* ]                  Enter to ask  [ Ask ]  |    |
|                      |        +--------------------------------------------------------------+    |
|                      |                                                                            |
| [Sun/Moon] alex@...  |                                                                            |
+----------------------+----------------------------------------------------------------------------+
```

- Brand-new accounts (`0` chats) use `text-3xl` for the heading; returning users starting a new chat see a quieter `text-2xl` heading (*"Start a new research thread"*).
- Clicking a starter pill prefills the composer without auto-submitting.
- No right Sources rail renders until the chat contains at least one run with sources.

## 3. Chat screen — Streaming & wait states (`/chats/:chatId`)

Shows an active Detailed run with queue/Wikipedia wait awareness, live budget meter, one expanded detail step, and the post-validation answer skeleton (`D-39`).

```text
+----------------------+----------------------------------------------------+-----------------------+
| Sidebar              | Treaty of Versailles origins        [Map]   [...]  | Sources (2)           |
|                      +----------------------------------------------------+                       |
| Today                | Why did the Treaty of Versailles fail to keep      | +-------------------+ |
| > Treaty of Vers.. * | peace in Europe?                  [Detailed] 14:12 | | [Added]           | |
|   Mercury history    |                                  [Cancel research] | | Treaty of         | |
|                      |                                                    | | Versailles    [↗] | |
| Yesterday            | Searches [■][■][□] 2/3   Fetches [■][□][□] 1/3     | | 12 sections       | |
|   CRISPR enzymes     | [Bookmark] 1 reused (free)                         | +-------------------+ |
|                      |                                                    |                       |
|                      | [Check] Understanding your question          [>]   | +-------------------+ |
|                      |   |                                                | | [Bookmark Reused] | |
|                      | [Check] Breaking your question into 3 parts  [>]   | | Weimar Republic   | |
|                      |   |                                                | |               [↗] | |
|                      | [Check] Searching Wikipedia for "Treaty of..." [v] | | Saved article     | |
|                      |   |   Candidates:                                  | +-------------------+ |
|                      |   |   - Treaty of Versailles                       |                       |
|                      |   |   - Weimar Republic [Bookmark Already saved]   |                       |
|                      |   |   - Reparations [Alert Disambiguation]         |                       |
|                      |   |                                                |                       |
|                      | [Check] Reading "Treaty of Versailles"       [>]   |                       |
|                      |   |                                                |                       |
|                      | [Clock] Waiting for Wikipedia (busy right now) 0:06|                       |
|                      |   |                                                |                       |
|                      | (●) Checking every citation                  [>]   |                       |
|                      |                                                    |                       |
|                      |  ================================================  |                       |
|                      |  ==============================================    |                       |
|                      |  ===========================================       |                       |
|                      |  ==============================                    |                       |
|                      |  Answer appears once every citation is checked.    |                       |
|                      |                                                    |                       |
|                      +----------------------------------------------------+                       |
|                      | +------------------------------------------------+ |                       |
|                      | | Ask a follow-up question...                    | |                       |
|                      | | [ Fast | Detailed* ]     Enter to ask  [ Ask ] | |                       |
|                      | +------------------------------------------------+ |                       |
+----------------------+----------------------------------------------------+-----------------------+
```

**Queued variant (replaces timeline before `running` begins):**

```text
+----------------------------------------------------------------------+
| [Clock] Waiting in line (position 3)               [Cancel research] |
+----------------------------------------------------------------------+
```
(Or: *"Waiting: you already have 2 research runs going"*, or *"Paused: daily service capacity reached, resumes at 00:00 UTC"*.)

## 4. Chat screen — Clarification & inactivity-ended states

### 4.1 Awaiting clarification (`status === 'awaiting_clarification'`, FR-7, D-53)

```text
+----------------------------------------------------------------------+
| Tell me about Mercury                                 [Detailed]     |
|                                                    [Cancel research] |
| [Check] Understanding your question                            [>]   |
|   |                                                                  |
| [Help]  Need your input: which Mercury did you mean?                 |
|                                                                      |
| +------------------------------------------------------------------+ |
| | [Help] Need your input: which Mercury did you mean?              | |
| |                                                                  | |
| | +--------------------------------------------------------------+ | |
| | | (*) Mercury (planet)                                         | | |
| | |     The innermost planet in the Solar System                 | | |
| | +--------------------------------------------------------------+ | |
| | | ( ) Mercury (element)                                        | | |
| | |     Chemical element with symbol Hg and atomic number 80     | | |
| | +--------------------------------------------------------------+ | |
| | | ( ) Mercury (mythology)                                      | | |
| | |     Roman god of commerce, communication, and travelers      | | |
| | +--------------------------------------------------------------+ | |
| | | ( ) Something else                                           | | |
| | +--------------------------------------------------------------+ | |
| |                                                                  | |
| | [Clock] Your research slot is paused. Reply within 2h 48m        | |
| |         (expires at 17:00) or this question will end.            | |
| |                                                                  | |
| | [ Continue research ]   [ Cancel research ]                      | |
| +------------------------------------------------------------------+ |
+----------------------------------------------------------------------+
```

### 4.2 Ended due to inactivity (`cancelled` / `inactivity_timeout`, D-53, D-66)

```text
+----------------------------------------------------------------------+
| Tell me about Mercury                                 [Detailed]     |
|                                                                      |
| +------------------------------------------------------------------+ |
| | [Clock] Ended due to inactivity — no reply received within       | |
| |         3 hours (asked at 14:00).                                | |
| |                                                                  | |
| | [ Ask again ]                                                    | |
| +------------------------------------------------------------------+ |
| [Check] Delivered in browser                                         |
+----------------------------------------------------------------------+
```
- The chat stays `active` (D-66); clicking **Ask again** prefills the composer below with `"Tell me about Mercury"` (plus any chosen option if a `409 run_expired` race occurred).

## 5. Chat screen — Answered state (evidence trace, popover, gaps, sources rail)

```text
+----------------------+----------------------------------------------------+-----------------------+
| Sidebar              | Treaty of Versailles origins        [Map]   [...]  | Sources (2)           |
|                      +----------------------------------------------------+                       |
| Today                | Why did the Treaty of Versailles fail to keep      | +===================+ |
| > Treaty of Vers..   | peace in Europe?                  [Detailed] 14:12 | | [1] [Added]       | |
|                      |                                                    | | Treaty of         | |
|                      | +------------------------------------------------+ | | Versailles    [↗] | |
|                      | | [Check] Researched in 38 s using 2 searches    | | | Cited 3 times     | |
|                      | |         and 2 articles            [Show steps] | | +===================+ |
|                      | +------------------------------------------------+ |   (accent-subtle:     |
|                      |                                                    |    evidence trace on) |
|                      | ==The treaty imposed heavy territorial and         |                       |
|                      | financial penalties on Germany== [1]*, which       | +-------------------+ |
|                      |   +--------------------------------------------+   | | [2] [Bookmark     | |
|                      |   | [Book] Treaty of Versailles            [x] |   | |      Reused]      | |
|                      |   | Section: Territorial changes               |   | | Weimar Republic   | |
|                      |   | +----------------------------------------+ |   | |               [↗] | |
|                      |   | | "...Germany lost about 13 percent of   | |   | | Cited 1 time      | |
|                      |   | | ==its pre-war territory and all of its | |   | +-------------------+ |
|                      |   | | overseas colonies== under Part II..."  | |   |                       |
|                      |   | +----------------------------------------+ |   |                       |
|                      |   | rev 1248910234     Open on Wikipedia [↗]   |   |                       |
|                      |   +--------------------------------------------+   |                       |
|                      | fueled political instability across the Weimar     |                       |
|                      | Republic [2].                                      |                       |
|                      |                                                    |                       |
|                      | +------------------------------------------------+ |                       |
|                      | | [Alert] What could not be verified             | |                       |
|                      | | - Exact post-1932 Lausanne Conference terms    | |                       |
|                      | |   were not covered in the fetched articles.    | |                       |
|                      | | Ask a follow-up below to investigate further.  | |                       |
|                      | +------------------------------------------------+ |                       |
|                      |                                                    |                       |
|                      | [Check] Delivered in browser                       |                       |
|                      +----------------------------------------------------+                       |
|                      | Composer ...                                       |                       |
+----------------------+----------------------------------------------------+-----------------------+
```
*(Legend: `==...==` indicates `cite-highlight` / `cite-highlight-strong` marker-yellow background; `[1]*` is the pinned citation chip.)*

**Non-interactive ambiguity variant (FR-8, D-46):** When clarification is off and the question is ambiguous, an info block sits directly above the two brief cited sections: *"Showing the two most common meanings for \"Mercury\". Ask a follow-up to focus on one:"* with prefill chips `[ Focus on Mercury (planet) ]` `[ Focus on Mercury (element) ]`.

## 6. Chat screen — Error, cancelled, and archived states

### 6.1 Failed run (`status === 'failed'`)

```text
+----------------------------------------------------------------------+
| Compare lunar south pole crater temperatures          [Detailed]     |
|                                                                      |
| [Check] Understanding your question                            [>]   |
| [Check] Searching Wikipedia for "Lunar south pole"             [>]   |
| [X]     Reading "Shackleton (crater)": Page fetch timed out    [>]   |
|                                                                      |
| +------------------------------------------------------------------+ |
| | [X] AI models are temporarily unavailable after trying backups.  | |
| |     Please try again shortly.                                    | |
| |     Error ID: err_9f2a1c                                         | |
| |                                                                  | |
| | [ Try again ]                                                    | |
| +------------------------------------------------------------------+ |
| [Alert] Email retrying (attempt 2 of 5)                              |
+----------------------------------------------------------------------+
```

### 6.2 Archived chat banner (D-70)

```text
+----------------------------------------------------------------------+
| [Archive] This chat is archived. Unarchive it to ask new questions.  |
|                                                  [ Unarchive chat ]  |
+----------------------------------------------------------------------+
| (Composer disabled below: "Unarchive this chat to ask a question.")  |
+----------------------------------------------------------------------+
```

## 7. Chat list / sidebar states (FR-17)

```text
+------------------------+    +------------------------+    +------------------------+
| WikiWooWoo     [Panel] |    | Inline rename state:   |    | Loading skeleton:      |
| [+ New chat]           |    |                        |    |                        |
|                        |    | +--------------------+ |    |  ================      |
| [Map] Research map     |    | | Versailles notes_  | |    |  ============          |
| [Gear] Settings        |    | +--------------------+ |    |  ==================    |
|                        |    | Enter save · Esc undo  |    |  ==============        |
| [Search chats...]      |    |                        |    |  ================      |
|                        |    | Context menu (...):    |    |  ===========           |
| Today                  |    | +--------------------+ |    |                        |
| > Treaty of Vers.. (●) |    | | Rename             | |    |                        |
|   Mercury query  [Help]|    | | Open research map  | |    |                        |
|                        |    | | Archive            | |    |                        |
| Last 7 days            |    | +--------------------+ |    |                        |
|   CRISPR-Cas9          |    |                        |    |                        |
|   Solar sails          |    |                        |    |                        |
|                        |    |                        |    |                        |
| [v] Show archived (2)  |    |                        |    |                        |
|   Old Rome [Archived]  |    |                        |    |                        |
|                        |    |                        |    |                        |
| [System|Light|Dark]    |    |                        |    |                        |
| alex@example.com  [...] |    |                        |    |                        |
+------------------------+    +------------------------+    +------------------------+
```
*(In the inline rename help line, render two separate labelled key hints `[Enter] Save` `[Esc] Cancel` — no middle-dot string per `direction.md` anti-slop #7.)*

## 8. Research map screen (`/map` and `/chats/:chatId/map`, FR-16, D-57)

### 8.1 Graph view (`>=1024 px`)

```text
+-----------------------------------------------------------------------------------------------+
| [<- Back]  Research map   [ This chat | All chats* ]   [Search nodes...]     [ Graph* | List ]|
| Types: [Chats*][Questions*][Articles*][Topics*][Claims]   Date: [30d v]   [Include archived]  |
+-----------------------------------------------------------+-----------------------------------+
| [View as list] (keyboard skip link)                       | [ Summary* | Node details ]       |
|                                                           |                                   |
|         (■) Interwar Europe [chat]                        | Overview                          |
|            \                                              | Your recent research connects     |
|             (●) Treaty of Versailles [topic]              | interwar European diplomacy with  |
|            /   \                                          | early 20th-century monetary       |
|       [W]       (o) Why did Versailles fail? [question]   | policy across 6 questions.        |
|       Weimar     \                                        |                                   |
|       Republic    <> Reparations burden [claim]           | Themes (click to filter)          |
|                                                           | [■] European Diplomacy (4)        |
|                   (●) Gold Standard [topic]               | [■] Planetary Science (2)         |
|                                                           |                                   |
|                                                           | Open threads and gaps             |
|                                                           | - Lausanne Conference 1932        |
|                                                           |                                   |
| Legend: [■] Diplomacy  [■] Space   [Re-layout] [+][-][Fit]| Suggested next questions          |
+-----------------------------------------------------------+ [ How did the Dawes Plan work? ]  |
| Timeline: [Play]  |========●--------------|  Dec 1 - 21   |                                   |
|                                                           | Updated 10m ago       [ Refresh ] |
+-----------------------------------------------------------+-----------------------------------+
```

### 8.2 Accessible List view (toggle or default `<768 px`)

```text
+-----------------------------------------------------------------------------------------------+
| Toolbar (identical Scope / Filters / Search / [ Graph | List* ])   Display: [ Grouped* | Table]|
+-----------------------------------------------------------------------------------------------+
| [■] European Diplomacy (4 questions, 5 articles)                                              |
|   Topic: Treaty of Versailles                                                                 |
|     - [Question] Why did the Treaty of Versailles fail to keep peace?   Dec 21  [Open in chat]|
|     - [Article]  Treaty of Versailles (cited 3 times)                   [Open on Wikipedia ↗] |
|     - [Article]  Weimar Republic (cited 1 time)                         [Open on Wikipedia ↗] |
|   Topic: Gold Standard                                                                        |
|     - [Question] When did Britain leave the gold standard?              Dec 20  [Open in chat]|
|                                                                                               |
| [■] Planetary Science (2 questions, 2 articles)                                               |
|   ...                                                                                         |
+-----------------------------------------------------------------------------------------------+
```

## 9. Responsive behaviour across breakpoints (`tokens.md` 8)

| Breakpoint | Width | Sidebar | Thread & Composer | Sources / Map Panel | Research Map default |
|---|---|---|---|---|---|
| Base (mobile) | `<640 px` | Off-canvas left drawer (`translateX`, backdrop `overlay`) | Full width, `16 px` gutters; composer sticky at bottom with `env(safe-area-inset-bottom)` | Sources collapsible strip inline under answer; Map details in bottom sheet | **List view** (Graph behind toggle button) |
| `sm` | `640–767 px` | Off-canvas drawer | Single column, `20 px` gutters | Same as mobile | **List view** |
| `md` (tablet) | `768–1023 px` | Collapsible overlay drawer | Centred `max-w: 720 px`, `24 px` gutters | Sources inline strip; Map panel slide-over right (`340 px`) | **Graph view** |
| `lg` (laptop) | `1024–1279 px` | Docked `248 px` (collapsible) | Centred `max-w: 720 px` | Sources inline strip; Map panel docked right (`340 px`) | **Graph view** |
| `xl` / `2xl` | `>=1280 px` | Docked `248 px` (collapsible) | Centred `max-w: 720 px`; extra width to margins | Sources rail docked right (`320 px`); Map panel docked (`360 px`) | **Graph view** |

### 9.1 Mobile Chat answered (`375 px`) & Mobile Map List (`375 px`)

```text
+-----------------------------+     +-----------------------------+
| [=] Treaty of Vers..  [Map] |     | [<-] Research map  [Graph]  |
+-----------------------------+     +-----------------------------+
| Why did the Treaty of       |     | [Search nodes...] [Filters] |
| Versailles fail? [Detailed] |     |                             |
|                             |     | [■] European Diplomacy (4)  |
| [Check] Researched in 38 s  |     |  Treaty of Versailles       |
|         [Show steps]        |     |   Why did Versailles fail?  |
|                             |     |   Treaty of Versailles [↗]  |
| The treaty imposed heavy    |     |   Weimar Republic      [↗]  |
| penalties on Germany [1],   |     |                             |
| fueling instability [2].    |     | [■] Planetary Science (2)   |
|                             |     |  Mercury                    |
| +-------------------------+ |     |   Tell me about Mercury     |
| | [Alert] What could not  | |     +-----------------------------+
| | be verified             | |     | ^ Insights summary (drag)   |
| | - Lausanne terms...     | |     | Overview: Your research...  |
| +-------------------------+ |     +-----------------------------+
|                             |
| [v] Sources (2)             |
|   [1] Treaty of Vers..  [↗] |
|   [2] Weimar Republic   [↗] |
|                             |
| [Check] Delivered in browser|
+-----------------------------+
| Ask a follow-up...          |
| [Fast|Detailed*]     [ Ask ]|
+-----------------------------+
```
- On mobile (`<640 px`), tapping a citation chip `[1]` opens the passage popover as a clean bottom sheet (`radius-lg` top corners, `elev-3`) so quotes are easy to read and scroll with one thumb without cramped horizontal collision.

## 10. Auth screens (`/login`, `/register`, `/verify`, `/forgot-password`, `/reset-password`, D-54)

Centred single card (`max-w: 400 px`, `surface-2`, `1 px solid border-subtle`, `radius-lg`, `pad-panel: 24 px`) on `bg`. Zero promotional illustrations (`direction.md` 7).

```text
+--------------------------------------------+    +--------------------------------------------+
|               WikiWooWoo                   |    |               WikiWooWoo                   |
|                                            |    |                                            |
|  Sign in                                   |    |  Check your email                          |
|                                            |    |                                            |
|  Email                                     |    |  If an account can be created for          |
|  +--------------------------------------+  |    |  alex@example.com, we sent a verification  |
|  | alex@example.com                     |  |    |  link valid for 24 hours.                  |
|  +--------------------------------------+  |    |                                            |
|                                            |    |  [ Back to sign in ]                       |
|  Password                                  |    |                                            |
|  +--------------------------------------+  |    +--------------------------------------------+
|  | ••••••••••••••                [Show] |  |
|  +--------------------------------------+  |    +--------------------------------------------+
|                                            |    |  Reset password                            |
|  [              Sign in               ]    |    |                                            |
|                                            |    |  New password (10–128 characters)          |
|  Forgot password?       Create an account  |    |  +--------------------------------------+  |
+--------------------------------------------+    |  | ••••••••••••                  [Show] |  |
                                                  |  +--------------------------------------+  |
                                                  |  [          Update password           ]    |
                                                  +--------------------------------------------+
```
- `/verify` renders a focused status card (*"Verifying your email..."* -> redirects to `/` with toast; or expired-link message with **Resend verification email**).
- Errors render inline inside `error-subtle` with `CircleX` icon and generic copy on `401` (*"Incorrect email or password"*).

## 11. Settings screen (`/settings`, D-54, D-58, FR-1, FR-9, FR-18)

Single-column sectioned page (`max-w: 680 px`, `space-stack-lg` between sections, separated by `1 px solid border-subtle` dividers — no card grid per `direction.md` anti-slop #6).

```text
+----------------------+------------------------------------------------------------------------+
| Sidebar              | Settings                                                               |
|                      | ---------------------------------------------------------------------- |
|                      | Account                                                                |
|                      |   Email             alex@example.com  [Check Verified]                 |
|                      |   Daily quota       [■■■■■■□□□□□□□□□□□□□□]  6 of 20 runs today         |
|                      |                     Resets at 00:00 UTC                                |
|                      |   Password          [ Change password ]                                |
|                      |                                                                        |
|                      | ---------------------------------------------------------------------- |
|                      | Research preferences                                                   |
|                      |   Default mode      [ Fast | Detailed* ]                               |
|                      |                     Applies to new questions; changeable per question. |
|                      |   Clarification     [x] Ask me to clarify ambiguous questions          |
|                      |                     When off, answers briefly cover top 2 meanings.    |
|                      |   Appearance        [ System* | Light | Dark ]                         |
|                      |                                                                        |
|                      | ---------------------------------------------------------------------- |
|                      | Notifications                                                          |
|                      |   Desktop alerts    Enabled   [ Send test alert ]                      |
|                      |   Email fallback    Sent to alex@example.com if no browser tab         |
|                      |                     acknowledges within 30 seconds.                    |
|                      |                                                                        |
|                      | ---------------------------------------------------------------------- |
|                      | Personal API tokens (2 of 10 active)                 [ Create token ]  |
|                      |                                                                        |
|                      |   Name          Prefix           Scopes           Last used            |
|                      |   CLI script    wwt_3f9a1c...    runs:write,read  2 hours ago [Revoke] |
|                      |   CI monitor    wwt_8b10de...    runs:read        Never       [Revoke] |
+----------------------+------------------------------------------------------------------------+
```

**One-time secret reveal dialog (after `POST /v1/tokens` -> `201`):**

```text
+----------------------------------------------------------------------+
| Personal API token created                                       [x] |
|                                                                      |
| Copy this token now. You will not be able to see it again.           |
|                                                                      |
| +------------------------------------------------------------------+ |
| | wwt_3f9a1c2b9e4d7a01f6c82b5e1a9d4f7c3b8e2a10          [ Copy ]  | |
| +------------------------------------------------------------------+ |
|                                                                      |
|                                                           [ Done ]   |
+----------------------------------------------------------------------+
```

## Open questions

1. In a long chat with 5+ completed runs, should the right **Sources rail** (`>=1280 px`) track whichever run occupies the centre of the viewport (via `IntersectionObserver`), or stay pinned to the most recent run unless the user clicks a citation in an older run? (Tracking the viewport-centred run with a small label *"Sources for question 2"* feels most natural.)
2. Should the mobile chat header expose a quick **Sources (n)** button that opens the Sources bottom sheet, or is the collapsible inline Sources strip below each answer sufficient?

## Decisions needed

1. **Mobile citation popover presentation (`<640 px`).**
   - (a) Render as a bottom sheet on `<640 px` and an anchored floating popover on `>=640 px`.
   - (b) Render as an anchored floating popover at all viewport widths (using Floating UI `shift` + `flip`).
   | Option | Pro | Con |
   |---|---|---|
   | (a) | Comfortable thumb-level reading for multi-line Wikipedia passage quotes on narrow phones; never obscures the surrounding claim text awkwardly | Requires one responsive wrapper around Radix Popover / Dialog |
   | (b) | One component path everywhere | On 360 px screens, a 320 px popover covers most of the viewport anyway and can clip near the sticky composer |
   - **Recommendation: (a).**

2. **Sidebar rail mode when collapsed on desktop (`>=1024 px`).**
   - (a) Collapse completely to `0 px` (reopen via top-left `[Panel]` button or `Ctrl/Cmd+B`), maximizing calm reading space around the `720 px` thread.
   - (b) Collapse to a `52 px` icon-only mini-rail (`New chat`, `Research map`, `Settings`).
   - **Recommendation: (a)** — matches Linear and Perplexity's clean reading mode, keeps the chrome quiet (`direction.md` 3), and avoids mystery icon-only buttons without text labels.
