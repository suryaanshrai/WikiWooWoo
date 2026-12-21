# ADR-004: Postgres run queue with serialized admission

Status: Accepted (D-70). Date: 2026-12-21. Requirements: NFR-1, REL-2, D-07, D-40, D-55.

## Context

Runs must queue with per-user cap 2, a configurable global cap (10 at launch, target 50) and a global daily spend gate, with FIFO fairness among eligible runs and visible positions. Workers can be more than one process. The run state already lives in Postgres.

## Decision

The `runs` table is the queue. Each admission is one transaction that takes `pg_advisory_xact_lock(ADMISSION)`, checks service flags and counts, picks the oldest `queued` run whose user has fewer than 2 running runs (`ORDER BY queue_ts, id ... FOR UPDATE SKIP LOCKED`), and sets it `running` with a lease. Workers wake on `NOTIFY wk_queue`, on local slot release, and every 2 s. Slots are not a table: a slot is held exactly while `status = 'running'`. `FOR UPDATE SKIP LOCKED` without a mutex is used for other job tables (outbox, purge).

## Consequences

- Caps hold under any number of workers, because the count and the update are serialized.
- Throughput is bounded by admission latency (milliseconds), which is far above our rate.
- Crash recovery is a lease query; resumed runs keep `queue_ts` and go first.
- Queue position is computed on read (window function), not stored.

## Alternatives

| Option | Why not |
|---|---|
| Plain `SKIP LOCKED` queue | Cannot enforce global or per-user counts across workers ([Postgres SELECT](https://www.postgresql.org/docs/current/sql-select.html)) |
| Slot table with N rows | Handles the global cap, but the per-user cap still races |
| Celery/arq + Redis | Second source of truth; caps still need Postgres |

## Open questions

1. Should long-waiting queued runs ever time out (`../concurrency-and-budgets.md` open question 3)?

## Decisions needed

None. Confirmed by D-70 (option (a), Postgres queue with serialized admission).
