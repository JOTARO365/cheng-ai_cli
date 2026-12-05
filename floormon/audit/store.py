"""The last runs and the asset list they build (the fm_asset of AF 5.19), in one JSON file written in one piece.
Contains a map of the network and its weak points, so it is for IT only and the file is not served."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

RUNS_KEPT = 20


class AuditStore:
    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._runs: list[dict] = []
        self._assets: dict[str, dict] = {}
        if path and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self._runs, self._assets = list(data.get("runs", [])), dict(data.get("assets", {}))
            except (OSError, ValueError, AttributeError):
                self._runs, self._assets = [], {}

    def last(self) -> dict | None:
        with self._lock:
            return self._runs[-1] if self._runs else None

    def runs(self) -> list[dict]:
        with self._lock:
            return [{"at": r["at"], "hosts_seen": r["hosts_seen"], "worst": r["worst"], "findings": len(r["findings"])} for r in self._runs]

    def assets(self) -> list[dict]:
        with self._lock:
            return sorted(self._assets.values(), key=lambda a: a["ip"])

    def add(self, report: dict) -> None:
        with self._lock:
            for a in report["assets"]:
                old = self._assets.get(a["mac"])
                self._assets[a["mac"]] = {**a, "first_seen": old["first_seen"] if old else a["last_seen"]}
            self._runs = (self._runs + [report])[-RUNS_KEPT:]
            self._write()

    def _write(self) -> None:
        if not self._path:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"runs": self._runs, "assets": self._assets}, fh)
        os.replace(tmp, self._path)
