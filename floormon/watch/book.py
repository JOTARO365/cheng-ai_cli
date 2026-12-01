"""The list of watched things: kept in a file, looked at now and then, told once.

A thing is reported when it gets worse (fine -> soon -> bad), not again while it
stays so.  A look that hangs (a share that does not answer) is given up on and
does not hold the others.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as TooSlow
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.watch import checks
from floormon.watch.checks import WatchError

log = logging.getLogger(__name__)

ITEMS_MAX = 100
WATCH_SEC = 600.0
LOOK_SEC = 25.0
AT_ONCE = 6
_RANK = {"ok": 0, "unknown": 0, "soon": 1, "bad": 2}


def _now() -> datetime:
    return datetime.now(timezone.utc)


class WatchBook:
    def __init__(self, path: Path | None, *, clock: Callable[[], datetime] = _now,
                 looks: dict | None = None, patience: float = LOOK_SEC) -> None:
        self.path = path                      # None keeps everything in memory
        self._clock = clock
        self._looks = looks or checks.LOOKS
        self._patience = patience
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(max_workers=AT_ONCE, thread_name_prefix="fm-watch")
        self._busy: dict[int, Any] = {}       # looks still running from an earlier round
        self._data: dict | None = None

    # ── what is kept ────────────────────────────────────────────────────────

    def _book(self) -> dict:
        if self._data is None:
            data: Any = {}
            if self.path is not None:
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    data = {}
                except (OSError, ValueError) as exc:
                    log.error("watch: cannot read %s (%s)", self.path, type(exc).__name__)
                    self._keep_aside()
                    data = {}
            items = data.get("items", []) if isinstance(data, dict) else None
            if not isinstance(items, list):           # not a list of ours: keep it too
                log.error("watch: %s is not a list of watched things", self.path)
                self._keep_aside()
                items = []
            kept = []
            for row in items:
                try:
                    kept.append({"id": int(row["id"]), "settings": checks.settings(row["settings"]),
                                 "result": row.get("result"), "told": int(row.get("told", 0)),
                                 "checked_at": str(row.get("checked_at", ""))})
                except (WatchError, KeyError, TypeError, ValueError):
                    log.warning("watch: a damaged entry was left out")
            self._data = {"items": kept}
        return self._data

    def _keep_aside(self) -> None:
        """A file that cannot be read is not written over: it may hold the whole list."""
        try:
            os.replace(self.path, self.path.with_name(self.path.name + ".unreadable"))
        except OSError:
            pass

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            staging = self.path.with_name(self.path.name + ".new")
            staging.write_text(json.dumps(self._book(), ensure_ascii=False, indent=1),
                               encoding="utf-8")
            os.replace(staging, self.path)
        except OSError as exc:
            log.error("watch: cannot save: %s", type(exc).__name__)
            raise WatchError("cannot_save", 500) from None

    def _find(self, number: int) -> dict:
        row = next((r for r in self._book()["items"] if r["id"] == number), None)
        if row is None:
            raise WatchError("not_found", 404)
        return row

    # ── what IT does ────────────────────────────────────────────────────────

    def listed(self) -> dict:
        with self._lock:
            rows = [{"id": r["id"], **r["settings"], "result": r["result"],
                     "checked_at": r["checked_at"]} for r in self._book()["items"]]
        order = {state: n for n, state in enumerate(checks.STATES)}
        rows.sort(key=lambda r: (order.get((r["result"] or {}).get("state", "unknown"), 2),
                                 r["name"].lower()))
        return {"items": rows}

    def add(self, data: object) -> int:
        wanted = checks.settings(data)
        with self._lock:
            items = self._book()["items"]
            if len(items) >= ITEMS_MAX:
                raise WatchError("too_many", 409)
            number = max((r["id"] for r in items), default=0) + 1
            items.append({"id": number, "settings": wanted, "result": None, "told": 0,
                          "checked_at": ""})
            self._save()
            return number

    def remove(self, number: int) -> str:
        with self._lock:
            row = self._find(number)
            self._book()["items"].remove(row)
            self._save()
            return row["settings"]["name"]

    def restored(self, number: int) -> str:
        """IT tested getting data back today."""
        with self._lock:
            row = self._find(number)
            if row["settings"]["kind"] != "backup":
                raise WatchError("bad_kind")
            row["settings"]["last_restore"] = self._clock().astimezone().date().isoformat()
            self._save()
            return row["settings"]["name"]

    # ── looking ─────────────────────────────────────────────────────────────

    def check(self, only: int | None = None) -> list[dict]:
        """Look at everything (or one).  Returns what got worse.  Blocking."""
        with self._lock:
            wanted = [(r["id"], dict(r["settings"])) for r in self._book()["items"]
                      if only is None or r["id"] == only]
        now = self._clock()
        futures = []
        for number, item in wanted:
            running = self._busy.get(number)
            if running is None or running.done():
                running = self._pool.submit(self._looks[item["kind"]], item, now)
                self._busy[number] = running
            futures.append((number, item, running))
        results = []
        for number, item, running in futures:
            try:
                result = running.result(timeout=self._patience)
            except TooSlow:
                result = {"state": "bad", "codes": ["no_reply_in_time"]}
            except Exception:  # noqa: BLE001 - one odd item must not stop the others
                log.exception("watch: looking at item %s failed", number)
                result = {"state": "unknown", "codes": ["check_failed"]}
            results.append((number, item, result))
        with self._lock:
            worse = []
            for number, item, result in results:
                row = next((r for r in self._book()["items"] if r["id"] == number), None)
                if row is None or row["settings"] != item:
                    continue                  # removed or changed while we looked
                row["result"], row["checked_at"] = result, now.isoformat()
                rank = _RANK.get(result["state"], 0)
                if rank > row["told"]:
                    worse.append({"id": number, "name": item["name"], **result})
                if result["state"] != "unknown":
                    row["told"] = rank
            if results:
                self._save()
            return worse


def notice_of(found: dict) -> tuple[str, dict]:
    return ("watch_" + found["state"], {"item": found["name"], "codes": ",".join(found["codes"])})


async def watch(book: WatchBook, tell: Callable[[str, dict], Any], *,
                every: float = WATCH_SEC) -> None:
    failing = False
    while True:
        try:
            for found in await asyncio.to_thread(book.check):
                tell(*notice_of(found))
            failing = False
        except Exception:  # noqa: BLE001 - keep watching
            if not failing:
                log.exception("watch: check failed; will keep trying")
            failing = True
        await asyncio.sleep(every)
