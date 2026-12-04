"""Versioned configuration: every change is a new version, any version can be brought back, each is audited.

A configuration has a name (``notify``, ``lan`` ...) and a registered check that its values must pass.
``put`` writes version N+1 (nothing is written when nothing changed), ``history`` lists them, ``diff``
says what differs between two, and ``rollback`` makes a NEW version that holds an old one's values, so
the history only ever grows (the last KEEP versions are kept).  Secrets do not belong here: a key whose
name says password, secret, token or key is refused, because a version is kept for a long time and
shown in diffs.  Files are written to a temporary name and renamed.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

KEEP = 50
NAME = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
SECRETISH = re.compile(r"(?i)(pass(word|wd)?|secret|token|api[_-]?key|private[_-]?key|credential)")
DATA_MAX = 64 * 1024


class ConfigError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _flat(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            out.update(_flat(item, f"{prefix}{key}." if isinstance(item, dict) else f"{prefix}{key}"))
        return out
    return {prefix.rstrip("."): value}


class ConfigStore:
    def __init__(self, folder: Path, *, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 audit: Callable[..., None] = lambda event, **fields: None) -> None:
        self._dir = Path(folder)
        self._now = clock
        self._audit = audit
        self._lock = threading.RLock()
        self._checks: dict[str, Callable[[dict], dict]] = {}

    def register(self, name: str, check: Callable[[dict], dict]) -> None:
        if not NAME.match(name):
            raise ConfigError("bad_name")
        self._checks[name] = check

    def names(self) -> list[str]:
        return sorted(self._checks)

    # ── reading ─────────────────────────────────────────────────────────────

    def _folder(self, name: object) -> Path:
        if not isinstance(name, str) or not NAME.match(name) or name not in self._checks:
            raise ConfigError("unknown_config", 404)
        return self._dir / name

    def _versions(self, name: str) -> list[int]:
        folder = self._folder(name)
        found = []
        if folder.is_dir():
            for entry in folder.iterdir():
                match = re.fullmatch(r"v(\d{6})\.json", entry.name)
                if match:
                    found.append(int(match.group(1)))
        return sorted(found)

    def _read(self, name: str, version: int) -> dict:
        try:
            row = json.loads((self._folder(name) / f"v{int(version):06d}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            raise ConfigError("unknown_version", 404) from None
        if not isinstance(row, dict) or not isinstance(row.get("data"), dict):
            raise ConfigError("damaged_version", 500)
        return row

    def get(self, name: str) -> dict | None:
        """The newest values, or None if nothing was ever saved."""
        with self._lock:
            versions = self._versions(name)
            return self._read(name, versions[-1])["data"] if versions else None

    def history(self, name: str) -> list[dict]:
        with self._lock:
            rows = []
            for v in reversed(self._versions(name)):
                row = self._read(name, v)
                rows.append({"version": v, "at": row["at"], "by": row["by"], "note": row["note"], "from": row.get("from")})
            return rows

    def diff(self, name: str, a: int, b: int) -> dict:
        with self._lock:
            before, after = _flat(self._read(name, a)["data"]), _flat(self._read(name, b)["data"])
        return {"added": {k: after[k] for k in after.keys() - before.keys()},
                "removed": {k: before[k] for k in before.keys() - after.keys()},
                "changed": {k: {"from": before[k], "to": after[k]} for k in before.keys() & after.keys() if before[k] != after[k]}}

    # ── writing ─────────────────────────────────────────────────────────────

    def _write(self, name: str, data: dict, by: str, note: str, source: int | None) -> int:
        folder = self._folder(name)
        folder.mkdir(parents=True, exist_ok=True)
        versions = self._versions(name)
        number = (versions[-1] if versions else 0) + 1
        row = {"version": number, "at": self._now().isoformat(), "by": str(by)[:64], "note": str(note)[:200], "from": source, "data": data}
        target = folder / f"v{number:06d}.json"
        staging = target.with_name(target.name + ".new")
        staging.write_text(json.dumps(row, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(staging, target)
        for old in versions[: max(0, len(versions) + 1 - KEEP)]:
            (folder / f"v{old:06d}.json").unlink(missing_ok=True)
        return number

    def put(self, name: str, data: object, by: str, note: str = "") -> int | None:
        """The new version number, or None when nothing changed.  ConfigError when the values are refused."""
        with self._lock:
            check = self._checks.get(name) if isinstance(name, str) else None
            if check is None:
                raise ConfigError("unknown_config", 404)
            if not isinstance(data, dict) or len(json.dumps(data, default=str)) > DATA_MAX:
                raise ConfigError("bad_values")
            if any(SECRETISH.search(key) for key in _flat(data)):
                raise ConfigError("secret_in_config")
            try:
                clean = check(data)
            except ValueError as exc:
                raise ConfigError(f"refused:{str(exc)[:80]}") from None
            if not isinstance(clean, dict):
                raise ConfigError("bad_values")
            if self.get(name) == clean:
                return None
            number = self._write(name, clean, by, note, None)
            self._audit("config_put", name=name, version=number, by=by)
            return number

    def rollback(self, name: str, version: int, by: str) -> int | None:
        """A new version holding the values of *version* again; None when those are already current."""
        with self._lock:
            old = self._read(name, version)["data"]
            try:
                self._checks[name](old)                    # still has to pass today's check
            except ValueError as exc:
                raise ConfigError(f"refused:{str(exc)[:80]}") from None
            if self.get(name) == old:
                return None
            number = self._write(name, old, by, f"rollback to {int(version)}", int(version))
            self._audit("config_rollback", name=name, version=number, restored=int(version), by=by)
            return number
