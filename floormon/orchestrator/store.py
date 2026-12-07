"""Where a run is written down.  FileStore writes the whole record to a temporary file and swaps it in, so a kill in the middle leaves the
old record or the new one and never half of one.  A PostgreSQL store with the same four methods comes later (the tables are not made here)."""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Protocol

_ID = re.compile(r"[0-9a-f]{16}")
_EVENT = re.compile(r"[A-Za-z0-9_.:-]{1,80}")


class RunStore(Protocol):
    def load(self, run_id: str) -> dict | None: ...
    def save(self, run: dict) -> None: ...
    def find_by_event(self, event_id: str) -> str | None: ...
    def all_ids(self) -> list[str]: ...


class MemoryStore:
    def __init__(self) -> None:
        self._runs: dict[str, dict] = {}

    def load(self, run_id: str) -> dict | None:
        found = self._runs.get(run_id)
        return copy.deepcopy(found) if found else None

    def save(self, run: dict) -> None:
        self._runs[run["run_id"]] = copy.deepcopy(run)

    def find_by_event(self, event_id: str) -> str | None:
        return next((r["run_id"] for r in self._runs.values() if r["event_id"] == event_id), None)

    def all_ids(self) -> list[str]:
        return sorted(self._runs)


class FileStore:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    def _path(self, run_id: str) -> Path:
        if not isinstance(run_id, str) or not _ID.fullmatch(run_id):
            raise ValueError("bad_run_id")
        return self.folder / f"{run_id}.json"

    def load(self, run_id: str) -> dict | None:
        path = self._path(run_id)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def save(self, run: dict) -> None:
        path = self._path(run["run_id"])
        fd, tmp = tempfile.mkstemp(dir=self.folder, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(run, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)

    def find_by_event(self, event_id: str) -> str | None:
        for run_id in self.all_ids():
            run = self.load(run_id)
            if run and run["event_id"] == event_id:
                return run_id
        return None

    def all_ids(self) -> list[str]:
        return sorted(p.stem for p in self.folder.glob("*.json") if _ID.fullmatch(p.stem))
