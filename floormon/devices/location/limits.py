"""A rate limit that keeps addresses only in memory, only as long as the window, and never writes them down."""
from __future__ import annotations

import threading
import time
from typing import Callable


class RateLimit:
    def __init__(self, per_address: int = 5, per_outlet: int = 30, window_sec: float = 300.0, clock: Callable[[], float] = time.monotonic) -> None:
        self._a, self._o, self._w, self._clock = per_address, per_outlet, window_sec, clock
        self._seen: dict[str, list[float]] = {}
        self._outlets: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, address: str, outlet: str) -> bool:
        now = self._clock()
        with self._lock:
            mine = [t for t in self._seen.get(address, []) if now - t < self._w]
            there = [t for t in self._outlets.get(outlet, []) if now - t < self._w]
            ok = len(mine) < self._a and len(there) < self._o
            if ok:
                mine.append(now)
                there.append(now)
            self._seen[address], self._outlets[outlet] = mine, there
            for table in (self._seen, self._outlets):           # nothing is kept for an address that has gone quiet
                for key in [k for k, v in table.items() if not v or now - v[-1] >= self._w]:
                    table.pop(key, None)
                while len(table) > 2000:
                    table.pop(next(iter(table)))
            return ok
