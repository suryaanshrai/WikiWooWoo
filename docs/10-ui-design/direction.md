# UI design direction

Status: draft v0.1 (2026-12-21). Owner: UI design. Scope: visual and motion language for the WikiWooWoo web app. Structure, routing and tooling live in `docs/03-frontend/` (not yet written when this doc was drafted; reconcile names when it lands).

Requirements: FR-4, FR-5, FR-7, FR-9, FR-11, FR-16, FR-17, FR-18, FR-19, FR-21, NFR-1, NFR-3. Decisions: D-16, D-27, D-39, D-52, D-57, D-58, D-61, D-66.

Related docs in this folder: `tokens.md`, `motion.md`, `components.md`, `screens.md`, `accessibility.md`.

## 1. What we are designing

A working tool, not a marketing page. People ask research questions, watch the agent work, read a cited answer, and come back to their chats later. In the impeccable skill's terms this is an **Operate** surface (the visitor completes a task) with one **Read** surface inside it (the answer). Success looks like this:

- The user always knows what the run is doing and why it is waiting (queue, Wikipedia limiter, clarification).
- The user can check any claim against its Wikipedia passage in one hover or one keypress.
- Nothing on screen competes with the answer once it arrives.

## 2. Mood in one paragraph

Quiet, exact, and alive. A calm cool-grey workspace where the only saturated colour is the blue that means "this goes to Wikipedia", and the only warm colour is the marker-yellow that means "this is the evidence". Motion is small and constant: headlines settle, steps fold away, pips fill, the answer composes itself once it has been checked. The richness comes from many small, consistent responses to state, never from decoration.

## 3. What "minimal premium" means here, concretely

| Principle | Concrete rule |
|---|---|
| One thing at a time | The thread shows one question block per run. Internal steps are collapsed by default (D-39). Completed timelines fold into a single summary line. |
| Density with air | UI chrome at 13 to 14 px (Linear-like density); answer prose at 16 px with a 68ch measure. Tight groups inside a block, generous space between blocks. |
| Colour means something | Accent blue only on links, citations, the primary action, focus, and selection. Yellow only on evidence highlight. Red, amber, green only on status, always with an icon and text. |
| Borders before shadows | Surfaces separate by a 1 px subtle border and a small lightness step. Shadows only on things that float (popover, menu, dialog, toast). |
| Precision in the parts nobody draws | Themed focus ring, text selection colour, caret colour, scrollbars (`scrollbar-color`), tabular numerals on counters and timers, `text-wrap: balance` on headings and `pretty` on prose. |
| Motion explains state | Every animation answers "what changed?" Under 240 ms for routine changes. One authored moment: the answer reveal after validation (`motion.md` 4.9). |
| Plain words | Headlines come from code templates in sentence case (`state-machine.md` section 3). No jargon such as "RRF", "chunk", "checkpoint" in the main view; those live in collapsed details. |

## 4. Signature move: the evidence trace

Impeccable's Operate guidance says the visual world lends type, palette, density and **one signature move**, and never the layout or controls. Ours is the **evidence trace**:

- Hovering or focusing a citation chip tints the claim it supports with the marker-yellow highlight, opens the passage popover, and lights the matching source card in the sources rail (or the inline sources list on narrow screens).
- The same highlight colour marks the passage sentence inside the popover, the "Reading ..." step in the timeline that fetched the article (if expanded), and the claim node in the research map.
- One colour, one meaning, everywhere: "this text is backed by that passage".

This is specific to a citation-first research tool and cannot be lifted onto a generic chat app. It is also functional: it is the fastest way to verify a claim (FR-4).

## 5. How each reference informs a specific choice

Sources were studied from memory of the products and their public design writing. The web tools were rate-limited during drafting, so every external claim below is marked **re-check at implementation**.

| Reference | What we take | Where it shows up | What we leave |
|---|---|---|---|
| **Linear** ([How we redesigned the Linear UI](https://linear.app/now/how-we-redesigned-the-linear-ui), re-check at implementation) | Themes generated from a small set of variables in a perceptual colour space (they describe LCH with base, accent and contrast inputs); dense 13 px UI; a quieter sidebar than the content area; keyboard-first navigation. | `tokens.md` colour system in OKLCH with neutral + accent + contrast inputs; sidebar on `surface-1` one step dimmer than the thread; shortcut map in `accessibility.md`. | Their violet accent (and any violet: the taste skill bans it as a generated-UI tell). |
| **Perplexity** ([perplexity.ai](https://www.perplexity.ai), product observation, re-check at implementation) | Numbered inline citation chips; a sources strip tied to the answer; hover preview of a source. | Citation chip + popover (`components.md` 3.5); sources rail (`components.md` 3.7). | Token-streamed answer text (we reveal only after validation, D-39); shimmering "thinking" text. |
| **Vercel / Geist** ([vercel.com/geist](https://vercel.com/geist/introduction), [Geist font](https://vercel.com/font), re-check at implementation) | Geist Sans and Geist Mono (SIL OFL 1.1); a fixed, named type scale; high-contrast neutral greys; restrained radii; crisp 1 px borders. | Font choice and type roles (`tokens.md` 2); border-first elevation (`tokens.md` 6). | Pure black dark theme; Geist Mono as decoration (the impeccable craft floor bans monospace as a "technical" costume). Mono appears only for ids, timestamps in details, and keyboard hints. |
| **Arc / Raycast** ([arc.net](https://arc.net), [raycast.com](https://www.raycast.com), re-check at implementation) | The command palette as the power path (`Ctrl/Cmd+K`); a sidebar that feels like a tool tray; springy but short motion on layout changes; small delights on completion. | Command palette (`components.md` 3.14, Decisions needed 3); spring tokens for layout moves (`motion.md` 2); completion tick micro-animation. | Colourful per-space theming (one accent only); big playful transitions. |

## 6. Do and don't

| Do | Don't |
|---|---|
| Keep the answer the brightest, largest, calmest thing on screen once it arrives. | Stream answer tokens or animate words in one by one (D-39). |
| Show every wait with its reason: "Waiting in line (position 3)", "Waiting for Wikipedia (busy right now)". | Show a bare spinner with no words. |
| Collapse details by default; expand on demand; remember the user's last choice per chat. | Dump raw tool calls or JSON in the main view. |
| Use icon + text + colour for every status. | Encode status by colour alone. |
| Use one radius scale with hierarchy (small for chips, larger for the composer and dialogs). | Use the same rounded rectangle and the same grey shadow on everything (frontend-design "SaaS card kit" tell). |
| Use skeletons for loading lists and the answer slot. | Put spinners in the middle of content. |
| Use the platform: native `<dialog>`, `popover`, `color-scheme`, `prefers-reduced-motion`, View Transitions with fallbacks. | Re-implement scrollbars, selects, or modals for flavour. |
| Write controls as verb + object: "Ask", "Cancel research", "Open on Wikipedia". | Write "Submit", "OK", or vague "Something went wrong" without a reason. |

## 7. Anti-slop rules (binding)

Collected from the impeccable craft floor, the frontend-design skill's list of generated-design tells, and the taste skill's "never" list. A reviewer should reject a screen that breaks any of these.

1. No eyebrow or kicker labels above headings. No ALL-CAPS tracked-out labels.
2. No gradient text, no gradient washes, no glass or backdrop blur as decoration.
3. No violet or lavender anywhere in our own palette. No terracotta `#D97757`-style accent, no acid-green-on-black.
4. No hero-metric tiles (big number, small label). The budget meter is a labelled segmented bar, not a ring or a KPI tile.
5. No coloured `border-left` thicker than 1 px on callouts, gaps, toasts or alerts. Use an icon, a tinted surface and a 1 px border.
6. No identical card grid as page structure. Chats are a list, sources are a compact list, settings are sections.
7. No middle-dot meta strings ("A · B · C") and no "WORD — fragment" labels. Write a short sentence or use separate labelled fields.
8. No `→` appended to button or link text. External links use a real icon (lucide `ArrowUpRight`) with an accessible name.
9. No emoji or Unicode glyphs as icons. One icon set (lucide, the shadcn default), 1.5 px stroke at 16 px, 1.75 px at 20 px.
10. No numbered section markers (01 / 02) unless the content is a sequence. The timeline *is* a sequence, but it is shown by order and a 1 px guide line, not by big numbers.
11. No fade-in on scroll, no parallax, no page-load choreography. The app opens straight into the task.
12. No bounce or elastic easing by reflex. Springs are critically damped (no visible overshoot) except the one completion tick.
13. No near-black `#0B0B0B` / `#111` stand-ins: the dark ground is a defined token (`#141518`), lifted enough to show elevation steps.
14. No shimmering "thinking" text. Activity is shown by a small pulsing dot next to the live headline and by the headline itself.
15. Toasts never carry the only copy of information (persistent-toast guidance, modern-web-guidance `persistent-toast-notifications`).

## 8. Voice in the UI

- Sentence case everywhere. Short, plain verbs.
- The agent speaks through templates, not through personality: "Reading \"Apple Inc.\"", not "Ooh, let me dig into Apple!".
- Errors name the problem and the next step: "Could not read \"Granny Smith\": the page is a disambiguation page. Continuing with other articles."
- Empty states invite an action: "Ask your first question. Answers cite Wikipedia passages you can check."
- The same verb survives the whole flow: "Cancel research" button, "Research cancelled" toast, "Cancelled" headline.

## Open questions

1. Will the frontend agent adopt a chat UI kit (assistant-ui, Vercel AI Elements) whose default styling must be overridden to meet these rules? The anti-slop list assumes we restyle any kit fully.
2. Should the product name appear in the app chrome at all beyond the tab title and auth screens? Linear and Raycast keep their wordmark tiny; this doc assumes a small wordmark at the top of the sidebar.
3. Is a wordmark or logo being designed elsewhere? This doc does not design one.

## Decisions needed

1. **What is the signature move?**
   - (a) The evidence trace: one marker-yellow highlight linking claim, passage, source card, timeline step and map node.
   - (b) A distinctive live timeline (for example a growing vertical rail with animated connectors).
   - (c) No signature move; pure neutral polish.
   - **Recommendation: (a).** It is specific to a citation-first research tool and it speeds up the main verification task (FR-4). (b) adds motion without adding meaning; (c) reads as the category default.

2. **How strictly do we enforce the anti-slop list?**
   - (a) Binding: a design or code review rejects violations.
   - (b) Advisory: guidelines only.
   - **Recommendation: (a).** The list is short and each item has a functional reason; advisory lists erode fast.

3. **Which product mode governs trade-offs when they conflict (density vs expression)?**
   - (a) Operate first everywhere, with the answer as a Read surface.
   - (b) Treat the auth and empty states as small Persuade surfaces with more expression.
   - **Recommendation: (a), with a small allowance for (b) on the empty chat state only.** Users arrive to work; the empty state is the one place a little more type scale is allowed.
