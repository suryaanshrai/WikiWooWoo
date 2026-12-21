# Deployment topology

Status: draft v0.1 (2026-12-21). Owner: wave 3, deployment and operations.

Requirements: OPS-1, OPS-2, OPS-3, OBS-1, OBS-3, REL-2, SEC-4, NFR-1. Decisions: D-04, D-05, D-36, D-37, D-40, D-44, D-56, D-62, D-64, D-70, D-71, D-72, D-73, D-74, D-78. Architecture inputs: `../01-architecture/overview.md` sections 3 and 5, `concurrency-and-budgets.md` section 9, ADR-008, ADR-009.

Companion docs in this folder:

| Doc | Covers |
|---|---|
| `topology.md` (this) | Hosts, containers, networks, ports, volumes, sizing, what lives on the existing Postgres |
| `compose-and-config.md` | Compose file, healthchecks, limits, secrets, image build, migrations, deploys, drain and resume |
| `reverse-proxy.md` | nginx, Caddy and Traefik snippets, TLS, streaming, headers, CSP, startup stream self-test |
| `database-ops.md` | Preparing the existing Postgres, roles, connections, tuning, backups and restore drills, retention |
| `observability-and-alerts.md` | Langfuse, logs, metrics, health, uptime checks, alerts, runbook |
| `rollout-checklist.md` | Day-one launch checklist and rollback plan |

## 1. Summary

One Linux VPS (the user's existing **2 vCPU / 8 GB RAM** box, shared with an existing site and Postgres, D-56, D-71) runs the app. The user's existing reverse proxy terminates TLS for a subdomain (for example `research.example.com`) and forwards to the **api** container on a loopback port. The **worker** has no inbound port. Both talk to the **existing Postgres** on the same host, in a dedicated database `wikiwoowoo` with pgvector (D-04, D-44). Tracing goes asynchronously to **Langfuse Cloud (free tier)** with user emails and tokens redacted before export (D-72, overriding D-37 self-hosting; ADR-008). No Prometheus or Grafana run on the VPS; the maintenance leader evaluates alerts in Postgres and sends via `OPS_WEBHOOK_URL` / email (D-73). Email leaves through an external SMTP provider. No Redis, no ClickHouse, no MinIO, no broker, no PgBouncer (ADR-002, ADR-004, D-44, D-72).

## 2. Deployment diagram

```mermaid
flowchart TB
  subgraph Internet
    B["Browsers<br/>(SPA, fetch-based SSE)"]
    X["External senders<br/>(personal tokens)"]
    OP["Operator laptop<br/>(SSH)"]
    UP["External uptime checker"]
    HC["Heartbeat service<br/>(dead man's switch)"]
  end

  subgraph VPS["Linux VPS (2 vCPU / 8 GB RAM, shared with existing site, D-56, D-71)"]
    RP["Existing reverse proxy<br/>:80 / :443, TLS, HTTP/2<br/>research.example.com"]
    subgraph WK["Compose project: wikiwoowoo"]
      API["api<br/>uvicorn FastAPI + SPA static<br/>127.0.0.1:8080"]
      WRK["worker<br/>LangGraph runner, ingestion,<br/>notifier, maintenance leader"]
      MIG["migrate (one-shot)"]
      CLI["cli (one-shot)"]
    end
    PG[("Existing Postgres 16+<br/>db wikiwoowoo<br/>pgvector, citext")]
    CRON["host cron<br/>backup, disk check"]
  end

  subgraph External["External services"]
    WP["en.wikipedia.org"]
    TV["Tavily (fallback search)"]
    LLM["Anthropic, Google, OpenAI"]
    LF["Langfuse Cloud<br/>(free tier, D-72; PII redacted)"]
    CF["Cloudflare Turnstile<br/>(siteverify, D-76)"]
    SMTP["SMTP provider"]
    OFF[("Offsite backup<br/>S3-compatible")]
  end

  B -- HTTPS --> RP
  X -- HTTPS --> RP
  UP -- "GET /readyz" --> RP
  RP -- "HTTP/1.1, no buffering" --> API
  OP -- "SSH (ops CLI)" --> VPS
  OP -- "HTTPS (browser)" --> LF
  API <--> PG
  API -- "verify captcha" --> CF
  WRK <--> PG
  MIG --> PG
  CLI --> PG
  WRK -- "traces (SDK batches, redacted)" --> LF
  WRK --> WP
  WRK --> TV
  WRK --> LLM
  WRK --> SMTP
  WRK -- "leader heartbeat" --> HC
  CRON -- "pg_dump, restic" --> OFF
  CRON -- "ping" --> HC
```

## 3. Containers and processes

| Container | Image | Count (cap 10 / cap 50) | Inbound | Purpose | Requirements |
|---|---|---|---|---|---|
| `api` | `wikiwoowoo` app image | 1 / 2 | `127.0.0.1:8080` (from proxy only) | REST, SSE, event hub, SPA static files, stream self-test endpoint | FR-1, FR-5, FR-9, SEC-1, OPS-3 |
| `worker` | same image | 1 / 2 to 3 | none | Admission, LangGraph runs, ingestion, Wikipedia limiter client, outbox, elected maintenance leader (purge, retention, expiry, alerts) | NFR-1..4, REL-2, REL-4, REL-5, FR-20, FR-21 |
| `migrate` | same image | one-shot per deploy | none | `alembic upgrade head`, then LangGraph `PostgresSaver.setup()` | OPS-1, D-45 |
| `cli` | same image | one-shot | none | Operator commands: reset, article purge, drain, users, spend cap, self-test | FR-13, D-26, D-70 |

The SPA is a static build baked into the app image and served by `api` from the same origin (`overview.md` section 3). A separate static-file container adds nothing: the files are small, hashed and cacheable.

No Langfuse, ClickHouse, Redis, MinIO, Prometheus, or Grafana containers run on the VPS (D-71, D-72, D-73).

## 4. What runs where

| Thing | Existing Postgres (host) | Containers / External | Notes |
|---|---|---|---|
| App schema: users, chats, runs, events, ledger, outbox, limiter, flags | Yes, database `wikiwoowoo` | | D-04 |
| Shared collection: articles, sections, chunks + `halfvec(1536)` column, HNSW + GIN indexes | Yes | | D-04, D-62, D-78 |
| LangGraph checkpoint tables | Yes | | D-45, created by `migrate` |
| Traces and observations | No | External: **Langfuse Cloud (free tier)** | D-72 (overrides D-37); user emails & tokens redacted before export (SEC-4) |
| App logs | | Docker `local` log driver files | `observability-and-alerts.md` 3 |
| Alerts | Evaluated in Postgres by maintenance leader | External: `OPS_WEBHOOK_URL` + SMTP email | D-73 (no Prometheus/Grafana on VPS) |
| Backups | Source | Host cron + offsite object storage (`restic`) | `database-ops.md` 5, D-78 |
| Dev, tests, evals | | `pgvector/pgvector:pg<same major>` + Mailpit, on the developer machine | D-05 |

## 5. Networks and ports

| Network | Members | Why |
|---|---|---|
| `wk_app` (bridge, fixed subnet `172.30.0.0/24`) | api, worker, migrate, cli | Fixed subnet so Postgres `pg_hba.conf` and the trusted-proxy setting stay stable across re-creates |
| `proxy` (external, only if the reverse proxy runs in Docker) | api, proxy container | Traefik or Caddy in Docker reach `api:8080` by name; then drop the published port |

| Port | Bound to | Reached by |
|---|---|---|
| 443, 80 | public | Browsers, ACME (existing proxy) |
| 8080 | `127.0.0.1` | Host-installed reverse proxy |
| 5432 | host Postgres, listening on the Docker bridge gateway (and localhost) | Containers on `wk_app`; never public |
| 22 | public, keys only | Operator |

Docker writes its own iptables rules, so a host firewall such as `ufw` does not block ports Docker publishes on all interfaces. Publishing only on `127.0.0.1` avoids that trap (re-check Docker's "Packet filtering and firewalls" page at install: <https://docs.docker.com/engine/network/packet-filtering-firewalls/>).

Postgres location decides the connection string:

| Postgres runs as | `DATABASE_URL` host | Server-side change |
|---|---|---|
| Host package (apt) | `host.docker.internal` via `extra_hosts: ["host.docker.internal:host-gateway"]` | `listen_addresses` includes the bridge gateway IP; `pg_hba.conf` allows `172.30.0.0/24` with `scram-sha-256` |
| Container in another Compose project | That container's service name | Join its network as external; no published 5432 |
| Managed service elsewhere | Provider host, TLS required | Allow the VPS IP; latency adds to every checkpoint write |

## 6. Volumes and disk

| Volume / path | Owner | Contents | Backed up |
|---|---|---|---|
| Postgres data dir (existing) | host Postgres | `wikiwoowoo` database | Yes, logical dump with D-70 exclusions (`database-ops.md`) |
| `/opt/wikiwoowoo/` | root, mode 750 | `compose.yaml`, `config/app.env`, `secrets/` (0400), `deploy.sh`, `.last_version` | `secrets/` in the operator's password manager, not in object storage |
| `/var/lib/docker/containers` | Docker | Container logs (`local` driver, rotated) | No |
| `/var/backups/wikiwoowoo` | root | Last 2 local dumps before upload | Offsite copy is the backup |

The app containers are stateless and run with read-only root filesystems (`compose-and-config.md`). No local Langfuse volumes exist (D-72).

## 7. Resource sizing

### 7.1 Assumptions

- **Production VPS (D-71):** the user's existing **2 vCPU / 8 GB RAM** box, shared with the existing site and Postgres. Nothing heavy runs on the box: tracing is on Langfuse Cloud (D-72) and Prometheus/Grafana do not run on the VPS (D-73).
- Global cap **10 at launch** (D-40, D-74); raising above 10 requires passing the M6 load test on the real box plus provider tier capacity (D-74). Per-user cap 2 (D-07).
- A run is mostly I/O bound waiting on Wikipedia, LLM, and embedding APIs; short CPU spikes come from Parsoid HTML parsing (up to ~2.7 MB per page) and HNSW inserts.
- Collection size follows the 7-day TTL (D-51): roughly one week of distinct articles. With `halfvec(1536)` (D-78), a chunk costs ~3.1 KB of vector plus ~1.6 KB of text plus HNSW overhead (~1.15 GB HNSW at 150k chunks; ~0.3 MB per 30-chunk article with indexes, `persistence-and-recovery.md` 8).
- All numbers below are estimates to be verified by the M4/M6 load tests in `05-performance/`.

### 7.2 Per-component budget

| Component | Cap 10 (launch, 2 vCPU / 8 GB VPS, D-71) | Cap 50 (future scale-up after M6, D-74) | Basis |
|---|---|---|---|
| `api` | 512 MB RAM / 0.75 vCPU (1 container) | 768 MB x 2 / 1.0 x 2 | FastAPI + SSE fan-out; hundreds of idle streams cost little |
| `worker` | 1.5 GB RAM / 1.25 vCPU (1 container) | 2.0 GB x 2 / 2.0 x 2 | Up to 10 active runs at launch (`WORKER_MAX_RUNS` capped conservatively), HTML parse spikes in threads |
| Existing Postgres (our share) | 2.5 to 3.0 GB RAM (`shared_buffers` ~1.5–2 GB cluster-wide + page cache for `halfvec` HNSW) | 4 to 6 GB | `halfvec(1536)` HNSW fits in ~1.15 GB at 150k chunks (D-78) |
| OS, Docker, user's existing site | 2.0 to 3.0 GB RAM | 2 to 3 GB | Shared host headroom; add 2–4 GB swap with low `vm.swappiness=10` as OOM safety net |
| **Total** | **~6.5 to 8.0 GB RAM / 2 vCPU** | **~12 to 15 GB RAM / 4–8 vCPU** | No Langfuse (D-72) and no Prometheus/Grafana (D-73) on the VPS |

### 7.3 Production VPS and scaling path (D-71, D-74)

| Scenario | vCPU | RAM | Disk (SSD/NVMe) | Notes |
|---|---|---|---|---|
| Launch, cap 10 (decided, D-71, D-74) | 2 | 8 GB | >= 40–60 GB free | User's existing shared box. Fits because workload is I/O bound, `halfvec(1536)` halves HNSW RAM (D-78), and neither Langfuse (D-72) nor Prometheus/Grafana (D-73) run on the box. Keep 2–4 GB swap (`swappiness=10`) as OOM safety net. |
| Future cap 50 (gated by M6, D-74) | 4 to 8 | 16 GB | >= 80–100 GB free | Upgrade VPS only if M6 load test on the 2 vCPU / 8 GB box saturates CPU or Postgres cache before reaching desired concurrency. |

Disk at launch: Postgres collection 2 to 2.5 GB (`halfvec(1536)`), history ~50 KB per run, logs 2 GB capped, images ~1–2 GB, local dumps 2 x dump size (< 1 GB with D-70 exclusions). No local ClickHouse or MinIO trace storage (D-72).

### 7.4 Postgres connections

With Langfuse on Langfuse Cloud (D-72), zero connections are used by tracing:

| Process | Each | Cap 10 (1 api, 1 worker) | Cap 50 (2 api, 2–3 workers) |
|---|---|---|---|
| api (pool 10 + 1 LISTEN) | 11 | 11 | 22 |
| worker (pool 15 + checkpointer 15 + LISTEN + leader lock) | 32 | 32 | 64–96 |
| migrate, cli, backup | 2 each | 6 | 6 |
| Headroom (psql, monitoring) | | 10 | 10 |
| **Ours** | | **59** | **102–134** |
| Existing site's use | | ask | ask |

Postgres defaults to `max_connections = 100`. At cap 10 our 59 plus the existing site may approach 100 depending on the existing site's pools; confirm and raise to 150–200 if needed (requires a brief Postgres restart, `database-ops.md` 3).

## 8. Dev and test topology (D-05)

| Piece | Dev / CI | Production |
|---|---|---|
| Postgres | `pgvector/pgvector:pg<N>` container, same major version as production | Existing host Postgres |
| SMTP | Mailpit (`axllent/mailpit`, SMTP 1025, UI 8025) | External provider |
| Langfuse | Optional; off by default in tests | Langfuse Cloud free tier (D-72) |
| Reverse proxy | None (Vite dev server proxies `/v1`) or Caddy for SSE tests | Existing proxy |
| Wikipedia, LLMs | Cassettes for regression evals, live for progressive evals (D-59) | Live |

Evals should run from a developer machine or CI, not from the production VPS, so they do not share the production Wikipedia limiter and source IP (`concurrency-and-budgets.md` open questions 1 and 4).

## Sources

Fetched 2026-12-21:

- Langfuse, Docker Compose deployment: <https://langfuse.com/self-hosting/deployment/docker-compose> (minimum VM, seven services, "no high availability, scaling or backup")
- pgvector README: <https://github.com/pgvector/pgvector> (version 1.0.0, Postgres 15+, iterative scans on by default)

From vendor docs, re-check at install (live fetch was unavailable for the rest of this session):

- Langfuse self-hosting overview: <https://langfuse.com/self-hosting>
- Docker packet filtering and firewalls: <https://docs.docker.com/engine/network/packet-filtering-firewalls/>
- PostgreSQL `max_connections`: <https://www.postgresql.org/docs/current/runtime-config-connection.html>

## Open questions

1. How much free disk and current CPU/RAM load does the existing site use on the 2 vCPU / 8 GB VPS (D-71)?
2. How is Postgres installed (host package, container, managed), which major version, and how many connections does the existing site use?
3. Does the existing reverse proxy run on the host or in Docker? This decides between a loopback port and a shared Docker network.
4. Which subdomain name should the service use?
5. Is IPv6 enabled on the VPS and in DNS? Wikipedia and providers work over both; per-IP rate limits must treat IPv6 prefixes (/64) as one client.

## Decisions needed

1. **Where does Langfuse's own database live?**
   - **Resolved: Void (D-72).** Tracing uses Langfuse Cloud (free tier); no local Langfuse containers or database run on the VPS.

2. **Minimum VPS for launch at cap 10?**
   - **Resolved: D-71, D-74.** Launch runs on the user's existing **2 vCPU / 8 GB RAM** shared VPS at `GLOBAL_MAX_ACTIVE_RUNS=10`, with Langfuse Cloud (D-72) and no Prometheus/Grafana on the VPS (D-73). Raising above 10 is gated on the M6 load test (D-74).
