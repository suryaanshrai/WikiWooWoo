# Outline of 08-langgraph/ (generated; do not edit)

Read slices with offset = L-number.

## `adoption-plan.md` (282 lines)
- L7 1. Summary
- L19 2. Use / skip / maybe
- L60 3. Graph design
  - L62 3.1 Nodes
  - L79 3.2 Graph
  - L100 3.3 State schema (illustrative)
  - L123 3.4 Wiring (illustrative)
- L136 4. Budget enforcement (NFR-3)
- L160 5. Interrupts, slots and expiry (FR-7, NFR-1, FR-14)
- L187 6. Retrieval and ingestion
- L199 7. Streaming to the browser (FR-5, FR-9, FR-11)
- L206 8. Models and provider handling (FR-15, REL-3)
- L222 9. Runtime and hosting choice
- L232 10. Checkpointer operations
- L241 11. Observability (OBS-1..3, D-72)
- L247 12. Packages
- L268 Open questions
- L276 Decisions needed

## `features.md` (237 lines)
- L7 0. Versions checked (2026-12-21)
- L26 1. Persistence: checkpointers and threads
  - L28 1.1 `AsyncPostgresSaver` (and `PostgresSaver`)
  - L42 1.2 Durability modes
  - L48 1.3 Resume after crash or deploy
  - L55 1.4 Graph changes vs in-flight threads
- L60 2. Interrupts (human in the loop)
- L72 3. Streaming
- L82 4. Models: provider abstraction, tool calling, structured output
  - L84 4.1 `init_chat_model`
  - L94 4.2 Tool calling
  - L100 4.3 Structured output
  - L107 4.4 Fallbacks and retries at the model level
- L113 5. Graph-level reliability controls
- L130 6. Agent construction options
  - L132 6.1 `create_agent` + middleware (LangChain 1.x)
  - L140 6.2 Custom `StateGraph`
  - L145 6.3 `Send` (map-reduce)
  - L151 6.4 Subgraphs
  - L155 6.5 Functional API (`@entrypoint`, `@task`)
- L159 7. Retrieval building blocks
  - L161 7.1 Vector store: `langchain-postgres`
  - L173 7.2 Text splitters (`langchain-text-splitters` 1.2.0)
  - L180 7.3 Embeddings
- L186 8. LangGraph deployment products vs self-hosted library
- L197 9. Store / long-term memory
- L202 10. Observability
- L214 11. Frontend pieces
- L225 Open questions
- L232 Decisions needed

## `pitfalls.md` (149 lines)
- L7 1. Version churn and breaking changes
- L20 2. Async pitfalls (general)
- L31 3. Postgres checkpointer: connections, pools, setup
- L47 4. Serialization and state size
- L57 5. Retries, timeouts and side effects
- L72 6. Interrupts, checkpoints and graph evolution
- L88 7. Provider tool-calling and structured-output quirks
- L106 8. Streaming
- L116 9. Vector store and chunking
- L128 10. Platform and licensing traps
- L137 Open questions
- L144 Decisions needed

