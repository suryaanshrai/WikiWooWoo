# Outline of 07-deployment/ (generated; do not edit)

Read slices with offset = L-number.

## `compose-and-config.md` (292 lines)
- L9 1. Layout on the VPS
- L27 2. Compose structure (app project)
- L133 3. Configuration and secrets (SEC-4)
  - L135 3.1 Two kinds of settings
  - L151 3.2 Generating secrets
  - L161 3.3 Leaked secret procedure
- L168 4. Image build strategy
- L182 5. Migrations on deploy
- L193 6. Deploy procedure (OPS-1)
- L215 7. Downtime and graceful shutdown
  - L217 7.1 api
  - L226 7.2 worker drain and resume (REL-2)
  - L253 7.3 Rollback compatibility rule
- L257 Sources
- L270 Open questions
- L276 Decisions needed

## `database-ops.md` (345 lines)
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

## `observability-and-alerts.md` (264 lines)
- L9 1. Observability architecture
- L58 2. Self-hosted Langfuse deployment (OBS-3, D-37, ADR-008)
  - L60 2.1 Layout and Compose boundaries
  - L75 2.2 Access control and hardening (T20, SEC-4)
  - L84 2.3 Trace retention and disk bounding
  - L92 2.4 Worker SDK integration and failure isolation (ADR-008)
  - L100 2.5 Backups and upgrades
- L105 3. Structured logging and retention (OBS-1, SEC-4)
- L134 4. Metrics and dashboards (OBS-2)
- L146 5. Health, readiness, and external uptime monitoring (OPS-3)
  - L148 5.1 Health and readiness endpoints
  - L157 5.2 External uptime check and dead man's switches
- L167 6. Alerting architecture and catalogue (OPS-3)
  - L169 6.1 Two-tier delivery (works with or without Prometheus)
  - L176 6.2 Alert catalogue
- L203 7. Operator runbook basics
- L220 Sources
- L235 Open questions
- L241 Decisions needed

## `reverse-proxy.md` (275 lines)
- L9 1. Requirements for any proxy
- L25 2. nginx (host-installed)
- L88 3. Caddy
- L114 4. Traefik v3
- L144 5. Real client IP chain
- L154 6. Two api replicas (later)
- L158 7. Security headers and CSP
- L193 8. Startup stream self-test (D-64)
  - L195 8.1 What it checks
  - L207 8.2 How it runs
- L236 Sources
- L256 Open questions
- L263 Decisions needed

## `rollout-checklist.md` (195 lines)
- L9 1. Launch phases
- L20 2. Day-one pre-launch checklist
  - L22 2.1 DNS, reverse proxy, and TLS (D-56, D-64, SEC-1)
  - L32 2.2 Host Postgres and migrations (D-04, D-44, D-45, D-62)
  - L39 2.3 Secrets and external provider accounts (SEC-4, D-55, D-61, D-63, D-68)
  - L48 2.4 Email deliverability: SPF, DKIM, DMARC, and SMTP (FR-10, D-54)
  - L58 2.5 Rate limits, quotas, and spend caps (SEC-5, MU-2, D-41, D-55, D-67)
  - L65 2.6 Observability, self-test, and backups verified (OBS-1..3, OPS-2, OPS-3, D-64)
  - L73 2.7 Quality, security, load, and live smoke evals (`06-evals-tests/`, `05-performance/`)
- L88 3. Abuse response playbook (D-55, D-70, T1, T2, T13)
- L105 4. Rollback plan (OPS-1, REL-2)
  - L109 4.1 Code-only rollback (standard expand-only release — ~2 min)
  - L118 4.2 Config or model-preset rollback (~45 s)
  - L126 4.3 Schema / destructive rollback (only if a `contract` migration broke production — ~15–45 min)
  - L136 4.4 Emergency kill switches (under 10 s)
- L144 5. Post-launch 72-hour watch and cap-50 scaling gate
  - L146 5.1 First 72 hours (daily checks)
  - L153 5.2 Gate before raising `GLOBAL_MAX_ACTIVE_RUNS` from 10 toward 50 (D-40, M6)
- L164 Sources
- L174 Open questions
- L180 Decisions needed

## `topology.md` (252 lines)
- L18 1. Summary
- L22 2. Deployment diagram
- L88 3. Containers and processes
- L103 4. What runs where
- L119 5. Networks and ports
- L145 6. Volumes and disk
- L159 7. Resource sizing
  - L161 7.1 Assumptions
  - L169 7.2 Per-component budget
  - L182 7.3 Recommended VPS
  - L192 7.4 Postgres connections
- L207 8. Dev and test topology (D-05)
- L219 Sources
- L232 Open questions
- L240 Decisions needed

