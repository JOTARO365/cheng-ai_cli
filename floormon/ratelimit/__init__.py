"""Limits in front of the model (SEC-6, T-35): a budget per user, per address and per department, and one circuit breaker per provider.

Both are plain counters in memory (they start empty after a restart; that is a known limit).  The clock is passed in so tests do not wait.
A refusal says how long to wait; a breaker that is open says so and lets the caller fall back to what needs no model (rules, alerts, playbooks)."""
from __future__ import annotations

import threading
import time
from typing import Callable

KEYS_MAX = 10000                                   # a flood of new names cannot grow the table without end


class Limited(Exception):
    def __init__(self, scope: str, retry_after: int) -> None:
        super().__init__(scope)
        self.scope, self.retry_after = scope, max(1, int(retry_after))


class Limiter:
    """Fixed-size sliding window per (scope, key).  `limits` = {scope: (count, seconds)}."""

    def __init__(self, limits: dict[str, tuple[int, int]], clock: Callable[[], float] = time.monotonic) -> None:
        self._limits, self._clock = dict(limits), clock
        self._hits: dict[tuple[str, str], list[float]] = {}
        self._lock = threading.Lock()

    def check(self, **who: str) -> None:
        """Raise Limited if any of user=/ip=/dept= is over its budget; a call that is refused is not counted, one that passes is counted in every scope."""
        now = self._clock()
        with self._lock:
            keys = [(scope, str(value)[:100]) for scope, value in who.items() if scope in self._limits and value]
            for scope, key in keys:
                count, span = self._limits[scope]
                recent = [t for t in self._hits.get((scope, key), []) if now - t < span]
                self._hits[(scope, key)] = recent
                if len(recent) >= count:
                    raise Limited(scope, span - (now - recent[0]) + 0.999)
            for scope, key in keys:
                self._hits[(scope, key)].append(now)
            if len(self._hits) > KEYS_MAX:
                self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] < self._limits[k[0]][1]}
                if len(self._hits) > KEYS_MAX:
                    raise Limited("table_full", 5)


class Breaker:
    """Opens after `fail_limit` failures in a row; after `cool_off` seconds one trial call is let through (half open); a success closes it."""

    def __init__(self, fail_limit: int = 5, cool_off: int = 60, clock: Callable[[], float] = time.monotonic) -> None:
        self._limit, self._cool, self._clock = fail_limit, cool_off, clock
        self._state: dict[str, dict] = {}
        self._lock = threading.Lock()

    def allow(self, provider: str) -> None:
        with self._lock:
            s = self._state.get(provider)
            if not s or s["fails"] < self._limit:
                return
            wait = self._cool - (self._clock() - s["since"])
            if wait > 0 or s["trial"]:
                raise Limited("provider_" + provider, wait if wait > 0 else self._cool)
            s["trial"] = True

    def done(self, provider: str, ok: bool) -> None:
        with self._lock:
            if ok:
                self._state.pop(provider, None)
                return
            s = self._state.setdefault(provider, {"fails": 0, "since": 0.0, "trial": False})
            s["fails"] += 1
            s["trial"] = False
            if s["fails"] >= self._limit:
                s["since"] = self._clock()

    def is_open(self, provider: str) -> bool:
        s = self._state.get(provider)
        return bool(s and s["fails"] >= self._limit)
