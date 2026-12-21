# Proposed design (user's Excalidraw diagram), transcribed

Source: `C:\Users\USER\Desktop\Untitled-2025-10-14-1445.excalidraw`. Deleted elements omitted. Text kept as written (typos included) so nothing is lost.

## Flow

```mermaid
flowchart LR
  REQ[Request] --> DGA
  subgraph G["Gather the data / Indexing and pre indexing"]
    DGA[DATA GATHERING AGENT] --> QUT[QUERY USER TOOL]
    DGA --> WAT[Wikipedia API tool]
    DGA -- "State update to indexing" --> IDX[DATA INDEXING IN VECTOR STORE]
    IDX --> VS[(Vector store)]
  end
  subgraph R["RETRIEVAL AGENT / REASONING"]
    QA[QUERY ANALYSER] --> QUT
    QA --> OUT((OUTPUT: grouped queries))
    OUT --> RA[RETRIEVAL AGENT]
    RA --> VS
    RA -- "Response to each query group with citations" --> SUM[SUMMARIZER]
    SUM --> J[JUDGE]
    J -- "Send QUERY to make changes to the response state again" --> QA
    J -- RESPONSE --> RESP[Response]
  end
  SM[STATE MANAGEMENT] -- "Notify user on state changes" --> NS[NOTIFICATION SERVICE]
```

## Components (verbatim text)

**DATA GATHERING AGENT**
- Interacts with the Wikipedia api
- Clarification from user
- planning and grounding the fetched data
- Analysis of overviews of the retrived article before indexing so that irrelevant articcles are filtered early

**QUERY USER TOOL**: Ask clarifications, give choices to the user amongts a list of filtered article.

**Wikipedia API tool**: Check for existing in (collection). For interacting with the wikipedia api.

**DATA INDEXING IN VECTOR STORE**
- Stores relevant metadata along with the chunk
- Chunking and indexing of the data: chunk based on sections (headers) of the page first, then for chunks > 512, we split it again, maintaing overlaps of ~50 characters.
- metadata rich: URL, article title, next_chunk, prev_chunk, section (as to which section of the article), question (question-id) etc.

**QUERY ANALYSER**
- Analyses a user query, and breaks it downs into a structured, series/sections of questions, for vague questions.
- Can interact with the user for gathering more information/clarifications
- Skips already structured questions or single line straight forward questions

**OUTPUT** (of Query Analyser)
- Condensed list of grouped queries to answer multiple dimensions of a question, composite questions, etc.
- Each group of queries focus on one aspect of the question.
- Possibly list of just one question.

```json
{ "group1": ["query1", "query2", "..."],
  "group2": ["query1"] }
```

**RETRIEVAL AGENT**: Retrieves relevant chunks using semantic scores on each query on each group. LLM based re-ranking, preferably on a lower tiered model like flash lite or haiku.

**SUMMARIZER**: Summarizes the list of each query group into paragraphs, and generates one final response based on the retrieved chunks and their analyses, along with an overall summary and structure.

Response shape:

```json
{ "group1": { "query": { "retrived_chunk": "...", "chunk_id": "...", "annotation_id": "..." } },
  "group2": ["query1"],
  "summary": "USER SEES [[annotation]]" }
```

**JUDGE**
- Evaluates responses based on groundedness, citations, relevance and gaps in the response
- More queries to help build a relevant response and check for groundedness
- Loops twice before answering if response's groundedness is not established; otherwise responds with the generated response, with warnings about unverified data

**STATE MANAGEMENT**
- Manages state of each request (UUID)
- Possible states: Gathering data, Indexing, Retrieving, verifying response, etc.

**NOTIFICATION SERVICE**: notified on state changes.

## Initial audit (main session; expanded in `../04-design-review/`)

Gaps against the problem statement:

| # | Req | Gap |
|---|---|---|
| 1 | FR-1, NFR-2 | No idempotency on request ID; duplicate submissions not handled. |
| 2 | FR-5 | No browser view or event stream for searches, articles added, final answer/error. |
| 3 | FR-6 | Notification is "on state changes", not end-of-run delivery with status, retry, and result kept on failure. |
| 4 | NFR-1 | No queue or run limits. |
| 5 | NFR-2 | Overlapping ingestion of the same article by two runs not handled (dedupe by page id + revision, per-article lock). |
| 6 | NFR-3 | 3 searches + 3 fetches per run not enforced; judge loops and clarification can spend more. Needs one shared per-run counter. |
| 7 | NFR-4 | Failed fetch has no visible outcome or fallback. |
| 8 | FR-3 | Judge loops to Query Analyser, not Data Gathering, so "fetch another article" has no path. |

Risks:
- 6+ LLM stages per run: latency and cost. Compare with one tool-using agent loop plus a judge.
- "512" unit unspecified (tokens or characters); 50-character overlap is small.
- `question-id` on chunks is wrong for a shared, persistent collection. Use a run-to-article link table.
- No crash recovery or checkpointing described.
- Citation `[[annotation]]` must resolve chunk -> article title + URL; needs a validator.
- Prompt injection inside Wikipedia text reaching the agent.
- Multi-user isolation: collection shared, runs private.
- Pre-index "overview" filtering is good (saves fetch budget) but needs the overview to come from search results, not from a fetch.
