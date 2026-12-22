"""Service-wide switches that operators and the spend cap set in ``service_flags``."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

SET_FLAG_SQL = """
    INSERT INTO service_flags (key, value, updated_at)
    VALUES (%s, %s::jsonb, now())
    ON CONFLICT (key) DO UPDATE
        SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at
"""


@dataclass(frozen=True, slots=True)
class ServiceFlags:
    spend_capped: bool = False
    admission_paused: bool = False
    registration_mode: str = "open"
    captcha_enabled: bool = True


async def get_service_flags(conn: AsyncConnection[Any]) -> ServiceFlags:
    cur = await conn.execute(
        """
        SELECT key, value
        FROM service_flags
        WHERE key IN ('spend_capped', 'admission_paused', 'registration_mode', 'captcha_enabled')
        """
    )
    flags = {row["key"]: row["value"] for row in await cur.fetchall()}
    return ServiceFlags(
        spend_capped=bool(flags.get("spend_capped", False)),
        admission_paused=bool(flags.get("admission_paused", False)),
        registration_mode=str(flags.get("registration_mode", "open")),
        captcha_enabled=bool(flags.get("captcha_enabled", True)),
    )


async def set_service_flag(conn: AsyncConnection[Any], key: str, value: Any) -> None:
    await conn.execute(SET_FLAG_SQL, (key, json.dumps(value)))
