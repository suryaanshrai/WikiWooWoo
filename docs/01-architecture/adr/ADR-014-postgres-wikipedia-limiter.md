# ADR-014: Postgres-backed shared Wikipedia limiter

Status: Accepted (D-40, D-50, D-63). Date: 2026-12-21. Requirements: REL-3, NFR-4, FR-5.

## Context

Wikimedia asks clients to keep at most 3 concurrent requests and limits compliant unauthenticated clients to 200 requests per minute ([Rate limits](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits)). With up to 50 active runs across several worker processes, the limit must be shared service-wide.

## Decision

- `wiki_permits`: 3 rows acting as a semaphore, taken with `FOR UPDATE SKIP LOCKED` and a 60 s lease.
- `wiki_limiter`: one-row token bucket (capacity 10, refill 150/min), debited by one conditional `UPDATE`; `blocked_until` set service-wide from `Retry-After` on 429/503.
- Waiters back off with jitter and listen on `wk_wiki`; after 2 s the run shows "Waiting for Wikipedia". Long waiters retry more often to approximate oldest-first.
- Every HTTP attempt, retries included, takes a token.
- Tavily fallback (D-63): a **search** that waits longer than `TAVILY_FALLBACK_WAIT_SECONDS` (default 5 s) goes to Tavily with `include_domains = ["en.wikipedia.org"]` instead. Fetches and lookups always use Wikimedia through the limiter.

## Consequences

- Compliance holds regardless of worker count.
- At the target cap of 50, the limiter is the throughput bottleneck unless reuse is high or limits are raised (`../concurrency-and-budgets.md` 7.2). D-63 accepts this; the Tavily fallback takes searches off the limiter at peak, fetches still wait.
- Tavily sees agent search queries at peak (privacy note in `../multi-user-and-security.md`, T21) and needs an API key and credit budget.
- A few queries per Wikipedia request; negligible at 2.5 requests/s.

## Alternatives

| Option | Why not |
|---|---|
| In-process limiter in one worker | Breaks with more than one worker |
| Dedicated gateway process | Extra hop and single point of failure |
| Redis limiter | New infra (ADR-002) |
| Tavily for fetches too | Article text must come from Wikimedia with revision ids (FR-12); D-63 limits the fallback to search |

## Open questions

1. Is Wikimedia's 200/min limit counted per User-Agent or per IP for unauthenticated clients?

## Decisions needed

See `../concurrency-and-budgets.md` Decisions needed 1 (how Tavily results become candidates).
