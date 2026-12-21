"""In-process per-model circuit breaker (llm-providers.md §4, D-68)."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

from wikiwoowoo.core.metrics import wk_llm_circuit_open


class CircuitBreaker:
    """Sliding-window circuit breaker: 3 failures in 60 s -> open for 60 s.

    After the open period elapses, allows one half-open probe per open period (a probe that
    never reports back must not block the model for good). If every model in a
    fallback chain is open, ``select_chain`` returns the full chain starting at the
    primary so a transient blip cannot self-lock.
    """

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        window_seconds: float = 60.0,
        open_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._failure_threshold = max(1, failure_threshold)
        self._window_seconds = window_seconds
        self._open_seconds = open_seconds
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}
        self._opened_until: dict[str, float] = {}

    @staticmethod
    def _split_labels(model_spec: str) -> tuple[str, str]:
        if ":" in model_spec:
            prov, name = model_spec.split(":", 1)
            return prov, name
        return "unknown", model_spec

    def _prune_failures(self, model_spec: str, now: float) -> deque[float]:
        bucket = self._failures.setdefault(model_spec, deque())
        cutoff = now - self._window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return bucket

    def is_open(self, model_spec: str) -> bool:
        """Return True if the breaker should currently skip ``model_spec``."""
        opened_until = self._opened_until.get(model_spec)
        return opened_until is not None and self._clock() < opened_until

    def allow_attempt(self, model_spec: str) -> bool:
        """Check and reserve a half-open probe slot if the open period just elapsed."""
        now = self._clock()
        opened_until = self._opened_until.get(model_spec)
        if opened_until is None:
            return True
        if now < opened_until:
            return False
        self._opened_until[model_spec] = now + self._open_seconds
        return True

    def record_success(self, model_spec: str) -> None:
        """Reset failure tracking and close the circuit."""
        self._failures.pop(model_spec, None)
        self._opened_until.pop(model_spec, None)
        prov, name = self._split_labels(model_spec)
        wk_llm_circuit_open.labels(provider=prov, model=name).set(0)

    def record_failure(self, model_spec: str) -> bool:
        """Record a transient failure; returns True if the circuit is now open."""
        now = self._clock()
        was_open = model_spec in self._opened_until
        bucket = self._prune_failures(model_spec, now)
        bucket.append(now)

        if was_open or len(bucket) >= self._failure_threshold:
            self._opened_until[model_spec] = now + self._open_seconds
            prov, name = self._split_labels(model_spec)
            wk_llm_circuit_open.labels(provider=prov, model=name).set(1)
            return True
        return False

    def select_chain(self, chain: list[str]) -> list[str]:
        """Filter out open circuits; bypass if EVERY model in the chain is open."""
        if not chain:
            return []
        candidates = [spec for spec in chain if self.allow_attempt(spec)]
        if not candidates:
            # Anti-self-lock: bypass and try primary once (then remaining in order).
            return list(chain)
        return candidates
