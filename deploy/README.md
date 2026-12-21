# WikiWooWoo deploy runbook (2 vCPU / 8 GB VPS, external Postgres, Langfuse Cloud)

Files: `../compose.yaml` (api, worker, `ops` profile: migrate + cli), `proxy/` (nginx, Caddy, Traefik),
`../config/app.env.example`, `scripts/` (backup, host check, restore drill).

## 1. First deploy
1. Host Postgres: create DB `wikiwoowoo` with roles `wk_app` (DML) and `wk_migrate` (DDL); install the `vector` and `citext` extensions (`docs/07-deployment/database-ops.md`).
2. `cp config/app.env.example config/app.env`; edit `PUBLIC_BASE_URL`, `WIKIMEDIA_USER_AGENT_CONTACT`, `SMTP_*`, `GLOBAL_DAILY_SPEND_CAP_USD`, `TURNSTILE_SITE_KEY`, `OPS_WEBHOOK_URL`, `OPS_ALERT_EMAIL`, `HEARTBEAT_URL`.
3. Secrets: one file per name in `./secrets` (`db_app_url`, `db_migrate_url`, `jwt_signing_key`, `token_pepper`, `selftest_key`, `anthropic_api_key`, `openai_api_key`, `gemini_api_key`, `smtp_password`, `tavily_api_key`, `langfuse_public_key`, `langfuse_secret_key`, `turnstile_secret_key`). DB URLs use host `host.docker.internal`. Then `chown -R 10001:10001 secrets && chmod 700 secrets && chmod 400 secrets/*`.
4. Install a proxy snippet from `proxy/` (streaming buffering is OFF for SSE paths; keep it that way). Postgres `pg_hba.conf` must allow `172.30.0.0/24`.
5. `docker compose build && docker compose run --rm cli config check --role api && docker compose run --rm cli config check --role worker`.

## 2. Migrate
`docker compose --profile ops run --rm migrate` (idempotent: Alembic head, extension check, `PostgresSaver.setup()`).
Then `docker compose up -d api worker` (one worker; add `--scale worker=2` only if RAM allows).

## 3. Smoke test (D-75)
Until the smoke passes, restrict the site at the proxy (IP allowlist or basic auth) so nobody else can register.
- `curl -fsS https://HOST/readyz` returns `ready`; the SPA loads at `/`; `GET /v1/config` shows the Turnstile key.
- `docker compose run --rm cli selftest stream --long` passes (HTTPS, no buffering, no gzip, keepalive).
- `docker compose run --rm cli alert test` reaches both webhook and email.
- Register an operator account, verify via email, run one Fast and one Detailed question; check the answer, citations, notification, and the trace in Langfuse Cloud.
- `docker compose run --rm cli report spend --today`.

## 4. Open registration
Remove the proxy restriction. `REGISTRATION_MODE=open` is the default (D-75). Kill switch any time:
`docker compose run --rm cli flags set registration_mode closed`. Spend cap: `cli spend-cap set <usd>`.

## 5. Backups and monitors
- `scripts/wk-backup.sh` -> `/usr/local/sbin/`, cron `0 4 * * *`; needs `age` (and optionally `restic`), config in `/etc/wikiwoowoo/backup.env`.
- `scripts/wk-host-check.sh` -> `/usr/local/sbin/`, cron `*/15 * * * *`.
- External uptime monitor on `/readyz` (TLS expiry < 14 d); dead-man's-switch URLs in `HEARTBEAT_URL` / `BACKUP_HEARTBEAT_URL`.
- Restore drill: `scripts/wk-restore-drill.sh /var/backups/wikiwoowoo/wk-<ts>.dump.age <age identity>`. For a real restore: stop api+worker, create an empty DB, `age -d -i KEY FILE | pg_restore -d wikiwoowoo --no-owner --clean --if-exists`, run `migrate` (recreates checkpoint tables), start worker then api. The leader requeues stale runs within about 70 s; the shared article collection refills from Wikipedia. RPO <= 24 h.

## 6. Rollback
Keep the previous image tagged (`WK_IMAGE=wikiwoowoo:<prev>`). Take a dump first (`wk-backup.sh`). Migrations are forward-only: for a bad release, `docker compose up -d` with the previous image if the schema is unchanged; otherwise restore the pre-deploy dump (section 5).
Graceful stop is 45-60 s (the worker drains and requeues running runs).
