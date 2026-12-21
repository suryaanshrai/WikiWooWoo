# Compose and configuration

Status: draft v0.1 (2026-12-21).

Requirements: OPS-1, REL-1, REL-2, REL-5, SEC-4, OBS-1, OPS-3. Decisions: D-36, D-44, D-45, D-49, D-56, D-61, D-64, D-70. Architecture inputs: `../01-architecture/overview.md` 5 and 8.8, `persistence-and-recovery.md` 4, `08-langgraph/pitfalls.md` 3.3, 4.2.

This doc describes the files and procedures; it ships no code. File names and commands are the contract that `02-backend/` implements.

## 1. Layout on the VPS

```text
/opt/wikiwoowoo/                 root:root 0750
  compose.yaml                   app services (from the repo, tagged release)
  config/app.env                 non-secret settings (0640)
  config/model-presets.yaml      operator presets per mode (D-61)
  secrets/                       0700, files 0400, owned by uid 10001
    db_app_url  db_migrate_url  jwt_signing_key  token_pepper
    anthropic_api_key  gemini_api_key  openai_api_key  tavily_api_key
    smtp_password  langfuse_public_key  langfuse_secret_key  selftest_key
  deploy.sh                      one-command deploy (OPS-1)
  .last_version                  previous image tag, for rollback
/opt/langfuse/                   separate project (topology.md Decisions needed 1)
  docker-compose.yml             upstream file, pinned versions
  .env                           0600, Langfuse secrets
```

## 2. Compose structure (app project)

Sketch, not final. One image, several commands (ADR-009).

```yaml
name: wikiwoowoo

x-app: &app
  image: ${WK_IMAGE:-ghcr.io/OWNER/wikiwoowoo}:${WK_VERSION:?set WK_VERSION}
  env_file: [config/app.env]
  environment:
    LANGGRAPH_STRICT_MSGPACK: "true"        # read at import time (pitfalls 4.2)
    WK_SECRETS_DIR: /run/secrets
  secrets: [db_app_url, jwt_signing_key, token_pepper, anthropic_api_key,
            gemini_api_key, openai_api_key, tavily_api_key, smtp_password,
            langfuse_public_key, langfuse_secret_key, selftest_key]
  volumes: ["./config/model-presets.yaml:/app/config/model-presets.yaml:ro"]
  extra_hosts: ["host.docker.internal:host-gateway"]   # host Postgres (topology.md 5)
  user: "10001:10001"
  read_only: true
  tmpfs: ["/tmp:size=256m"]
  cap_drop: [ALL]
  security_opt: ["no-new-privileges:true"]
  init: true                                 # tini as PID 1: forwards SIGTERM, reaps
  restart: unless-stopped
  logging:
    driver: local
    options: { max-size: "50m", max-file: "5" }
  networks: [wk_app]

services:
  api:
    <<: *app
    command: ["wikiwoowoo", "api"]          # uvicorn, 1 process, --proxy-headers
    ports: ["127.0.0.1:8080:8080"]
    healthcheck:
      test: ["CMD", "wikiwoowoo", "health", "api"]   # GET /readyz on localhost
      interval: 10s
      timeout: 3s
      retries: 3
      start_period: 20s
    stop_grace_period: 25s
    deploy:
      resources:
        limits: { cpus: "1.0", memory: 768M }

  worker:
    <<: *app
    command: ["wikiwoowoo", "worker"]
    networks: [wk_app, langfuse]
    healthcheck:
      test: ["CMD", "wikiwoowoo", "health", "worker"]  # heartbeat file mtime < 45 s
      interval: 15s
      timeout: 3s
      retries: 3
      start_period: 30s
    stop_grace_period: 45s                   # 30 s drain + margin (overview 8.8)
    deploy:
      resources:
        limits: { cpus: "2.0", memory: 2G }

  migrate:
    <<: *app
    command: ["wikiwoowoo", "migrate"]       # alembic upgrade head, then checkpointer setup()
    secrets: [db_migrate_url]
    restart: "no"
    profiles: ["ops"]

  cli:
    <<: *app
    entrypoint: ["wikiwoowoo"]
    secrets: [db_migrate_url, db_app_url, smtp_password, jwt_signing_key, token_pepper]
    restart: "no"
    profiles: ["ops"]

secrets:
  db_app_url:          { file: ./secrets/db_app_url }
  db_migrate_url:      { file: ./secrets/db_migrate_url }
  jwt_signing_key:     { file: ./secrets/jwt_signing_key }
  # ... one entry per file in secrets/

networks:
  wk_app:
    ipam:
      config: [{ subnet: 172.30.0.0/24 }]   # stable for pg_hba and FORWARDED_ALLOW_IPS
  langfuse:
    external: true
    name: langfuse_default
```

Notes:

| Item | Choice | Why |
|---|---|---|
| Restart policy | `unless-stopped` for api and worker; `"no"` for one-shots | A crashed process comes back; an operator `stop` stays stopped |
| Healthchecks | CLI subcommand in the image (no `curl` in slim images) | api: `/readyz` (DB, migrations at head, LISTEN alive). worker: the event loop touches `/tmp/heartbeat` every 15 s, so a blocked loop (pitfalls 2.2) turns unhealthy |
| Unhealthy containers | Docker Compose does not restart an unhealthy container by itself | Restart comes from the process exiting; the worker's own watchdog exits if its heartbeat is stale for 60 s. Alerts read health (`observability-and-alerts.md`) |
| Resource limits | `deploy.resources.limits` | Applied by Docker Compose without Swarm (re-check the Compose spec at install: <https://docs.docker.com/reference/compose-file/deploy/>). Without limits, Langfuse or a parse spike can OOM Postgres |
| `init: true` | tini | Python as PID 1 ignores default signal handling quirks; SIGTERM must reach the drain handler |
| `stop_grace_period` | api 25 s, worker 45 s | Docker sends SIGKILL after it. Worker drain needs 30 s (overview 8.8) |
| Profiles | `ops` for migrate and cli | `docker compose up` never starts them by accident |
| Read-only root, cap drop, no-new-privileges, non-root uid | All app containers | Container escape and tampering surface (SEC-4) |
| Log driver | `local`, rotated | Bounded disk, faster than `json-file`; `docker compose logs` still works |

Dev override `compose.dev.yaml` adds `postgres` (`pgvector/pgvector:pg<N>`, same major as production) and `mailpit`, drops the read-only and limit settings, and mounts source for reload (D-05).

## 3. Configuration and secrets (SEC-4)

### 3.1 Two kinds of settings

| Kind | Where | In git | Examples |
|---|---|---|---|
| Non-secret config | `config/app.env` (template `config/app.env.example` in the repo) | Template only | `PUBLIC_BASE_URL`, `GLOBAL_MAX_ACTIVE_RUNS=10`, `GLOBAL_DAILY_SPEND_CAP_USD`, `USER_DAILY_RUN_QUOTA=20`, `INDEX_TTL=7d`, `CLARIFICATION_TTL=3h`, `CHECKPOINT_RETENTION_DAYS=30`, `FORWARDED_ALLOW_IPS=172.30.0.1`, `SMTP_HOST`, `SMTP_FROM`, `WIKIMEDIA_USER_AGENT`, `LANGFUSE_HOST=http://langfuse-web:3000`, `OPS_ALERT_EMAIL`, `OPS_WEBHOOK_URL`, `HEARTBEAT_URL`, `REGISTRATION_MODE=open` |
| Secrets | One file per secret in `secrets/`, mounted as Compose secrets at `/run/secrets/<name>` | Never | DB URLs, JWT key, token pepper, provider keys, SMTP password, Langfuse keys, self-test key |

Rules:

- The app reads each secret from `WK_SECRETS_DIR/<name>` once at startup into a settings object that redacts itself (`multi-user-and-security.md` 9). It refuses to start if a required secret is missing, empty, or world-readable, and if `GLOBAL_DAILY_SPEND_CAP_USD` is unset (`overview.md` 9).
- Compose file secrets outside Swarm are bind mounts of the host files, so host permissions apply: files `0400`, owned by uid 10001 (the container user). Re-check at install: <https://docs.docker.com/compose/how-tos/use-secrets/>.
- Nothing secret goes into the image, build args, `environment:` blocks, `docker inspect` output or logs. Build args are visible in image history.
- Provider keys: one key per provider, scoped to a dedicated project or workspace with its own spend limit at the provider (defense in depth for D-55, see `rollout-checklist.md`).
- `secrets/` is copied to the operator's password manager; it is never in the offsite database backup.
- Langfuse uses its own `.env` (0600) because its images read plain environment variables.

### 3.2 Generating secrets

| Secret | Format | Rotation |
|---|---|---|
| `jwt_signing_key` | Ed25519 private key (PEM) or 32 random bytes for HS256; carry a `kid` | Add new key, sign with new, keep old for 10 min (access token life, D-69), remove |
| `token_pepper` | 32 random bytes | Invalidates all personal tokens; email users (`multi-user-and-security.md` 9) |
| `selftest_key` | 32 random bytes | Any time |
| DB passwords | 32+ random characters, `scram-sha-256` on the server | `ALTER ROLE ... PASSWORD`, update file, restart |
| Provider keys | From provider console | Create new, deploy, revoke old |

### 3.3 Leaked secret procedure

1. Revoke at the source (provider console, `ALTER ROLE`, SMTP provider).
2. Write the new value to `secrets/<name>`, `docker compose up -d --force-recreate api worker`.
3. For JWT key leaks: rotate with no overlap (signs everyone out). For pepper leaks: rotate and notify users.
4. Record in `operator_audit` via `wikiwoowoo audit note`.

## 4. Image build strategy

| Step | Detail |
|---|---|
| Stage 1: SPA | `node:<LTS>-slim`, `npm ci`, `npm run build`, output `dist/` |
| Stage 2: Python deps | `python:3.12-slim` builder, `uv sync --frozen --no-dev` into `/opt/venv` from the lockfile (D-45: pinned majors + lockfile) |
| Stage 3: runtime | `python:3.12-slim`, copy `/opt/venv`, app code and `dist/` to `/app/static`; uid 10001; `PYTHONUNBUFFERED=1`, `PYTHONDONTWRITEBYTECODE=1`; no compilers |
| Base images | Pinned by digest; weekly upgrade PR (Renovate or Dependabot), gated by the smoke eval suite (D-45) |
| Tags | `sha-<git commit>` and `vX.Y.Z`; never deploy `latest` |
| Scan | Trivy or Docker Scout in CI; fail on critical CVEs with a fix available |
| Size target | Under 400 MB runtime |

Where to build: Decisions needed 1.

## 5. Migrations on deploy

Run once per deploy, before new app containers start, by the one-shot `migrate` service with the `wk_migrate` role (DDL rights; `database-ops.md` 2).

1. `alembic upgrade head` (hand-written SQL revisions; `CREATE INDEX CONCURRENTLY` in separate autocommit revisions).
2. `PostgresSaver.from_conn_string(url).setup()` on an autocommit connection. It creates the four checkpoint tables and uses `CREATE INDEX CONCURRENTLY`, so it cannot run in a transaction, and concurrent `setup()` calls fail (`pitfalls.md` 3.3). It is never called on app start.
3. Write the new head into `alembic_version`. api and worker refuse to start (and `/readyz` fails) if the database head is behind the code's expected head; they start if it is ahead, because expand-then-contract keeps old code compatible (`persistence-and-recovery.md` 4).
4. Extensions (`vector`, `citext`) are created by the DBA step in `database-ops.md` 2; migrations only `CREATE EXTENSION IF NOT EXISTS` (a no-op when present) and assert the pgvector version.

A migration that drops or rewrites anything (a "contract" step) ships in a later release than the code that stopped using it, and `deploy.sh` takes a fresh dump first (section 6).

## 6. Deploy procedure (OPS-1)

`./deploy.sh <version>` performs, in order:

```mermaid
flowchart TD
  A["preflight: disk over 15 percent free, secrets present and 0400,<br/>DB reachable, config check in the new image"] --> B["docker compose pull (new tag)"]
  B --> C{"pending migration<br/>marked contract?"}
  C -- yes --> D["pre-deploy pg_dump (database-ops.md 5)"]
  C -- no --> E
  D --> E["docker compose run --rm migrate"]
  E --> F["docker compose up -d --no-deps --wait api"]
  F --> G["docker compose up -d --no-deps --wait worker<br/>(old worker drains 30 s, re-queues runs)"]
  G --> H["post-deploy: wikiwoowoo selftest stream,<br/>smoke run with operator token"]
  H --> I["record version in .last_version and operator_audit"]
  E -- fails --> R["stop: old containers keep running,<br/>nothing restarted"]
  F -- unhealthy --> RB["rollback: deploy.sh previous version"]
  G -- unhealthy --> RB
```

`--wait` makes Compose block until healthchecks pass. Because migrations are expand-only, the old worker can keep running against the new schema while the new api starts, and the order api-then-worker is safe.

## 7. Downtime and graceful shutdown

### 7.1 api

| What happens on `up -d api` | Effect | Mitigation |
|---|---|---|
| Old container gets SIGTERM | uvicorn stops accepting; open SSE streams would block graceful shutdown forever | On shutdown the app sends `event: reconnect` with `retry: 1000` to every stream and closes it, then exits within 20 s |
| Gap until the new container is healthy | About 5 to 15 s of 502 from the proxy | SPA retries REST with backoff; SSE clients reconnect with `Last-Event-ID` (ADR-006); external senders retry with the same `request_id`, which is idempotent (FR-1, NFR-2) |

Zero-downtime option: two services `api-1` and `api-2` on ports 8081 and 8082, both listed in the proxy upstream, restarted one at a time. Costs 11 more Postgres connections and a proxy upstream with health checks (`reverse-proxy.md` 6). Decisions needed 2.

### 7.2 worker drain and resume (REL-2)

```mermaid
sequenceDiagram
  autonumber
  participant D as Docker
  participant W as old worker
  participant DB as Postgres
  participant N as new worker
  D->>W: SIGTERM (via tini)
  W->>W: stop admission loop, release leader lock if held
  W->>W: RunControl.request_drain() on each active run
  W->>DB: finished runs finalize normally
  Note over W: up to 30 s
  W->>W: hard-cancel remaining tasks
  W->>DB: tx per run: status queued, queued_reason resume_drain, keep queue_ts, clear lease, event
  W->>DB: pg_notify wk_queue, exit 0
  D->>N: start new container
  N->>DB: take leader lock (if free), admission picks drained runs first (oldest queue_ts)
  N->>N: astream(None, thread_id) resumes from last checkpoint, ledger prevents re-spend
```

- If the worker is SIGKILLed before re-queueing (grace exceeded, OOM), the run lease expires after 60 s and the leader re-queues it as `resume_crash` (`persistence-and-recovery.md` 5.2). No budget is lost either way (ADR-005).
- Paused runs (`awaiting_clarification`) hold no worker state and are unaffected. If the new graph cannot load their checkpoint, the runner restarts them from stored input (`persistence-and-recovery.md` 5.3).
- The REL-5 clock excludes queue time, so drain does not eat into a run's time limit.
- With two workers at target scale, restart them one at a time so one keeps admitting.

### 7.3 Rollback compatibility rule

Code must treat an unknown `flow_version` on a checkpoint (written by a newer release) the same way as an unloadable one: restart the run from stored input. Without that rule, rolling back after runs started on the new release would strand them. `02-backend/` owns the implementation.

## Sources

Fetched 2026-12-21: none specific to this doc beyond `topology.md`.

Re-check at install:

- Compose file reference, `deploy` (resource limits): <https://docs.docker.com/reference/compose-file/deploy/>
- Compose secrets: <https://docs.docker.com/compose/how-tos/use-secrets/>
- Compose `up --wait`, profiles: <https://docs.docker.com/reference/cli/docker/compose/up/>, <https://docs.docker.com/compose/how-tos/profiles/>
- Docker `local` logging driver: <https://docs.docker.com/engine/logging/drivers/local/>
- Docker Compose in production: <https://docs.docker.com/compose/how-tos/production/>
- LangGraph Postgres checkpointer `setup()`: <https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint-postgres>

## Open questions

1. Is the code hosted on GitHub (or another forge with CI and a container registry)? This decides where images are built.
2. Which Docker Engine and Compose versions run on the VPS? `--wait` and `deploy.resources` need a current Compose v2.
3. Is a short maintenance window acceptable for Postgres restarts (needed to raise `max_connections`)?

## Decisions needed

1. **Where are images built?**
   - (a) CI builds, scans and pushes to a private registry (for example GHCR); the VPS only pulls by tag.
   - (b) Build on the VPS with `docker compose build`.
   - **Recommendation: (a).** Reproducible images, no compiler load on the production box, and rollback is just pulling the previous tag. Use (b) only if there is no CI.

2. **How much api downtime per deploy is acceptable?**
   - (a) Low downtime: one api container, about 5 to 15 s of 502 per deploy; clients reconnect and retry idempotently.
   - (b) Zero downtime: two api containers restarted one at a time behind a health-checked proxy upstream.
   - **Recommendation: (a) at launch.** SSE replay and idempotent submits make a short gap invisible except for a brief "reconnecting" indicator. Move to (b) at cap 50, when two api replicas are planned anyway.

3. **How are secrets stored on the VPS?**
   - (a) One file per secret in `/opt/wikiwoowoo/secrets` (0400, uid 10001), mounted as Compose secrets.
   - (b) A single `.env` file (0600) passed as environment variables.
   - (c) Encrypted in git with sops + age, decrypted at deploy.
   - **Recommendation: (a).** Secrets stay out of `docker inspect` and process environments, and each can be rotated alone. (c) is a good later step if more than one operator deploys.
