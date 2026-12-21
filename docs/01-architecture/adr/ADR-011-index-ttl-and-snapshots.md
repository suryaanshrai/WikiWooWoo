# ADR-011: 7-day index TTL with evidence and citation snapshots

Status: Accepted (D-51, D-52; overrides D-23, limits D-43). Date: 2026-12-21. Requirements: FR-4, FR-11, FR-12, FR-16, FR-20.

## Context

The user wants indexed content older than 7 days never used and purged by a background job (D-51). Past answers and the research map must stay intact (D-52). Runs in flight may have retrieved chunks that the purge or a re-ingestion could delete.

## Decision

- `articles.expires_at = ingested_at + INDEX_TTL` (7 days), copied to `chunks.expires_at`. Reuse and retrieval require `expires_at > now()`, so expired content is unusable before the purge runs. Reuse does not extend expiry (proposal).
- The maintenance leader purges nightly and at startup, in batches with `FOR UPDATE SKIP LOCKED`: deletes chunks, sections and raw HTML, keeps a slim article row (`status = 'purged'`), and skips articles linked to non-terminal runs.
- Every passage shown to an LLM is snapshotted into `run_evidence` at retrieval time; the writer cites short labels; citations copy passage text, title, URL with anchor and `rev_id` at answer time (D-52). `run_articles`, `citations`, `run_evidence` have no FKs to the collection.

## Consequences

- In-flight runs, history and the research map are immune to purge, re-ingestion and collection reset.
- Collection size is bounded to roughly one week of distinct articles; backups shrink.
- Less reuse than D-23, so more fetches and more Wikipedia load (`../concurrency-and-budgets.md` 7.2).
- Storage of snapshot text grows with history (open question in `../persistence-and-recovery.md`).

## Alternatives

| Option | Why not |
|---|---|
| Never purge cited chunks | Contradicts D-51 |
| Snapshot only at finalize | Purge or re-ingestion during a run could break validation |
| Purge without retrieval filter | Expired content used until the nightly job runs |

## Open questions

1. Keep `run_evidence` text forever, or prune it to cited passages after 30 days?

## Decisions needed

None open. Resolved by D-70: reuse does not extend expiry; snapshots at retrieval and at answer; single-article purge CLI; collection excluded from logical backups.
