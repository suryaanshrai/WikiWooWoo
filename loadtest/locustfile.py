# ruff: noqa: E501, S311
"""Locust scenarios S1-S7 (docs/05-performance/load-and-observability.md section 2).

Select a scenario by class name:  locust -f loadtest/locustfile.py -H http://127.0.0.1:18080 S1Steady
Users are pre-seeded with seed_users.py (load0..loadN-1@example.test). Env: WK_LOAD_USERS (pool size),
WK_LOAD_PASSWORD. Faults that need operator action are marked "OPERATOR" in each docstring: they
cannot be produced from HTTP alone (stub toggles, kill -9, purge CLI), so they are driven by hand
or by the VPS runbook while the HTTP load below runs.
"""

from __future__ import annotations

import itertools
import json
import os
import random
import uuid

import gevent
from locust import HttpUser, between, task

POOL = int(os.environ.get("WK_LOAD_USERS", "30"))
PASSWORD = os.environ.get("WK_LOAD_PASSWORD", "LoadTestPassphrase123!")
_idx = itertools.count()
QUESTIONS = [
    "Who was Alan Turing?",
    "How does photosynthesis work?",
    "Compare the Roman and Han empires.",
    "What caused the 2008 financial crisis?",
]


def parse_sse(resp, stop_on=None, max_lines=400):
    """Yield (event, data) from a streaming response; stop after ``stop_on`` event."""
    ev = None
    for n, raw in enumerate(resp.iter_lines(decode_unicode=True)):
        if n > max_lines:
            return
        if raw is None:
            continue
        if raw.startswith("event:"):
            ev = raw[6:].strip()
        elif raw.startswith("data:") and ev:
            yield ev, raw[5:].strip()
            if ev == stop_on:
                return
            ev = None


class WikiUser(HttpUser):
    abstract = True
    wait_time = between(1, 3)

    def on_start(self) -> None:
        self.email = f"load{next(_idx) % POOL}@example.test"
        self.token = ""
        for _ in range(4):  # SEC-5 login rate limit is per IP: honour Retry-After
            with self.client.post(
                "/v1/auth/login", json={"email": self.email, "password": PASSWORD},
                name="login", catch_response=True,
            ) as r:
                if r.status_code == 429:
                    r.success()
                    gevent.sleep(min(int(r.headers.get("Retry-After", "5")), 30))
                    continue
                if r.ok:
                    self.token = r.json().get("access_token", "")
                break
        self.h = {"Authorization": f"Bearer {self.token}"}

    def submit(self, question=None, request_id=None, mode=None, name="submit"):
        body = {
            "request_id": request_id or uuid.uuid4().hex,
            "question": question or random.choice(QUESTIONS),
            "mode": mode or random.choice(["fast", "detailed"]),
            "interactive": False,
        }
        with self.client.post(
            "/v1/runs", json=body, headers=self.h, name=name, catch_response=True
        ) as resp:
            # 429 (rate/quota) and 409 (request_id conflict) are expected backpressure, not errors.
            if resp.status_code in (200, 201, 409, 429, 503):
                resp.success()
            return resp

    def follow_run(self, run_id: str, ack=True) -> str | None:
        """Read the run SSE to run.finished, then ACK the browser notification."""
        notif = None
        with self.client.get(
            f"/v1/runs/{run_id}/events", headers=self.h, stream=True,
            name="run events", catch_response=True, timeout=120,
        ) as resp:
            if resp.status_code == 429:
                resp.success()  # per-user stream cap is expected under heavy-user load
                return None
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}")
                return None
            for ev, data in parse_sse(resp, stop_on="run.finished"):
                if ev == "run.finished":
                    notif = json.loads(data).get("payload", {}).get("notification_id")
            resp.success()
        if ack and notif:
            gevent.sleep(random.uniform(0.2, 2.0))
            self.client.post(f"/v1/notifications/{notif}/ack", headers=self.h, name="ack")
        return notif

    @task(1)
    def touch_lists(self) -> None:
        self.client.get("/v1/chats", headers=self.h, name="list chats")


class S1Steady(WikiUser):
    """S1: steady state / cap saturation. Normal users submit 1 run; 10% heavy users submit 5."""

    @task(5)
    def research(self) -> None:
        n = 5 if random.random() < 0.1 else 1
        for _ in range(n):
            r = self.submit()
            if r.status_code in (200, 201):
                self.follow_run(r.json()["run_id"])


class S2DupFlood(WikiUser):
    """S2 part A: 20 identical request_id posts (1x201 + 19x200) plus 5 conflicting bodies (409)."""

    @task
    def flood(self) -> None:
        rid = uuid.uuid4().hex
        same = [gevent.spawn(self.submit, "Who was Alan Turing?", rid, "fast", "dup same") for _ in range(20)]
        diff = [gevent.spawn(self.submit, f"Different {i}?", rid, "fast", "dup conflict") for i in range(5)]
        gevent.joinall(same + diff, timeout=30)
        codes = [g.value.status_code for g in same if g.value is not None]
        if codes.count(201) > 1:  # invariant: never more than one new run per request_id
            raise AssertionError(f"duplicate run creation: {codes}")


class S3ColdArticles(WikiUser):
    """S3: cold-article load (unique topics). OPERATOR: make the Wikimedia stub return 429 Retry-After: 8 on 10% of calls from t=3min for 2min."""

    @task
    def cold(self) -> None:
        r = self.submit(f"Explain topic {uuid.uuid4().hex[:8]} in history.", mode="fast")
        if r.status_code in (200, 201):
            self.follow_run(r.json()["run_id"])


class S4ProviderOutage(S1Steady):
    """S4: same HTTP load as S1. OPERATOR: primary LLM stub 429 for 2 min, then 65 s timeouts for 2 min; expect fallback, no failed runs."""


class S5ReconnectStorm(WikiUser):
    """S5: two streams per user and repeated reconnects with Last-Event-ID. OPERATOR: restart api once mid-run."""

    @task
    def storm(self) -> None:
        r = self.submit(mode="detailed")
        if r.status_code not in (200, 201):
            return
        run_id = r.json()["run_id"]
        last = None
        for _ in range(3):
            h = dict(self.h, **({"Last-Event-ID": last} if last else {}))
            with self.client.get(f"/v1/runs/{run_id}/events", headers=h, stream=True,
                                 name="run events (reconnect)", catch_response=True, timeout=30) as resp:
                if resp.status_code != 200:
                    resp.success()
                    return
                for i, raw in enumerate(resp.iter_lines(decode_unicode=True)):
                    if raw and raw.startswith("id:"):
                        last = raw[3:].strip()
                    if i > 6:
                        break
                resp.success()
        self.follow_run(run_id)


class S6PurgeUnderLoad(S1Steady):
    """S6: S1 load. OPERATOR: pre-seed 50k chunks and run the purge job + `article purge` CLI while this runs."""


class S7Soak(S1Steady):
    """S7: 2 h soak at ~70% of cap (use --users ~21 for cap 10). OPERATOR: every 20 min SIGTERM one worker, SIGKILL another, drop SMTP for 10 min."""

    wait_time = between(3, 8)
