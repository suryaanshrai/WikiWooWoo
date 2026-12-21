# Research map: feature spec

Status: draft v0.1 (2026-12-21). Planned and documented now, implemented later (D-25).

Requirements: FR-16, FR-17, FR-11, FR-20, MU-1, MU-2, SEC-3. Decisions: D-24, D-25, D-29, D-51, D-52, D-55, D-57, D-61, D-67, D-70.

Related docs in this folder: `data-and-pipeline.md` (what is stored and generated), `visualization.md` (renderer and look), `evaluation.md` (quality bars), `implementation-plan.md` (phases).

## 1. What it is

The research map is an Obsidian-style graph of what one user has been researching, plus a short written summary of what they seem to be exploring. It answers two questions for the user:

1. "What have I looked into, and how does it connect?" (the graph)
2. "What am I actually exploring, what is still open, and what should I ask next?" (the summary)

It is built only from the user's own history (MU-1). Everything it shows comes from data that survives the 7-day index purge: chats, runs, answer summaries, key claims, topics and citation snapshots (D-51, D-52, ADR-011). The map never reads the live `chunks` table.

Obsidian's graph view is the model: a force-directed graph with a **global graph** (everything) and a **local graph** (one note and its neighbours up to a chosen depth), filters, colour **groups** defined by queries, display options (arrows, text fade threshold, node size, link thickness) and an **Animate** option that grows the graph in creation order, plus tunable forces (center, repel, link force, link distance) ([Obsidian Help: Graph view](https://obsidian.md/help/Plugins/Graph+view)). We copy the concepts that help a researcher (local graph, filters, groups as colours, animate as a timeline) and drop the ones that are knobs for power users (raw force sliders).

## 2. User stories

| # | As a user I want to... | So that... | Phase |
|---|---|---|---|
| US-1 | open a map of one chat | I see which articles and topics my questions in that chat touched | 1 |
| US-2 | click any node and open the question, article, claim or chat behind it | the map is a way back into my history (FR-11) | 1 |
| US-3 | filter by node type and by date | I can cut the noise | 1 |
| US-4 | see a list/table version of the same map | I can use it with a keyboard or screen reader | 1 |
| US-5 | open a map across all my chats | I see how my research areas connect | 3 |
| US-6 | see topics grouped into coloured clusters | I recognise my research themes at a glance | 3 |
| US-7 | ask for a written summary of what I'm exploring | I get themes, how my interests moved, open threads and next questions | 2 (chat), 3 (all) |
| US-8 | click a suggested next question and get it prefilled in the right chat | I can continue my research in one step (I still press submit) | 2 (chat), 3 (all) |
| US-9 | focus a node and see only its neighbourhood (local graph, depth 1 to 3) | I can study one topic without the whole hairball | 4 |
| US-10 | drag a timeline slider or press play | I see how my research grew over time | 4 |
| US-11 | search the map | I find a topic or article by name | 1 |

## 3. Scope

| Scope | Contents | Default filters |
|---|---|---|
| **Chat** (`scope=chat`) | One chat's runs and everything they link to | All node types on, including key claims |
| **All chats** (`scope=all`) | Every chat of the user | Claims hidden until a node is focused (`visualization.md` 5); archived chats excluded (Decisions needed 2) |

Which runs are included:

| Run state | Included? | Shown as |
|---|---|---|
| `completed`, `completed_with_gaps` | Yes | Question node with articles, topics, key claims |
| `failed`, `cancelled` (including `inactivity_timeout`, D-53) | Yes | Question node with a dashed outline; topics only if backfilled (`data-and-pipeline.md` 4.2); no claims or articles |
| `queued`, `running`, `awaiting_clarification` | No | A one-line note above the map: "2 questions still running; they will appear when finished" |

Out of scope for v1: sharing or exporting maps, maps across users, articles that were read but not cited, editing the graph (renaming or merging topics by hand), mobile-specific layout beyond the list view.

## 4. Nodes

Node types follow D-57. Every node has `id`, `type`, `label`, `first_seen_at` (drives the timeline), `chat_ids` (drives the chat filter) and `cluster_id` (topics, questions and articles only).

| Type | ID format | Source (all purge-safe) | Attributes | Size encodes |
|---|---|---|---|---|
| `chat` | `chat:<chat_id>` | `chats` | title, status (active/archived), run count, last run date | number of questions |
| `question` | `q:<run_id>` | `runs`, `answers.summary`, `sub_questions` | question text, mode (fast/detailed), status, end reason, 2-sentence answer summary, gaps count, sub-questions with coverage (shown in the detail panel, not as nodes: Decisions needed 1), created/finished time | fixed |
| `article` | `a:<page_id>` | `citations` (snapshots) | title, Wikipedia URL, rev ids cited, number of citations by this user, questions citing it | times cited by this user |
| `topic` | `t:<topic_id>` | `topics`, `run_topics` | label, Wikipedia title and URL if linked (`data-and-pipeline.md` 4.3), aliases, number of questions | number of questions about it |
| `claim` | `c:<run_id>:<claim_no>` | `answer_claims WHERE is_key` | claim text (truncated label, full text in panel), judge support (supported/partial/unsupported, detailed mode only), citation numbers | fixed, small |

**Topic that is also a cited article.** When a topic links to Wikipedia page P and the user cited P, both describe the same thing. We show **one node** of type `topic` with a "read" ring and the article attributes attached, instead of two nodes joined by an edge (Decisions needed 3). This removes the most common duplicate pair and makes the graph read as "concepts I explored", with sources hanging off them.

## 5. Edges

| Edge | From -> To | Source | Weight | Shown by default |
|---|---|---|---|---|
| `contains` | chat -> question | `runs.chat_id` | 1 | Yes (all-chats scope); chat node omitted in chat scope |
| `cites` | question -> article | `citations` grouped by `(run_id, page_id)` | number of citations | Yes |
| `about` | question -> topic | `run_topics` | `run_topics.weight` | Yes |
| `asserts` | question -> claim | `answer_claims.is_key` | 1 | With claims |
| `supported_by` | claim -> article | `answer_claims.citation_nos` joined to `citations.page_id` | 1 | With claims |
| `mentions` | article -> topic | Topic label or alias found in the user's cited passage snapshots of that article (`data-and-pipeline.md` 4.4) | number of passages | Yes |
| `related` | topic -> topic | Co-occurrence: number of the user's questions tagged with both | shared questions | Top 5 per topic in all-chats scope |

Edges are undirected for layout; the direction is kept for the detail panel wording ("cited by", "mentions"). Arrows are off by default, as in Obsidian.

```mermaid
flowchart LR
  CH[chat] -- contains --> Q[question]
  Q -- cites --> A[article]
  Q -- about --> T[topic]
  Q -- asserts --> C[claim]
  C -- supported_by --> A
  A -- mentions --> T
  T -- related --> T2[topic]
```

## 6. Interactions

| Interaction | Behaviour | Phase |
|---|---|---|
| Pan, zoom, drag node | Standard; dragging pins the node until double-click | 1 |
| Hover node | Highlights the node and its direct neighbours; others dim. Tooltip with label and one fact (e.g. "cited in 4 questions") | 1 |
| Click node | Opens the side panel for that node (below) | 1 |
| Filter by type | Toggle chips: Chats, Questions, Articles, Topics, Claims | 1 |
| Filter by date | Date range picker (last 7 days, 30 days, all, custom) on `first_seen_at` | 1 |
| Filter by chat | Multi-select (all-chats scope only); "Include archived" toggle | 3 |
| Filter by cluster | Click a cluster in the legend to isolate it | 3 |
| Search | Type-ahead over labels; Enter zooms to the best match and opens its panel; non-matches dim | 1 |
| Focus (local graph) | "Focus" in the panel, or Alt-click: shows only the node and neighbours up to depth 1, 2 or 3 (default 1), like Obsidian's local graph | 4 |
| Timeline | Slider over the date range; nodes appear at `first_seen_at`. Play button animates growth (Obsidian "Animate"). Disabled under reduced motion; slider still works | 4 |
| Summary panel | Themes, evolution, open threads, suggested questions (section 8). Hovering a statement highlights the nodes it refers to | 2 |
| List view | Same data as a grouped, keyboard-navigable list (`visualization.md` 7) | 1 |

Side panel per node type (all reads go through existing private endpoints, MU-1):

| Node | Panel content | Primary action |
|---|---|---|
| chat | Title, question count, date range, top topics | "Open chat" |
| question | Question, mode, status, answer summary, sub-questions with coverage, gaps | "Open question" (run detail, FR-11) |
| article | Title, Wikipedia link, the user's cited passages (snapshots, with rev id permalink), questions citing it | "Open on Wikipedia" |
| topic | Label, Wikipedia link if linked, questions, articles mentioning it, related topics | "Focus" |
| claim | Full claim text, support verdict, cited passages | "Open in answer" |

## 7. Generation model

The map has two layers with different costs (details in `data-and-pipeline.md`):

| Layer | Contents | When built | Cost |
|---|---|---|---|
| **Graph** | Nodes, edges, clusters, deterministic cluster names | On every open, from SQL, cached by ETag | No LLM call |
| **Insights** | Summary sections, LLM cluster names, topic backfill and Wikipedia linking | On request ("Generate summary" / "Refresh"), async job with progress | One small-tier LLM call plus a few Wikipedia lookups |

This satisfies FR-16's "on request" for the expensive part while the graph itself is always current.

## 8. Summary content

The summary is structured, short, and every statement points at the questions it is based on (so it can be checked, `evaluation.md` 4).

| Section | Content | Limit |
|---|---|---|
| Overview | One or two sentences: what this user is researching | 2 sentences |
| Themes | Named themes (one per main cluster), each with a one-line description | 3 to 6 |
| How your interests evolved | Ordered by time: shifts, deepening, returns to earlier topics | 2 to 5 bullets |
| Open threads and gaps | Questions answered with gaps, uncovered sub-questions, failed or expired runs, topics asked once and never followed | 2 to 5 bullets |
| Suggested next questions | Concrete questions answerable from English Wikipedia, not duplicates of past questions, each with the chat it belongs in | 3 to 5 |

Each statement carries `refs`: the run ids (and optionally topic ids) it is based on. The UI turns refs into hover highlights. Suggested questions are never auto-submitted: clicking one opens the composer in the target chat with the text prefilled and the user's default mode (FR-18), because every run costs budget (MU-2, D-55).

Tone: neutral and descriptive ("You compared...", "Questions about X ended with gaps"). No judgement about the user, no inferences about the user's personal life, health or beliefs beyond restating topics they asked about (section 10).

## 9. Empty and edge states

| State | What the user sees |
|---|---|
| No runs at all | Illustration-free empty card: "Your research map appears after your first answered question." Button: "Ask a question" |
| Chat with one finished run | Graph with the question, its articles and topics. Summary button disabled with hint "Ask at least 2 questions for a summary" |
| Only failed/cancelled runs | Question nodes only, dashed. Note: "No answers yet, so no sources to show" |
| Runs still in progress | Note above the map with count; map updates when they finish (user stream `run.status_changed`) |
| Insights never generated | Summary panel shows "Generate summary" with a cost-free hint ("takes about 10 seconds") |
| Insights stale | Badge "3 new questions since this summary" with "Refresh" |
| Generation in progress | Step list with progress (collecting, linking topics, clustering, writing, checking) |
| Generation failed | Error with reason and "Try again"; the graph stays usable |
| Daily map quota reached | "You have refreshed summaries 10 times today. Try again after 00:00 UTC." (429) |
| Global daily spend cap hit (D-55, D-67) | Same message as for runs: "paused until 00:00 UTC" (503); graph stays usable because it needs no LLM |
| Map too large | Graph truncated to the most recent questions with a note "Showing the latest 400 questions" (`visualization.md` 6) |
| Archived chat opened directly | Chat-scope map works; banner "This chat is archived" |

## 10. Privacy (MU-1)

- Every query is filtered by the caller's `user_id` through the repository layer; foreign ids return 404 (`multi-user-and-security.md` 5).
- Topics are per user (`topics.user_id`), never shared; the topic-to-Wikipedia cache is per user too (`data-and-pipeline.md` 4.3).
- The insight prompt contains the user's own questions, answer summaries and topic labels. It goes to the same operator-configured LLM providers that already process the user's runs (D-61); no new third party.
- Wikipedia linking sends topic labels (not questions, not user ids) to the Wikimedia API, the same service runs already send search queries to (D-50).
- No sharing, public links or export in v1. Langfuse traces of insight jobs are tagged `user_id` like runs (OBS-3).
- The summary describes research topics only. The prompt forbids inferring personal attributes (health, politics, religion, identity) beyond restating what was asked.
- Retention follows run history (kept indefinitely, `persistence-and-recovery.md` 6). Cached insights are deleted when replaced (only the latest per scope is kept).

## Open questions

1. Should a chat's map show earlier questions from other chats that share its topics (a "see also" ring), or stay strictly inside the chat?
2. Do users want to rename, merge or hide topics by hand? Not in v1; usage data should decide.
3. Should the "articles read but not cited" relation (`run_articles` `added`/`reused`/`retrieved`) appear behind a filter later? It shows effort, but triples the article count.
4. Is a printable or image export wanted for study notes? Out of scope for v1.

## Decisions needed

1. **Are sub-questions (detailed mode, D-48) their own nodes?**
   - (a) No: list them with coverage in the question's side panel.
   - (b) Yes: `subquestion` nodes between question and articles.
   - (c) Only inside the local (focus) graph.
   - **Recommendation: (a).** Up to 3 extra nodes per detailed question add clutter without new connections; their coverage is more useful as text next to the question.
2. **Are archived chats included in the all-chats map?**
   - (a) Excluded by default, with an "Include archived" toggle.
   - (b) Always included.
   - (c) Never included.
   - **Recommendation: (a).** Archiving means "put away", but the research still happened and may connect to current work.
3. **When a topic links to a Wikipedia page the user also cited, how is it drawn?**
   - (a) One merged topic node with a "read" ring and the article's details.
   - (b) Two nodes (topic and article) joined by an `is` edge.
   - **Recommendation: (a).** It removes the most common duplicate and makes the map read as concepts with sources attached.
