# Spec: Frontend and research map

Part of the implementation spec; start at `README.md`. Decisions log wins on conflict.

## 14. Frontend
Visual design (type, colour, layout values) is superseded by D-81: use `frontend/design/art-direction.md` and `frontend/src/styles/tokens.css`. Behaviour below still applies.
(`03-frontend/stack.md:9-233`, `screens.md:9-270`, `10-ui-design/tokens.md:7-187`)
- **Routes:** Public `/login`, `/register`(+Turnstile), `/verify`(scrub), `/forgot-password`(+Turnstile), `/reset-password`(scrub); Auth `/`, `/chats/:chatId`(`?run=`), `/settings`, `*`(404). Banners: unverified, spend-capped, offline(>3s).
- **Components:** `AppShell`(248px sidebar, recency, rename/archive, theme); `Composer`(720px, Fast/Detailed tooltips, no model picker, 3..2000c, stable `request_id`); `RunBlock`(`RunTimeline` headlines+details+auto-fold, `BudgetMeter`, `QueueBanner`/Wiki wait, `ClarificationCard`+`Ask again`, `Cancel`, failed **"Try again" prefills composer** D-77); `AnswerView`(skeleton until `answer.ready` D-39, text claims, `CitationChip`+`CitationPopover` D-52+**marker-yellow evidence trace** D-77, `SourcesRail` `320px >=1280px`/inline `<1280px`, `GapsCallout`, `NotificationBadge`); `CommandPalette`(`Ctrl/Cmd+K`, `cmdk`, D-77); `Settings`(account/prefs/notif/API tokens).
- **Auth/SSE & Tokens (D-58/77):** Refresh 90s pre-expiry via `navigator.locks('wk-auth-refresh')`+`BroadcastChannel('wk-auth')`. `fetchStream`: <=2/tab, `Last-Event-ID`, 35s watchdog, 0ms `reauth`, exp backoff 3–30s, 429->5s poll, `seq` dedupe. Geist Sans(UI 13/20px, prose 16/26px 68ch)+Geist Mono; `light-dark()`+`/theme-init.js`; OKLCH neutral 260–265 (`bg` `#f9fafb`/`#141518`, `surface-1` `#f4f5f7`/`#18191d`, `surface-2` `#fff`/`#202226`, `sunken` `#eef0f3`/`#0f1013`), accent hue **262** (`#2e62c9`/`#81aaf7`), `--cite-highlight` (`#faedbc`/`#3a2f0a`) & `-strong` (`#f6dd90`/`#4e3e01`); WCAG 2.2 AA, `prefers-reduced-motion`, 2s `aria-live`, underline cues.


## 15. Research Map (v1 Scope Only)
(`11-research-map/implementation-plan.md:9-46`, D-25) **Phase 0 only:** create purge-safe `answers.summary`, `answer_claims`, `citations`, `sub_questions`, `topics`, `run_topics` (omit `research_maps`); writer emits `summary`, `is_key`(<=5), `topics`(1..5) written atomically in `finalize`; `RESEARCH_MAP_ENABLED=false`, `RESEARCH_MAP_INSIGHTS_ENABLED=false`. Phases 1–4 post-v1.
