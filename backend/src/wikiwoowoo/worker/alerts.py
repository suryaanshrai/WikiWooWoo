"""Leader-side PG alert evaluator (OPS-3, D-73): fires webhook/email, pings HEARTBEAT_URL."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import structlog
from psycopg import AsyncConnection

from wikiwoowoo.core.config import Settings
from wikiwoowoo.db.repos.service_flags import get_service_flags
from wikiwoowoo.worker.emails import SendEmailFn, send_direct_operator_alert

logger = structlog.get_logger(__name__)

CRITICAL_COOLDOWN_S = 15 * 60
WARN_COOLDOWN_S = 2 * 3600


@dataclass(frozen=True)
class Alert:
    name: str
    severity: str  # "critical" | "warn"
    summary: str
    details: dict[str, Any]


async def evaluate_alerts(conn: AsyncConnection[Any], settings: Settings) -> list[Alert]:
    """Return alerts currently firing, derived from Postgres state only."""
    out: list[Alert] = []

    row = await (
        await conn.execute(
            "SELECT count(*) FILTER (WHERE last_seen_at > now() - interval '60 seconds')::int"
            " AS live, count(*)::int AS total FROM worker_heartbeats"
            " WHERE last_seen_at > now() - interval '1 day'"
        )
    ).fetchone()
    if row and row["total"] > 0 and row["live"] == 0:
        out.append(Alert("WorkerHeartbeatMissed", "critical", "No worker heartbeat in 60s.", {}))

    flags = await get_service_flags(conn)
    sp = await (
        await conn.execute(
            "SELECT spent_usd, reserved_usd FROM daily_spend WHERE day = %s",
            (datetime.now(UTC).date(),),
        )
    ).fetchone()
    used = Decimal(sp["spent_usd"] + sp["reserved_usd"]) if sp else Decimal(0)
    cap = settings.GLOBAL_DAILY_SPEND_CAP_USD
    if flags.spend_capped:
        out.append(Alert("GlobalSpendCapHit", "critical", "Global daily spend cap reached.", {}))
    elif used >= cap * Decimal("0.8"):
        out.append(
            Alert(
                "GlobalSpendCapApproaching",
                "warn",
                "Daily spend above 80% of cap.",
                {"used_usd": str(used), "cap_usd": str(cap)},
            )
        )

    row = await (
        await conn.execute(
            """
            SELECT count(*) FILTER (WHERE status = 'failed')::int AS failed,
                   count(*)::int AS total
            FROM runs
            WHERE finished_at > now() - interval '15 minutes'
              AND status IN ('completed','completed_with_gaps','failed')
            """
        )
    ).fetchone()
    if row and row["total"] >= 10 and row["failed"] / row["total"] > 0.05:
        out.append(
            Alert(
                "HighRunFailureRate",
                "critical",
                "More than 5% of runs failed in the last 15 minutes.",
                {"failed": row["failed"], "total": row["total"]},
            )
        )

    row = await (
        await conn.execute(
            "SELECT count(*)::int AS n FROM users WHERE created_at > now() - interval '1 hour'"
        )
    ).fetchone()
    if row and row["n"] > 50:
        out.append(
            Alert("RegistrationSurge", "warn", "More than 50 registrations/hour.", dict(row))
        )
    return out


class AlertNotifier:
    """Per-name cooldown de-duplication around ``send_direct_operator_alert``."""

    def __init__(self, settings: Settings, send_fn: SendEmailFn | None = None) -> None:
        self._settings = settings
        self._send_fn = send_fn
        self._last: dict[str, float] = {}

    async def notify(self, alerts: list[Alert]) -> list[str]:
        sent: list[str] = []
        now = time.monotonic()
        firing = {a.name for a in alerts}
        for gone in set(self._last) - firing:
            del self._last[gone]
        for a in alerts:
            cd = CRITICAL_COOLDOWN_S if a.severity == "critical" else WARN_COOLDOWN_S
            if now - self._last.get(a.name, -1e9) < cd:
                continue
            self._last[a.name] = now
            await send_direct_operator_alert(
                self._settings,
                alert_name=a.name,
                summary=a.summary,
                details=a.details,
                send_fn=self._send_fn,
            )
            sent.append(a.name)
        return sent


async def ping_heartbeat(url: str) -> bool:
    """GET the external dead-man's-switch URL (HEARTBEAT_URL)."""
    if not url:
        return False
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            (await client.get(url)).raise_for_status()
        return True
    except Exception as exc:
        logger.warning("heartbeat_ping_failed", error=type(exc).__name__)
        return False
