"""Announcements IT puts on the staff page ("accounting has no internet, we are on it").

Short plain text with an end time; it disappears by itself.  Kept in one JSON
file.  Staff see the text, whether it is a fault, and the times — never who wrote
it.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from floormon.work.triage import clean

log = logging.getLogger(__name__)

LEVELS = ("problem", "info")
TEXT_MAX = 300
SHOWN_AT_ONCE = 5
HOURS_MAX = 168
KEPT = 200


class BoardError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Board:
    def __init__(self, path: Path | None, *, clock: Callable[[], datetime] = _now) -> None:
        self.path = path                       # None keeps it in memory
        self._clock = clock
        self._lock = threading.RLock()
        self._items: list[dict] = []
        self._next = 1
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            items = data["items"]
            for row in items:
                if (type(row["id"]) is not int or row["level"] not in LEVELS
                        or not isinstance(row["text"], str) or not isinstance(row["by"], str)):
                    raise ValueError("row")
                datetime.fromisoformat(row["at"])
                datetime.fromisoformat(row["until"])
                if row["ended_at"]:
                    datetime.fromisoformat(row["ended_at"])
            self._items = list(items)
            self._next = max([int(data["next"])] + [r["id"] + 1 for r in items])
        except (OSError, ValueError, TypeError, KeyError):
            log.error("board: the announcements are damaged; they were set aside")
            try:
                os.replace(self.path, self.path.with_name(self.path.name + ".unreadable"))
            except OSError:
                pass

    def _save(self, items: list[dict], upcoming: int) -> None:
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                staging = self.path.with_name(self.path.name + ".tmp")
                staging.write_text(json.dumps({"items": items, "next": upcoming}, ensure_ascii=False,
                                              indent=1), encoding="utf-8")
                os.replace(staging, self.path)
            except OSError:
                raise BoardError("cannot_save", 500) from None
        self._items, self._next = items, upcoming

    def _live(self, row: dict) -> bool:
        return not row["ended_at"] and datetime.fromisoformat(row["until"]) > self._clock()

    def listed(self) -> list[dict]:
        """For IT: what staff see now first, then what is over."""
        with self._lock:
            rows = [{**r, "live": self._live(r)} for r in self._items]
        rows.sort(key=lambda r: (not r["live"], -r["id"]))
        return rows[:30]

    def current(self) -> list[dict]:
        """For staff: the live ones, faults first, newest first."""
        with self._lock:
            rows = [r for r in self._items if self._live(r)]
        rows.sort(key=lambda r: (r["level"] != "problem", -r["id"]))
        return [{k: r[k] for k in ("id", "level", "text", "at", "until")} for r in rows]

    def post(self, actor: str, text: object, level: object, hours: object) -> int:
        if level not in LEVELS or type(hours) is not int or not 1 <= hours <= HOURS_MAX:
            raise BoardError("bad_request")
        if not isinstance(text, str):
            raise BoardError("bad_request")
        if len(text) > TEXT_MAX:
            raise BoardError("too_long")
        said = clean(text, TEXT_MAX, lines=True)
        if not said:
            raise BoardError("text_required")
        with self._lock:
            if sum(self._live(r) for r in self._items) >= SHOWN_AT_ONCE:
                raise BoardError("too_many", 409)
            now = self._clock()
            row = {"id": self._next, "level": level, "text": said, "by": actor, "at": now.isoformat(),
                   "until": (now + timedelta(hours=hours)).isoformat(), "ended_at": ""}
            self._save((self._items + [row])[-KEPT:], self._next + 1)
            return row["id"]

    def end(self, number: int) -> None:
        with self._lock:
            found = next((r for r in self._items if r["id"] == number and self._live(r)), None)
            if found is None:
                raise BoardError("not_found", 404)
            ended = {**found, "ended_at": self._clock().isoformat()}
            self._save([ended if r is found else r for r in self._items], self._next)
