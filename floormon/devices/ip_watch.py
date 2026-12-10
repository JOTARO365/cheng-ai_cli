"""Warnings from the saved IP plan.

Off until the owner switches it on.  Each problem is told once (owner, 2026-12-10): it stays quiet until it is gone, or the device's address or what is wrong
with it changes.  A range set to "ticket" also opens a ticket, one open ticket per device.  The addresses judged are the ones written on the floor plans;
nothing here scans the network or changes anything on it.  What was told is kept in a file, so a restart does not tell it all again.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.devices import ip_plan

log = logging.getLogger(__name__)

WATCH_SEC = 60.0
SEPARATE_MAX = 5            # more new problems than this at once are told as one summary
TICKETS_PER_HOUR = 20
MARK = "[IP ผิดแผน] "
ACTOR = "system"
_ENDED = ("done", "cancelled", "closed")


def findings(plan: dict, rows: list[dict]) -> list[dict]:
    """{"key", "code", "ip", "id", "name", "range", "ticket"} for every device that does not fit the plan, and for an address written on two devices."""
    out, by_address = [], {}
    for row in rows:
        ip = str(row.get("ip") or "")
        try:
            verdict = ip_plan.judge(plan, row, ip) if ip else None
        except ip_plan.PlanError:
            continue                                    # not an address: the floor plan checker's business
        if verdict is None:
            continue
        by_address.setdefault(ip, []).append(row)
        if not verdict["ok"]:
            r = verdict.get("range") or {}
            code = ip_plan.code_of(verdict)
            expected = ", ".join(verdict.get("expected", [])) or (r.get("name") or (f"{r['from']}-{r['to']}" if r else ""))
            out.append({"key": f"{row['id']}|{ip}|{code}", "code": code, "ip": ip, "id": row["id"], "name": row.get("name") or row["id"],
                        "range": expected, "ticket": verdict.get("action") == "ticket"})
    for ip, owners in by_address.items():
        if len(owners) > 1:
            ids = sorted(o["id"] for o in owners)
            out.append({"key": f"dup|{ip}|{','.join(ids)}", "code": "duplicate", "ip": ip, "id": ids[0],
                        "name": ", ".join(sorted(str(o.get("name") or o["id"]) for o in owners)), "range": "", "ticket": False})
    return out


class IpWatch:
    """*devices* must raise rather than leave out marks it cannot read: a problem that looks gone for a moment would be told again."""

    def __init__(self, path: Path | None, plan: Callable[[], dict], devices: Callable[[], list[dict]], *,
                 open_ticket: Callable[[str, dict], Any] | None = None, list_tickets: Callable[[], list[dict]] = list,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.path, self._plan, self._devices = path, plan, devices
        self._open, self._list, self._clock = open_ticket, list_tickets, clock
        self._lock = threading.RLock()
        self._made: deque[datetime] = deque()
        self._state: dict | None = None

    def _load(self) -> dict:
        if self._state is None:
            state = {"on": False, "told": []}
            if self.path is not None:
                try:
                    saved = json.loads(self.path.read_text(encoding="utf-8"))
                    state = {"on": saved["on"] is True, "told": [str(k) for k in saved["told"]]}
                except FileNotFoundError:
                    pass
                except (OSError, ValueError, KeyError, TypeError) as exc:       # damaged: off, so nothing is sent by surprise
                    log.error("ip watch: cannot read %s (%s); warnings are off", self.path, type(exc).__name__)
            self._state = state
        return self._state

    def _write(self, state: dict) -> None:
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                staging = self.path.with_name(self.path.name + ".new")
                staging.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
                os.replace(staging, self.path)
            except OSError:
                raise ip_plan.PlanError("cannot_save", status=500) from None
        self._state = state

    def status(self) -> dict:
        """{"on", "problems": what would be (or is being) warned about now}."""
        with self._lock:
            on = self._load()["on"]
        found = findings(self._plan(), self._devices())
        return {"on": on, "problems": [{k: f[k] for k in ("code", "ip", "name", "range", "ticket")} for f in found]}

    def switch(self, on: bool) -> None:
        with self._lock:
            if on and not self._plan()["networks"]:
                raise ip_plan.PlanError("no_plan", status=409)
            self._write({**self._load(), "on": on})

    def _ticket(self, found: dict) -> bool:
        """True when the device has an open ticket for this, new or old."""
        if self._open is None:
            return False
        try:
            if any(t.get("device_id") == found["id"] and str(t.get("title", "")).startswith(MARK) and t.get("status") not in _ENDED for t in self._list()):
                return True
            now = self._clock()
            while self._made and now - self._made[0] > timedelta(hours=1):
                self._made.popleft()
            if len(self._made) >= TICKETS_PER_HOUR:
                return False
            self._open(ACTOR, {"title": (MARK + f"{found['name']} · {found['ip']}")[:150], "priority": "P3", "device_id": found["id"], "reporter": "ระบบ",
                               "detail": f"IP {found['ip']} ไม่ตรงกับแผน IP\nช่วงที่ควรอยู่หรือที่ใช้ตัดสิน: {found['range'] or '-'}\nตรวจที่หน้าแผน IP หรือแก้ IP ของเครื่อง"})
            self._made.append(now)
            return True
        except Exception as exc:  # noqa: BLE001 - the desk is away: try again next round
            log.warning("ip watch: ticket failed: %s", type(exc).__name__)
            return False

    def check(self, can_tell: bool = True) -> list[tuple[str, dict]]:
        """The notices to send now.  A problem nobody could be told about stays new."""
        with self._lock:
            state = self._load()
            if not state["on"]:
                return []
            found = findings(self._plan(), self._devices())
            before = set(state["told"])
            told = [f["key"] for f in found if f["key"] in before]
            fresh = []
            for f in found:
                if f["key"] in before:
                    continue
                opened = f["ticket"] and self._ticket(f)
                if f["ticket"] and not opened:
                    continue
                if can_tell:
                    fresh.append(f)
                elif not opened:
                    continue
                told.append(f["key"])
            if sorted(told) != sorted(before):
                self._write({"on": True, "told": sorted(told)})
        if len(fresh) > SEPARATE_MAX:
            return [("ip_plan_many", {"count": len(fresh)})]
        return [("ip_plan", {"device": f["name"], "ip": f["ip"], "codes": f["code"], "range": f["range"]}) for f in fresh]


async def watch(watcher: IpWatch, tell: Callable[[str, dict], Any], can_tell: Callable[[], bool], *, every: float = WATCH_SEC) -> None:
    failing = False
    while True:
        try:
            ready = await asyncio.to_thread(can_tell)
            for notice in await asyncio.to_thread(watcher.check, ready):
                tell(*notice)
            failing = False
        except Exception:  # noqa: BLE001 - keep watching
            if not failing:
                log.exception("ip watch: check failed; will keep trying")
            failing = True
        await asyncio.sleep(every)
