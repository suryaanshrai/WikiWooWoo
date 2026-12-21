# Art direction: WikiWooWoo

**Brief.** Asking a question should feel like following a thread through an encyclopedia, with someone highlighting the proof as they go.

**Register.** Blue link, yellow marker: the two native colours of reading Wikipedia. Encyclopedia typography on a saturated link-blue field.

**Anchor.** The evidence thread: a drawn line that ties a claim to the passage that proves it. It is the same line that links article titles on the home screen, connects steps during a run, and joins a citation to its source in an answer. Everything else is quiet.

**Anti-brief.** Never a grey SaaS admin panel. No rounded card grids, no pastel info boxes, no gradient washes, no purple, no cream paper with terracotta.

## Rules

- **Two voices.** Libertinus (the maintained fork of Linux Libertine, Wikipedia's wordmark face) speaks for the research: questions, answers, article titles, passages, headlines. Geist speaks for the tool: buttons, labels, status, settings. Never mix them within one role.
- **Yellow is evidence or the primary action.** Highlighted claims and passages, the active step, the one main button on a screen. Always with `--on-marker` text. Never decoration.
- **Blue is links and the field.** The field (sidebar, home, auth) is solid `--field`, no gradient.
- **Shape.** Paper objects (sources, passages, gaps) are square. Controls are pills. Sheets (composer, palette, dialogs) use `--r-sheet`.
- **Grouping** uses space, alignment and hairlines before boxes.
- **Alignment.** Everything is left aligned to the page margin. Nothing is centred except the 404 and dialogs' position.
- **Scale.** Display type is at least 6x UI type on desktop. Display tracking -0.02em, line-height 1.0.
- **Labels** are sentence case. No tracked capitals, no middle-dot metadata strings, no arrows on buttons, no numbered eyebrows.
- **Motion.** Lines draw (900ms) and marker swipes left to right. UI feedback 220ms. No fade-up on scroll. Under reduced motion everything is in its end state at once.
- **Values** come from `src/styles/tokens.css` only.
