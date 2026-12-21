# Outline of 07-deployment/ (generated; do not edit)

Read slices with offset = L-number.

## `compose-and-config.md` (282 lines)
- L9 1. Layout on the VPS
- L26 2. Compose structure (app project)
- L130 3. Configuration and secrets (SEC-4)
  - L132 3.1 Two kinds of settings
  - L148 3.2 Generating secrets
  - L158 3.3 Leaked secret procedure
- L165 4. Image build strategy
- L179 5. Migrations on deploy
- L190 6. Deploy procedure (OPS-1)
- L212 7. Downtime and graceful shutdown
  - L214 7.1 api
  - L223 7.2 worker drain and resume (REL-2)
  - L250 7.3 Rollback compatibility rule
- L254 Sources
- L267 Open questions
- L273 Decisions needed

## `database-ops.md` (338 lines)
- L11 1. Preparing the existing Postgres
  - L13 1.1 Supported versions
  - L21 1.2 Installing pgvector without disturbing the existing site
  - L41 1.3 Creating the database and extensions
- L63 2. Roles, privileges, and network access
  - L76 2.1 Bootstrap SQL (illustrative)
  - L110 2.2 Host access (`postgresql.conf` and `pg_hba.conf`)
- L128 3. Connections, memory, and HNSW tuning
  - L130 3.1 Connection budget (no PgBouncer, D-44)
  - L148 3.2 Cluster memory and WAL tuning
  - L164 3.3 pgvector HNSW tuning and maintenance
  - L185 3.4 Per-table autovacuum overrides
- L196 4. Retention, purge, and maintenance jobs
  - L212 4.1 Indefinitely retained data and growth planning
  - L220 4.2 Operator CLI database commands
- L232 5. Backups, exclusions, and restore drills (OPS-2, D-70)
  - L234 5.1 What is backed up vs excluded (D-70)
  - L246 5.2 Backup tool and schedule
  - L280 5.3 RPO, RTO, and post-restore behavior
  - L293 5.4 Restore drill procedure (mandatory pre-launch + quarterly)
- L307 Sources
- L322 Open questions
- L329 Decisions needed

## `observability-and-alerts.md` (220 lines)
- L9 1. Observability architecture
- L49 2. Langfuse Cloud tracing (OBS-3, D-72, ADR-008)
  - L53 2.1 Account setup and keys
  - L59 2.2 Mandatory pre-export redaction (SEC-4, D-72)
  - L67 2.3 Failure isolation and billing authority (ADR-008)
- L73 3. Structured logging and retention (OBS-1, SEC-4)
- L102 4. Metrics and dashboards (OBS-2)
- L114 5. Health, readiness, and external uptime monitoring (OPS-3)
  - L116 5.1 Health and readiness endpoints
  - L125 5.2 External uptime check and dead man's switches
- L135 6. Alerting architecture and catalogue (OPS-3)
  - L137 6.1 Two-tier delivery (works with or without Prometheus)
  - L144 6.2 Alert catalogue
- L171 7. Operator runbook basics
- L188 Sources
- L203 Open questions
- L208 Decisions needed

## `reverse-proxy.md` (270 lines)
- L9 1. Requirements for any proxy
- L25 2. nginx (host-installed)
- L88 3. Caddy
- L114 4. Traefik v3
- L144 5. Real client IP chain
- L154 6. Two api replicas (later)
- L158 7. Security headers and CSP
- L194 8. Startup stream self-test (D-64)
  - L196 8.1 What it checks
  - L208 8.2 How it runs
- L237 Sources
- L257 Open questions
- L264 Decisions needed

## `rollout-checklist.md` (189 lines)
- L9 1. Launch phases
- L20 2. Day-one pre-launch checklist
  - L22 2.1 DNS, reverse proxy, and TLS (D-56, D-64, SEC-1)
  - L32 2.2 Host Postgres and migrations (D-04, D-44, D-45, D-62)
  - L39 2.3 Secrets and external provider accounts (SEC-4, D-55, D-61, D-63, D-68, D-72, D-76)
  - L49 2.4 Email deliverability: SPF, DKIM, DMARC, and SMTP (FR-10, D-54)
  - L59 2.5 Rate limits, quotas, and spend caps (SEC-5, MU-2, D-41, D-55, D-67)
  - L66 2.6 Observability, self-test, and backups verified (OBS-1..3, OPS-2, OPS-3, D-64)
  - L74 2.7 Quality, security, load, and live smoke evals (`06-evals-tests/`, `05-performance/`)
- L89 3. Abuse response playbook (D-55, D-70, D-75, D-76, T1, T2, T13)
- L106 4. Rollback plan (OPS-1, REL-2)
  - L110 4.1 Code-only rollback (standard expand-only release — ~2 min)
  - L119 4.2 Config or model-preset rollback (~45 s)
  - L127 4.3 Schema / destructive rollback (only if a `contract` migration broke production — ~15–45 min)
  - L137 4.4 Emergency kill switches (under 10 s)
- L146 5. Post-launch 72-hour watch and cap-50 scaling gate
  - L148 5.1 First 72 hours (daily checks)
  - L155 5.2 Gate before raising `GLOBAL_MAX_ACTIVE_RUNS` from 10 toward 50 (D-40, D-74, M6)
- L165 Sources
- L175 Open questions
- L180 Decisions needed

## `topology.md` (221 lines)
- L18 1. Summary
- L22 2. Deployment diagram
- L77 3. Containers and processes
- L90 4. What runs where
- L103 5. Networks and ports
- L127 6. Volumes and disk
- L138 7. Resource sizing
  - L140 7.1 Assumptions
  - L148 7.2 Per-component budget
  - L158 7.3 Production VPS and scaling path (D-71, D-74)
  - L167 7.4 Postgres connections
- L182 8. Dev and test topology (D-05)
- L194 Sources
- L207 Open questions
- L215 Decisions needed

