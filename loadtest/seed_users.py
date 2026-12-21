"""Seed N verified load-test users (loadN@example.test) directly in Postgres.

Usage (from backend/): uv run python ../loadtest/seed_users.py [N]
Env: WK_LOAD_DB_URL (default: the e2e fake-backend DB), WK_LOAD_PASSWORD.
"""

from __future__ import annotations

import os
import sys

import psycopg

from wikiwoowoo.auth.passwords import hash_password
from wikiwoowoo.core.ids import new_uuid7

URL = os.environ.get(
    "WK_LOAD_DB_URL", "postgresql://wk_dev:wk_dev_password@127.0.0.1:5432/wikiwoowoo_e2e"
)
PASSWORD = os.environ.get("WK_LOAD_PASSWORD", "LoadTestPassphrase123!")

if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    pw = hash_password(PASSWORD)
    with psycopg.connect(URL, autocommit=True) as c:
        for i in range(n):
            c.execute(
                "INSERT INTO users (id, email, email_verified_at, password_hash, status,"
                " daily_run_quota) VALUES (%s, %s, now(), %s, 'active', 100000)"
                " ON CONFLICT (email) DO NOTHING",
                (new_uuid7(), f"load{i}@example.test", pw),
            )
    print(f"seeded {n} users (password from WK_LOAD_PASSWORD or the default)")
