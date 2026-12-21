"""Prometheus metrics catalogue (OBS-2, 05-performance/load-and-observability.md)."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram, start_http_server

# API, streaming & auth
wk_http_requests_total = Counter(
    "wk_http_requests_total",
    "Total HTTP requests handled",
    ["route", "method", "status_class"],
)
wk_http_request_duration_seconds = Histogram(
    "wk_http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["route", "method"],
)
wk_sse_connections_active = Gauge(
    "wk_sse_connections_active",
    "Active open SSE connections",
    ["stream_type"],
)
wk_sse_reconnects_total = Counter(
    "wk_sse_reconnects_total",
    "Total SSE reconnects",
    ["stream_type", "reason"],
)
wk_sse_event_lag_seconds = Histogram(
    "wk_sse_event_lag_seconds",
    "Lag between run_events.created_at and SSE socket write",
    ["stream_type"],
)
wk_sse_listen_connected = Gauge(
    "wk_sse_listen_connected",
    "1 if Postgres LISTEN connection is active",
    ["process"],
)
wk_stream_selftest_ok = Gauge(
    "wk_stream_selftest_ok",
    "1 if startup reverse-proxy streaming self-test passed",
)
wk_auth_events_total = Counter(
    "wk_auth_events_total",
    "Authentication and registration events",
    ["action"],
)

# Run lifecycle, queue & budgets
wk_runs_submitted_total = Counter(
    "wk_runs_submitted_total",
    "Run submission outcomes",
    ["mode", "interactive", "outcome"],
)
wk_runs_active = Gauge(
    "wk_runs_active",
    "Currently running runs",
    ["mode"],
)
wk_runs_queued = Gauge(
    "wk_runs_queued",
    "Currently queued runs",
    ["queued_reason"],
)
wk_runs_awaiting_clarification = Gauge(
    "wk_runs_awaiting_clarification",
    "Runs currently awaiting user clarification",
)
wk_runs_terminal_total = Counter(
    "wk_runs_terminal_total",
    "Terminal runs by mode, status, and end_reason",
    ["mode", "status", "end_reason"],
)
wk_run_active_duration_seconds = Histogram(
    "wk_run_active_duration_seconds",
    "Active execution duration excluding queue and pause time",
    ["mode", "revised"],
)
wk_run_queue_wait_seconds = Histogram(
    "wk_run_queue_wait_seconds",
    "Time spent queued before admission",
    ["mode", "queued_reason"],
)
wk_run_first_event_seconds = Histogram(
    "wk_run_first_event_seconds",
    "Time from admission to first event",
    ["mode"],
)
wk_run_stage_duration_seconds = Histogram(
    "wk_run_stage_duration_seconds",
    "Duration of individual pipeline phases",
    ["mode", "phase"],
)
wk_run_budget_used = Histogram(
    "wk_run_budget_used",
    "Per-run NFR-3 budget consumption",
    ["mode", "kind"],
)
wk_run_resumes_total = Counter(
    "wk_run_resumes_total",
    "Run resumes by reason",
    ["reason"],
)

# LLM, embeddings, Wikipedia & Tavily
wk_llm_calls_total = Counter(
    "wk_llm_calls_total",
    "LLM calls by provider, model, stage, outcome",
    ["provider", "model", "stage", "outcome"],
)
wk_llm_call_duration_seconds = Histogram(
    "wk_llm_call_duration_seconds",
    "LLM call duration in seconds",
    ["provider", "model", "stage"],
)
wk_llm_tokens_total = Counter(
    "wk_llm_tokens_total",
    "LLM tokens across 5 mutually exclusive token categories",
    ["provider", "model", "stage", "token_kind"],
)
wk_llm_cost_usd_total = Counter(
    "wk_llm_cost_usd_total",
    "Settled LLM cost in USD",
    ["provider", "model", "stage", "mode"],
)
wk_llm_fallbacks_total = Counter(
    "wk_llm_fallbacks_total",
    "Cross-provider LLM fallbacks",
    ["stage", "from_model", "to_model", "reason"],
)
wk_llm_circuit_open = Gauge(
    "wk_llm_circuit_open",
    "1 when per-process circuit breaker is open",
    ["provider", "model"],
)
wk_daily_spend_usd = Gauge(
    "wk_daily_spend_usd",
    "Global daily LLM spend progress in USD",
    ["kind"],
)
wk_spend_capped = Gauge(
    "wk_spend_capped",
    "1 when service_flags.spend_capped is active",
)
wk_wiki_requests_total = Counter(
    "wk_wiki_requests_total",
    "Wikimedia requests by op and status class",
    ["op", "status_class"],
)
wk_wiki_limiter_wait_seconds = Histogram(
    "wk_wiki_limiter_wait_seconds",
    "Wait time inside the shared Postgres Wikimedia limiter",
    ["op"],
)
wk_wiki_permits_in_use = Gauge(
    "wk_wiki_permits_in_use",
    "Active Wikimedia concurrency permits (0..3)",
)
wk_wiki_blocked = Gauge(
    "wk_wiki_blocked",
    "1 when Wikimedia global backoff is active",
)
wk_tavily_fallback_total = Counter(
    "wk_tavily_fallback_total",
    "Tavily fallback search invocations",
    ["outcome"],
)
wk_collection_articles_total = Gauge(
    "wk_collection_articles_total",
    "Shared collection articles by status",
    ["status"],
)
wk_article_reuse_total = Counter(
    "wk_article_reuse_total",
    "Collection article reuse vs fetch outcomes",
    ["outcome"],
)
wk_retrieval_duration_seconds = Histogram(
    "wk_retrieval_duration_seconds",
    "Retrieval duration in seconds",
    ["strategy"],
)

# Postgres, notifications & maintenance
wk_db_pool_connections = Gauge(
    "wk_db_pool_connections",
    "Postgres pool connection counts",
    ["process", "pool", "state"],
)
wk_db_pool_wait_seconds = Histogram(
    "wk_db_pool_wait_seconds",
    "Postgres pool connection acquisition wait",
    ["process", "pool"],
)
wk_notifications_total = Counter(
    "wk_notifications_total",
    "Run completion notification outcomes",
    ["outcome"],
)
wk_notification_delivery_seconds = Histogram(
    "wk_notification_delivery_seconds",
    "Finish-to-delivery latency",
    ["channel"],
)
wk_email_outbox_backlog = Gauge(
    "wk_email_outbox_backlog",
    "Outbound email queue backlog by status (D-79 C-5)",
    ["status"],
)
wk_maintenance_job_last_success_timestamp = Gauge(
    "wk_maintenance_job_last_success_timestamp",
    "Unix timestamp of last successful maintenance leader job",
    ["job"],
)
wk_invariant_violations_total = Counter(
    "wk_invariant_violations_total",
    "Detected invariant violations I1..I11",
    ["invariant"],
)


def start_metrics_server(port: int, addr: str = "0.0.0.0") -> None:  # noqa: S104
    """Expose Prometheus /metrics on an internal-only port (9090 api / 9091 worker)."""
    start_http_server(port=port, addr=addr)
