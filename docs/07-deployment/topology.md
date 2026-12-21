# Deployment topology

Status: draft v0.1 (2026-12-21). Owner: wave 3, deployment and operations.

Requirements: OPS-1, OPS-2, OPS-3, OBS-1, OBS-3, REL-2, SEC-4, NFR-1. Decisions: D-04, D-05, D-36, D-37, D-40, D-44, D-56, D-62, D-64, D-70. Architecture inputs: `../01-architecture/overview.md` sections 3 and 5, `concurrency-and-budgets.md` section 9, ADR-008, ADR-009.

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

One Linux VPS runs everything (D-56). The user's existing reverse proxy terminates TLS for a subdomain (for example `research.example.com`) and forwards to the **api** container on a loopback port. The **worker** has no inbound port. Both talk to the **existing Postgres** on the same host, in a dedicated database `wikiwoowoo` with pgvector (D-04, D-44). Langfuse runs as a **separate Compose project** with its own small Postgres, reachable only by the operator (D-37, ADR-008). Email leaves through an external SMTP provider. No app Redis, no broker, no PgBouncer (ADR-002, ADR-004, D-44).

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

  subgraph VPS["Linux VPS (D-56)"]
    RP["Existing reverse proxy<br/>:80 / :443, TLS, HTTP/2<br/>research.example.com"]
    subgraph WK["Compose project: wikiwoowoo"]
      API["api<br/>uvicorn FastAPI + SPA static<br/>127.0.0.1:8080"]
      WRK["worker<br/>LangGraph runner, ingestion,<br/>notifier, maintenance leader"]
      MIG["migrate (one-shot)"]
      CLI["cli (one-shot)"]
    end
    subgraph LF["Compose project: langfuse"]
      LFW["langfuse-web<br/>127.0.0.1:3000"]
      LFK["langfuse-worker"]
      CH[("clickhouse")]
      RD[("redis / valkey")]
      S3[("minio")]
      LPG[("postgres (Langfuse only)")]
    end
    PG[("Existing Postgres 15+<br/>db wikiwoowoo<br/>pgvector, citext")]
    CRON["host cron<br/>backup, disk check"]
  end

  subgraph External["External services"]
    WP["en.wikipedia.org"]
    TV["Tavily (fallback search)"]
    LLM["Anthropic, Google, OpenAI"]
    SMTP["SMTP provider"]
    OFF[("Offsite backup<br/>S3-compatible")]
  end

  B -- HTTPS --> RP
  X -- HTTPS --> RP
  UP -- "GET /readyz" --> RP
  RP -- "HTTP/1.1, no buffering" --> API
  OP -- "SSH, tunnel to :3000" --> LFW
  API <--> PG
  WRK <--> PG
  MIG --> PG
  CLI --> PG
  WRK -- "traces (SDK batches)" --> LFW
  LFW --> LPG
  LFW --> CH
  LFW --> RD
  LFK --> CH
  LFK --> RD
  LFK --> S3
  LFW --> S3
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
| `langfuse-web`, `langfuse-worker` | `langfuse/langfuse`, `langfuse/langfuse-worker` | 1 each | `127.0.0.1:3000` (web only) | Trace UI and ingestion | OBS-3, D-37 |
| `clickhouse`, `redis`, `minio`, `postgres` (Langfuse) | from Langfuse's official compose file | 1 each | none | Langfuse stores | ADR-008 |

The SPA is a static build baked into the app image and served by `api` from the same origin (`overview.md` section 3). A separate static-file container adds nothing: the files are small, hashed and cacheable.

The Langfuse docs list seven services for their Compose setup, including an "AI Gateway" ([Langfuse Docker Compose](https://langfuse.com/self-hosting/deployment/docker-compose), fetched 2026-12-21). We do not need the gateway; leave it out if the upstream file allows it (verify at install).

## 4. What runs where

| Thing | Existing Postgres (host) | Containers | Notes |
|---|---|---|---|
| App schema: users, chats, runs, events, ledger, outbox, limiter, flags | Yes, database `wikiwoowoo` | | D-04 |
| Shared collection: articles, sections, chunks + `vector` column, HNSW + GIN indexes | Yes | | D-04, D-62 |
| LangGraph checkpoint tables | Yes | | D-45, created by `migrate` |
| Langfuse metadata (users, projects, API keys) | No (recommended) | Langfuse's own `postgres` container | Decisions needed 1 |
| Traces and observations | | ClickHouse + MinIO | D-37 |
| Langfuse queue/cache | | Redis/Valkey (Langfuse only) | ADR-002: the app never uses it |
| App logs | | Docker `local` log driver files | `observability-and-alerts.md` 3 |
| Backups | Source | Host cron + offsite object storage | `database-ops.md` 5 |
| Dev, tests, evals | | `pgvector/pgvector:pg<same major>` + Mailpit, on the developer machine | D-05 |

Why Langfuse gets its own Postgres container: it removes about 20 connections from the shared server's budget, lets Langfuse upgrades run their own migrations without touching the user's cluster, and keeps the app's backups free of trace metadata. The cost is about 200 to 400 MB RAM.

## 5. Networks and ports

| Network | Members | Why |
|---|---|---|
| `wk_app` (bridge, fixed subnet `172.30.0.0/24`) | api, worker, migrate, cli | Fixed subnet so Postgres `pg_hba.conf` and the trusted-proxy setting stay stable across re-creates |
| `langfuse_default` (external to the app project) | worker, langfuse-web | Worker sends traces to `http://langfuse-web:3000` without a published port |
| `proxy` (external, only if the reverse proxy runs in Docker) | api, proxy container | Traefik or Caddy in Docker reach `api:8080` by name; then drop the published port |

| Port | Bound to | Reached by |
|---|---|---|
| 443, 80 | public | Browsers, ACME (existing proxy) |
| 8080 | `127.0.0.1` | Host-installed reverse proxy |
| 3000 | `127.0.0.1` | Operator through `ssh -L 3000:127.0.0.1:3000` |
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
| `langfuse_postgres_data` | Langfuse | Langfuse metadata | Yes, small nightly dump (Decisions needed 4 in `observability-and-alerts.md`) |
| `langfuse_clickhouse_data`, `langfuse_clickhouse_logs` | Langfuse | Traces | No (rebuildable loss: old traces) |
| `langfuse_minio_data` | Langfuse | Raw trace events, media | No |
| `/var/lib/docker/containers` | Docker | Container logs (`local` driver, rotated) | No |
| `/var/backups/wikiwoowoo` | root | Last 2 local dumps before upload | Offsite copy is the backup |

The app containers are stateless and run with read-only root filesystems (`compose-and-config.md`).

## 7. Resource sizing

### 7.1 Assumptions

- Global cap 10 at launch, target 50 (D-40). Per-user cap 2 (D-07).
- A run is mostly waiting on Wikipedia and LLM APIs; CPU spikes come from Parsoid HTML parsing (up to about 2.7 MB per page) and HNSW inserts.
- Collection size follows the 7-day TTL (D-51): roughly one week of distinct articles. A chunk costs about 6.2 KB of vector plus 1.6 KB of text plus HNSW overhead, about 0.5 MB per 30-chunk article with indexes (`persistence-and-recovery.md` 8).
- Langfuse's own guidance for its Compose setup is "at least 4 cores, 16 GiB memory, 100 GiB disk" for a VM that runs only Langfuse ([Langfuse Docker Compose](https://langfuse.com/self-hosting/deployment/docker-compose), fetched 2026-12-21). At our trace volume it runs in less, but it is the largest RAM consumer on the box and must have hard limits.
- All numbers below are estimates to be replaced by measurements from the load tests in `05-performance/`.

### 7.2 Per-component budget

| Component | Cap 10: memory limit | Cap 10: CPU | Cap 50: memory limit | Cap 50: CPU | Basis |
|---|---|---|---|---|---|
| api (each) | 768 MB | 1.0 | 768 MB x 2 | 1.0 x 2 | FastAPI + SSE fan-out; hundreds of idle streams cost little |
| worker (each) | 2 GB | 2.0 | 2.5 GB x 2 to 3 | 2.0 each | Up to `WORKER_MAX_RUNS` 25 runs, HTML parse spikes in threads |
| Existing Postgres, our share | 3 to 4 GB (shared_buffers 1 to 2 GB + page cache for collection) | 1 to 2 | 6 to 8 GB | 2 to 4 | HNSW index should stay in memory: about 1 GB at 150k chunks, 2.5 GB at 400k |
| Langfuse web + worker | 1 GB + 1 GB | 1.0 | 1.5 GB + 1.5 GB | 2.0 | Node.js processes |
| ClickHouse | 3 GB | 1.0 | 4 GB | 2.0 | Largest Langfuse store |
| Redis + MinIO + Langfuse Postgres | 1 GB total | 0.5 | 1.5 GB | 0.5 | |
| OS, Docker, user's existing site | 1.5 GB | 0.5 | 2 GB | 1.0 | Unknown: ask the user |
| **Total** | **about 13 to 14 GB** | **about 7** | **about 27 to 30 GB** | **about 12 to 15** | |

### 7.3 Recommended VPS

| Scenario | vCPU | RAM | Disk (SSD/NVMe) | Notes |
|---|---|---|---|---|
| Launch, cap 10 | 8 | 16 GB (24 to 32 GB preferred) | 160 GB | 16 GB is tight with Langfuse on the box; add 4 GB swap with low swappiness as an OOM safety net |
| Target, cap 50 | 12 to 16 | 32 GB | 320 GB | Or move Langfuse to a second small VPS and stay at 8 vCPU / 24 GB |
| Below 16 GB RAM | | | | Move Langfuse off the box or run it with sampling; do not squeeze the Postgres share |

Disk at launch: Postgres collection 2 to 4 GB, history about 50 KB per run, Langfuse traces about 0.3 to 0.5 MB per detailed run before retention (estimate: prompts of 50k to 130k tokens per run, `04-design-review/expected-performance.md`), logs 2 GB capped, images 5 GB, local dumps 2 x dump size. With 30-day trace retention at 1,000 runs per day, Langfuse needs about 10 to 15 GB. 160 GB leaves room for growth and the existing site.

### 7.4 Postgres connections

Recalculated from `concurrency-and-budgets.md` section 9 with Langfuse moved to its own Postgres:

| Process | Each | Cap 10 (1 api, 1 worker) | Cap 50 (2 api, 3 workers) |
|---|---|---|---|
| api (pool 10 + 1 LISTEN) | 11 | 11 | 22 |
| worker (pool 15 + checkpointer 15 + LISTEN + leader lock) | 32 | 32 | 96 |
| migrate, cli, backup | 2 each | 6 | 6 |
| Headroom (psql, monitoring) | | 10 | 10 |
| **Ours** | | **59** | **134** |
| Existing site's use | | ask | ask |

Postgres defaults to `max_connections = 100`. At cap 10 our 59 plus the existing site may already exceed it; at cap 50 it must be at least 200. Changing it needs a Postgres restart, which also interrupts the user's existing site (`database-ops.md` 3).

## 8. Dev and test topology (D-05)

| Piece | Dev / CI | Production |
|---|---|---|
| Postgres | `pgvector/pgvector:pg<N>` container, same major version as production | Existing host Postgres |
| SMTP | Mailpit (`axllent/mailpit`, SMTP 1025, UI 8025) | External provider |
| Langfuse | Optional; off by default in tests | Self-hosted stack |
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

1. What are the VPS's vCPU, RAM, disk and current load from the existing site?
2. How is Postgres installed (host package, container, managed), which major version, and how many connections does the existing site use?
3. Does the existing reverse proxy run on the host or in Docker? This decides between a loopback port and a shared Docker network.
4. Which subdomain name should the service use?
5. Is IPv6 enabled on the VPS and in DNS? Wikipedia and providers work over both; per-IP rate limits must treat IPv6 prefixes (/64) as one client.

## Decisions needed

1. **Where does Langfuse's own database live?**
   - (a) Langfuse's own Postgres container inside a separate `langfuse` Compose project, built from Langfuse's official file.
   - (b) A separate database and role on the existing Postgres, Langfuse in the same Compose project as the app (ADR-008 as written).
   - (c) Langfuse on a second small VPS.
   - **Recommendation: (a).** It keeps about 20 connections and Langfuse's migrations off the user's shared cluster, and lets us follow upstream Compose changes without editing our file. Move to (c) if the VPS has less than 16 GB RAM or at cap 50.

2. **Minimum VPS for launch at cap 10?**
   - (a) 8 vCPU, 16 GB RAM (24 to 32 GB preferred), 160 GB disk, everything on one box.
   - (b) 4 vCPU, 8 GB RAM, Langfuse moved to another host or disabled.
   - (c) Whatever the current VPS has, with the global cap lowered to fit.
   - **Recommendation: (a).** Langfuse alone asks for 16 GiB on its own VM; below that, choose (b) rather than starving Postgres.
