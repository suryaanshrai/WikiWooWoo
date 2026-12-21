# ADR-010: Ingestion dedupe with a claim row and lease

Status: Accepted (D-70). Date: 2026-12-21. Requirements: NFR-2, FR-12, FR-20, D-51.

## Context

Two runs can need the same article at once; it must be ingested once and the other run must reuse it without spending budget. Ingestion includes a download, parse and embedding call (2 to 10 s). The design review suggested `pg_advisory_xact_lock(page_id)`.

## Decision

`articles.page_id` is the primary key. A run claims ingestion with `INSERT ... ON CONFLICT (page_id) DO UPDATE ... WHERE status IN ('failed','purged') OR expired OR lease expired RETURNING`, setting `status = 'ingesting'`, `ingest_owner_run` and a 120 s lease refreshed every 30 s. Only the claim owner reserves a fetch unit and downloads. All sections and chunks are written in one transaction that re-checks ownership and flips the article to `ready` with `expires_at = now() + INDEX_TTL`. Other runs wait on `NOTIFY wk_article` (max 60 s) and then reuse for free.

## Consequences

- No transaction or pooled connection is held during the slow part.
- A crashed owner's claim lapses and is re-taken.
- A failed ingestion lets the next run try with its own budget, except for definitive failures (D-34).

## Alternatives

| Option | Why not |
|---|---|
| `pg_advisory_xact_lock(page_id)` around ingestion | Holds a transaction and connection open for seconds per article |
| Session-level advisory lock | Lost or leaked with pooled connections; invisible state |
| No dedupe, last write wins | Wastes budget and violates NFR-2 |

## Open questions

1. Is a 60-second maximum wait for another run's ingestion right, given the Wikipedia limiter can add queueing delay?

## Decisions needed

None. Confirmed by D-70 (option (a), claim row with lease).
