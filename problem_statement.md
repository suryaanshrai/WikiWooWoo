# Live Research Agent

## Problem Statement

Build an assistant that takes a research question, decides which English Wikipedia articles to read, saves their content for retrieval, and answers with citations. The app starts with an empty article collection.

---

## Requirements

### Functional Requirements (FRs)

1. **Accept research questions:** An external sender submits a question with a unique request ID.
2. **Discover and ingest articles from the web:** The assistant chooses what to search for and which articles to read. The app fetches those articles, extracts readable text, and stores searchable passages with the article title and source URL.
3. **Adapt the investigation to what it finds:** The assistant can retrieve passages from its collection, decide whether it has enough evidence, and look for another article if needed.
4. **Answer with evidence:** The assistant links to the articles that support its material claims and identifies any gaps.
5. **Show live research progress:** A browser view shows the run status, searches, articles added, and final answer or error.
6. **Notify an external receiver when a run finishes:** The app shows whether the notification was delivered or is awaiting another attempt. Notification failure leaves the research result available.

### Non-Functional Requirements (NFRs)

1. **Stay responsive under load:** At most two research runs may be active at once.
2. **Handle concurrency and duplicates:** Handle repeated submissions and overlapping ingestion.
3. **Bound the research:** Each run may perform up to three Wikipedia searches and fetch up to three articles.
4. **Handle source failures:** A failed fetch has a visible outcome, and the run can still use other available evidence.  
