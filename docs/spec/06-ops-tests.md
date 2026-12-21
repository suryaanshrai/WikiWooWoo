# Spec: Observability, testing, evals

Part of the implementation spec; start at `README.md`. Decisions log wins on conflict.

## 17. Observability
(`07-deployment/observability-and-alerts.md:9-170`, `05-performance/load-and-observability.md:56-196`)
- **Langfuse Cloud (D-72):** Free tier, `trace_id=run_id`, `session_id=chat_id`, opaque `user_id`; pre-export redaction (emails, tokens, secrets); 5s timeout, drop-on-error; PG is billing authority.
- **Logs (OBS-1):** `structlog` JSON `stdout` (`local` `50m x 5`); `ts,level,service,instance_id,event,request_id,user_id,run_id,chat_id,phase/stage,provider/model/fallback_from,duration_ms,cost_usd/tokens,error_code/error_id`; scrub prose/secrets/tokens/emails/raw IPs (`ip_hash`).
- **Metrics (OBS-2, D-73):** Internal `/metrics` (`api:9090`, `worker:9091`; no VPS Prom/Grafana; bounded enum labels): `wk_http_*`, `wk_sse_*`, `wk_stream_selftest_ok`, `wk_auth_*`, `wk_runs_*`, `wk_run_*`, `wk_llm_*`, `wk_daily_spend_usd`, `wk_spend_capped`, `wk_wiki_*`, `wk_tavily_fallback_total`, `wk_collection_*`, `wk_article_reuse_total`, `wk_retrieval_duration_seconds`, `wk_db_pool_*`, `wk_notifications_total`, `wk_email_outbox_backlog`(TBD C-5), `wk_maintenance_job_last_success_timestamp`, `wk_invariant_violations_total`.
- **Alerts (OPS-3, D-73):** 60s leader PG evaluator (15m Crit/2h Warn)->`OPS_WEBHOOK_URL`+`OPS_ALERT_EMAIL`, external `/readyz`(<14d cert), `HEARTBEAT_URL`(>3m), `BACKUP_HEARTBEAT_URL`(>26h), disk cron(>80/90%). Crit: ServiceDown, WorkerHeartbeatMissed, InvariantViolation, GlobalSpendCapHit, HighRunFailureRate(>5%/15m), WikimediaBlockedOr403, SseLagOrListenDown, DbPoolNearSaturation(>95%), MaintenanceJobMissed, DiskSpaceLow, BackupMissed. Warn: GlobalSpendCapApproaching, ProviderFallbackSustained, TavilyFallbackHigh, stream_selftest_failed, EmailOutboxStalled, RegistrationSurge(>50/h), RunCostCapSpike.


## 18. Testing & Evals
(`06-evals-tests/test-strategy.md:5-90`, `eval-design.md:13-126`, `eval-skill-spec.md:5-103`)
- **Pyramid & CI:** *Merge:* Unit(`pytest`+`hypothesis`), Int(`testcontainers`+`respx`), Contract(`schemathesis`+SSE), Offline graph(fake LLM+cassettes), FE(`vitest`+TL+MSW 2), E2E(`playwright`+Mailpit+`axe-core`, Chromium PR/3 nightly, 0 WCAG AA & 0 CSP), Smoke evals(~10 cassettes). Coverage >=85% (`agent/`,`indexing/`,`retrieval/`,`llm/`,`auth/`); **100% branch** (`validator.py`,`ledger.py`). *Nightly/release:* Fault injection (404/5xx/429, fallback, `kill -9`, crash loop, SMTP down, disconnect, purge, 3h expiry+reminder, REL-5, cancel); Load(`locust` S1–S7: M4 launch, M6 >cap 10); Full eval(57->150).
- **Eval harness & `/eval` (`06-evals-tests/eval-skill-spec.md`):** `evals/plan.py` (`--max-cost 5.00`), `evals/run.py` (empty PG+Mailpit -> `bundle.json`+`deterministic.json`), `evals/judge_batches.py` (batches of 5), `--judges 3` Claude subagents (max 2 concurrent, blind, D-18, rubric `eval-design.md:45-78`), `evals/report.py` (10k bootstrap 95% CI, paired diff, gates). Calibration: `/eval-label` 20 cases (`>=85%`, `kappa>=0.7`, D-60). Regression `--offline`, progressive `--live` (D-59).
- **Gates:** M1/M11/M15 `100%`, M7 `0`; Detailed/Fast: M2 `>=0.92/0.85`, M3 `>=0.90/0.85`, M5 `>=0.85/0.75`, M9 R `>=0.90/0.80` P `>=0.85`, M12 `>=0.95`. `Q=0.35*M2+0.15*M3+0.15*M4+0.25*M5+0.10*M8`. E1–E7 lock fast flags, retrieval, presets, judge loop, chunk size.
