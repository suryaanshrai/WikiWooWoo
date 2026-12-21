# Research map: visualization

Status: draft v0.1 (2026-12-21). Frontend stack and design tokens are owned by `../03-frontend/` (`stack.md`, `screens.md` 8) and `../10-ui-design/` (`components.md` 3.15 for the verified 8-cluster OKLCH palette and claim-node colour decision, `motion.md` 4.11, `accessibility.md` 7). This doc fixes what is specific to the map renderer and layout.

Requirements: FR-16, MU-1. Decisions: D-15 (React + Vite), D-16 (minimal premium, subtle animation), D-57 (node types), D-58 (light + dark, references Linear, Perplexity, Vercel/Geist, Arc/Raycast).

## 1. Renderer recommendation

**Recommendation: Sigma.js + graphology**, used from React through a thin wrapper component (Decisions needed 1).

Sigma.js renders graphs with WebGL, is built on graphology (which supplies layouts, metrics and community detection as a standard library), is framework-agnostic and MIT-licensed; the current release is v4.1.2 ([sigmajs.org](https://www.sigmajs.org/), fetched 2026-12-21). Graphology gives us, for free, the pieces the map needs in the browser: neighbourhood and BFS utilities for the local graph, filtering by attributes, and a ForceAtlas2 layout that can run in a web worker (graphology-layout-forceatlas2; re-check at implementation). A React binding exists (`@react-sigma/core`; re-check at implementation which version supports sigma v4); if it lags, a 50-line wrapper around `new Sigma(graph, container)` in a `useEffect` is enough.

| Option | Rendering | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|
| **Sigma.js + graphology** | WebGL | Headroom to several thousand nodes; graph model separate from renderer; node/edge reducers make filters, hover and focus cheap restyles instead of graph rebuilds; layouts in a worker | Custom node shapes need custom WebGL programs; physics is a separate layout step, not a live simulation | **Recommended** |
| react-force-graph (2D) | Canvas (2D); 3D/VR/AR variants use ThreeJS/WebGL | Closest to Obsidian's live, wobbly physics (d3-force-3d); `nodeAutoColorBy`, `nodeCanvasObject` for custom drawing, `cooldownTicks` / `cooldownTime` to freeze layout; MIT ([GitHub](https://github.com/vasturiano/react-force-graph)) | Canvas 2D slows as nodes and labels grow; no published benchmarks; graph data and view state are coupled | Good fallback for a quick MVP |
| Cytoscape.js | Canvas; WebGL renderer in preview since 3.31 | Rich styling and many layouts; WebGL preview took a 1,200-node / 16,000-edge network from about 20 to over 100 FPS ([Cytoscape blog, 2025](https://blog.js.cytoscape.org/2025/01/13/webgl-preview/)) | WebGL renderer is provisional with limited edge styles; heavier API | Viable, not needed |
| React Flow (xyflow) | DOM / SVG nodes | Excellent for editable node-based diagrams | Every node is a DOM element; not built for force layouts of hundreds to thousands of nodes | Rejected for the graph; fine for nothing here |

Informal tests put SVG at about 2k nodes, Canvas at about 5k and WebGL at about 10k before interaction degrades ([dev.to comparison](https://dev.to/timlrx/a-comparison-of-javascript-graph-network-visualisation-libraries-34a8); one author, old hardware). Our worst case (section 6) is about 3k nodes, which is comfortable for WebGL and marginal for Canvas with labels.

## 2. Layout and forces

| Setting | Value | Why |
|---|---|---|
| Algorithm | ForceAtlas2 in a web worker, `barnesHutOptimize` on above 500 nodes, `linLogMode` on (tighter clusters), gravity low | Standard for community-structured graphs; worker keeps the UI responsive |
| Initial positions | Seeded from cluster: each cluster gets an angle on a circle, nodes start near it with jitter; seed = hash of node id | Stable, repeatable first frame; clusters separate quickly |
| Run time | Until movement settles or 2.5 s, then stop | Obsidian-like settle, then a still, calm canvas (no perpetual drift) |
| Persisted positions | Saved per (user, scope) in `localStorage`, keyed by node id | Reopening shows the same picture; new nodes settle around fixed old ones |
| Drag | Dragged node is pinned; short local re-layout (0.5 s) of its neighbours | Feels physical without reshuffling everything |
| Edge weights | Used as attraction weights (`cites` count, `related` weight) | Heavier links pull closer |

No user-facing force sliders in v1 (Obsidian exposes center, repel, link force and link distance; we pick good defaults instead). A hidden "Re-layout" action resets positions.

## 3. Node and edge styling

Type is shown by **shape cue + size + colour treatment**, never colour alone (WCAG 1.4.1). Cluster colour is the fill; type is the outline and glyph.

| Type | Base size | Fill | Outline / glyph | Label |
|---|---|---|---|---|
| chat | 14 px | Neutral surface | Thick neutral ring, chat glyph | Always shown |
| question | 8 px | Cluster colour | None; failed/cancelled = dashed ring, hollow fill | Shown on zoom / hover (truncated 40 chars) |
| topic | 6 to 18 px by question count | Cluster colour | None; merged-with-article = thin "read" ring | Shown above text-fade threshold, larger topics first |
| article | 5 to 12 px by times cited | Neutral (muted) | Small "W" glyph or square marker | On hover / zoom |
| claim | 4 px | Muted cluster tint | Diamond marker | On hover only |

Edges: 1 px, 25 to 35 % opacity of the foreground colour; `related` edges dotted; weight adds up to 1.5 px. Arrows off. On hover/focus, connected edges go to 80 % opacity and take the cluster colour.

Text fade threshold as in Obsidian: labels appear progressively as the camera zooms in, ordered by node size, so the overview never turns into a wall of text. Sigma's label density and threshold settings handle this (re-check exact setting names at implementation).

## 4. Cluster colours

- Up to 8 categorical colours for the largest clusters, ordered by size; smaller clusters and singletons are neutral grey. 8 is the practical limit for distinguishable categorical hues.
- One palette per theme (light and dark, D-58), chosen in `10-ui-design/` for adequate contrast against the canvas background (target 3:1 for graphical objects, WCAG 1.4.11) and checked for common colour-vision deficiencies. Placeholder until then: desaturated hues in the spirit of Linear/Geist, never neon.
- Colour assignment is stable: cluster key (hash of member topic ids, `data-and-pipeline.md` 4.5) maps to the palette slot previously used for the most overlapping old cluster, so refreshing does not repaint everything.
- The legend lists clusters with their names (LLM names when insights are fresh, otherwise top topic) and acts as a filter.

## 5. Interaction states

Implemented as Sigma node/edge reducers over one graphology graph, so state changes are restyles, not rebuilds:

| State | Effect |
|---|---|
| Hover | Node + neighbours at full opacity, everything else at 15 %; tooltip after 150 ms |
| Selected | Ring in accent colour; side panel open; camera eases to node if it is off-screen |
| Focus (local graph) | Non-neighbours beyond depth N hidden; layout re-runs for the visible subgraph only |
| Filtered out | Hidden (type, date, chat, cluster filters) |
| Search match | Matches full opacity, others 25 %; Enter animates camera to best match |
| Timeline | Nodes with `first_seen_at` after the slider value hidden; during play, nodes fade in |
| Claims (all-chats default) | Hidden until a node is focused or the Claims chip is on (Decisions needed 2) |

## 6. Performance limits and level of detail

Size estimate for a heavy user: 400 runs in 40 chats, about 3 cited articles, 4 topics and 4 key claims per run, with reuse across runs:

| Node type | Count (estimate) |
|---|---|
| chats | 40 |
| questions | 400 |
| articles (unique) | about 700 |
| topics (unique after merge) | about 500 |
| claims | about 1,600 |
| **Total** | about 3,200 nodes, about 9,000 edges |

Level-of-detail rules:

| Rule | Value |
|---|---|
| Runs in a map | `MAP_MAX_RUNS` = 400 newest; note "Showing the latest 400 questions" with a date filter to see older ones |
| Default all-chats view | Claims hidden: about 1,600 visible nodes |
| Labels | Text-fade threshold by zoom and node size; at most about 60 labels on screen at overview zoom |
| Edges | `related` limited to top 5 per topic; edges hidden while panning/zooming if frame time exceeds 20 ms (re-check sigma setting names) |
| Layout | Worker; stops after settle; positions cached so reopening skips most layout time |
| Payload | Graph JSON gzip, about 150 to 300 KB at the cap (estimate); ETag 304 on reopen |
| Mobile and low-power | List view by default below 768 px width; graph available behind a button |

Performance budget (re-check at implementation on a mid-range laptop): first frame under 500 ms after data arrives; settle under 2.5 s; hover response under 50 ms; 60 FPS pan/zoom at 1,600 visible nodes.

## 7. Accessibility and the list view

The canvas is not accessible by itself, so the map always has an equivalent **List view** (toggle "Graph | List", remembered per user), and the summary panel is plain, semantic HTML.

List view structure (same data, same filters):

- Grouped by cluster (heading with name and colour swatch), then by topic.
- Under each topic: questions (link to run detail), then articles (link to Wikipedia, count of citations).
- A flat sortable table alternative: columns Type, Label, Chat, First seen, Connections.
- Keyboard: arrow keys move through items, Enter opens, `/` focuses search. Selecting an item in List view and switching to Graph view keeps the selection and focuses that node.

Graph view accessibility:

- Canvas has `role="img"` with an `aria-label` summarising counts ("Research map: 3 clusters, 42 topics, 18 questions"), and a visible "View as list" link before it in tab order.
- All controls (filters, search, timeline, depth) are standard focusable controls with labels.
- Selection made by keyboard (search, list) opens the side panel, which is a labelled region with focus moved into it.
- Contrast and non-colour cues as in sections 3 and 4.
- `prefers-reduced-motion`: no layout animation (layout runs hidden in the worker and the settled result appears with a 120 ms opacity fade), no camera easing (instant jumps), timeline Play disabled.

## 8. Motion

Consistent with D-16 (subtle animation everywhere, minimal premium) and references Linear / Vercel Geist / Raycast: short, calm, purposeful. Values are proposals to align with `10-ui-design/` tokens.

| Moment | Motion | Duration and easing |
|---|---|---|
| Open map | Canvas fades in; nodes settle from cluster seeds (layout itself is the animation) | 200 ms fade; settle up to 2.5 s, then still |
| Hover | Dim others, brighten neighbours | 150 ms ease-out |
| Select / focus | Camera eases to node; panel slides in from right | 300 ms ease-out; panel 200 ms |
| Filter change | Hidden nodes fade out, remaining ones stay put | 150 ms |
| Timeline play | Nodes fade and scale in (0.8 to 1.0) in `first_seen_at` order | about 6 s for the whole history; 120 ms per node |
| Insights ready | Summary sections fade up one after another; referenced nodes pulse once | 60 ms stagger; single 600 ms pulse |
| Generation progress | Step list with a thin progress bar; no spinners on the canvas | |

No perpetual motion, no bouncing, no particle effects. The graph is still unless the user acts.

## 9. Layout of the map screen

```mermaid
flowchart LR
  subgraph Screen["Research map screen"]
    direction LR
    subgraph Left["Toolbar (top)"]
      SC["Scope: this chat / all chats"]
      F["Filter chips: types, date, chats, include archived"]
      S["Search"]
      V["Graph | List"]
    end
    G["Canvas (graph) or List"]
    P["Right panel: Summary (default) or node details"]
    T["Timeline slider + play (bottom)"]
  end
```

Entry points: a "Map" button in each chat header (chat scope) and a "Research map" item in the main navigation (all chats).

## Open questions

1. Does Sigma's built-in label rendering look premium enough with the chosen UI font, or is a custom label renderer needed? Prototype early.
2. Should positions be stored server-side so maps look the same across devices? `localStorage` is enough for v1.
3. Is a 3D view ever worth it? No for v1: it hurts readability and accessibility.
4. How should very long question labels be shortened: truncation, or a short LLM title per run? The writer could emit a 6-word title at no extra call.

## Decisions needed

1. **Which graph renderer?**
   - (a) Sigma.js + graphology (WebGL).
   - (b) react-force-graph 2D (Canvas, d3-force).
   - (c) Cytoscape.js (Canvas, WebGL preview).
   - **Recommendation: (a).** WebGL headroom for the about 3k-node worst case, reducers for cheap filter/hover/focus, and graphology utilities for the local graph; (b) is the fallback if the team wants the fastest MVP.
2. **Are claim nodes shown by default in the all-chats map?**
   - (a) Hidden until a node is focused or the Claims filter is on.
   - (b) Always shown.
   - **Recommendation: (a).** Claims are about half of all nodes and add detail, not structure; they stay on by default in chat scope.
