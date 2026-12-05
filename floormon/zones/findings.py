"""The latest findings of the two detectors, kept in memory for the page.  A finding seen again only counts up."""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Iterable

KEEP = 100


class Findings:
    def __init__(self, keep: int = KEEP) -> None:
        self._keep = keep
        self._rows: "OrderedDict[tuple, dict]" = OrderedDict()
        self._lock = threading.Lock()

    def add(self, found: Iterable[dict]) -> int:
        new = 0
        with self._lock:
            for row in found:
                key = (row.get("kind"), row.get("subject"), row.get("summary"))
                if key in self._rows:
                    self._rows[key]["count"] = self._rows[key].get("count", 1) + row.get("count", 1)
                    self._rows.move_to_end(key)
                    continue
                self._rows[key] = {**row, "count": row.get("count", 1)}
                new += 1
            while len(self._rows) > self._keep:
                self._rows.popitem(last=False)
        return new

    def latest(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return list(reversed(list(self._rows.values())))[:limit]
