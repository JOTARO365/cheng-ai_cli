"""Moves of equipment that IT announces beforehand.

    moving -> returned -> confirmed
       |  \\-> missing (did not come back in time) -> returned | confirmed
       '-> cancelled

A device counts as back when it stopped answering and answers again, when its
remembered hardware is found at another address, or when IT says it arrived.  It
is only a record and a reminder: the floor plan and the network are not changed,
and its alerts are raised as usual while it is away.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.accounts.service import DEPARTMENTS
from floormon.work.triage import clean

log = logging.getLogger(__name__)

OPEN = ("moving", "returned", "missing")
STATES = (*OPEN, "confirmed", "cancelled")
ROOM_MAX = 60
HOURS_MAX = 168
KEPT = 300
WATCH_SEC = 60.0
_FIELDS = ("id", "device_id", "name", "from_room", "to_room", "to_dept", "ip_before", "ip_now",
           "state", "away", "declared_by", "at", "until", "returned_at", "closed_by", "closed_at")


class MoveError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc)


class MoveBook:
    def __init__(self, path: Path | None, rows: Callable[[], list[dict]], *,
                 found_at: Callable[[str], str] = lambda device_id: "",
                 ranges: Callable[[], list[dict]] = list,
                 clock: Callable[[], datetime] = _now) -> None:
        self.path = path
        self._rows = rows                        # monitored devices (monitor_api rows)
        self._found_at = found_at                # another address its hardware answers at
        self._ranges = ranges                    # the address plan
        self._clock = clock
        self._lock = threading.RLock()
        self._moves: list[dict] = []
        self._next = 1
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            moves = data["moves"]
            for move in moves:
                if set(_FIELDS) - set(move) or move["state"] not in STATES or type(move["id"]) is not int:
                    raise ValueError("move")
                datetime.fromisoformat(move["until"])
            self._moves = list(moves)
            self._next = max([int(data["next"])] + [m["id"] + 1 for m in moves])
        except (OSError, ValueError, TypeError, KeyError):
            log.error("moves: the list is damaged; it was set aside")
            try:
                os.replace(self.path, self.path.with_name(self.path.name + ".unreadable"))
            except OSError:
                pass

    def _save(self, moves: list[dict], upcoming: int) -> None:
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                staging = self.path.with_name(self.path.name + ".tmp")
                staging.write_text(json.dumps({"moves": moves, "next": upcoming}, ensure_ascii=False,
                                              indent=1), encoding="utf-8")
                os.replace(staging, self.path)
            except OSError:
                raise MoveError("cannot_save", 500) from None
        self._moves, self._next = moves, upcoming

    def _own(self) -> dict[str, dict]:
        return {r["id"]: r for r in self._rows() if r.get("source") == "user"}

    # ── what IT does ────────────────────────────────────────────────────────

    def declare(self, actor: str, device_id: object, to_room: object, to_dept: object,
                hours: object) -> int:
        if (not isinstance(device_id, str) or not isinstance(to_room, str) or to_dept not in
                ("", *DEPARTMENTS) or type(hours) is not int or not 1 <= hours <= HOURS_MAX):
            raise MoveError("bad_request")
        room = clean(to_room, ROOM_MAX)
        if not room:
            raise MoveError("room_required")
        row = self._own().get(device_id)
        if row is None:
            raise MoveError("unknown_device", 404)
        with self._lock:
            if any(m["device_id"] == device_id and m["state"] in OPEN for m in self._moves):
                raise MoveError("already_moving", 409)
            now = self._clock()
            move = {"id": self._next, "device_id": device_id, "name": row["name"],
                    "from_room": row.get("room", ""), "to_room": room, "to_dept": to_dept,
                    "ip_before": row.get("ip", ""), "ip_now": "", "state": "moving",
                    "away": row.get("status") == "DOWN", "declared_by": actor,
                    "at": now.isoformat(), "until": (now + timedelta(hours=hours)).isoformat(),
                    "returned_at": "", "closed_by": "", "closed_at": ""}
            self._save((self._moves + [move])[-KEPT:], self._next + 1)
            return move["id"]

    def _change(self, number: int, allowed: tuple[str, ...], changes: dict) -> dict:
        found = next((m for m in self._moves if m["id"] == number), None)
        if found is None:
            raise MoveError("not_found", 404)
        if found["state"] not in allowed:
            raise MoveError("already_decided", 409)
        after = {**found, **changes}
        self._save([after if m is found else m for m in self._moves], self._next)
        return after

    def act(self, actor: str, number: int, action: object) -> dict:
        """arrived, confirm (checked and the plan updated), or cancel."""
        with self._lock:
            now = self._clock().isoformat()
            if action == "arrived":
                row = next((m for m in self._moves if m["id"] == number), {})
                device = self._own().get(row.get("device_id", ""), {})
                return self._change(number, ("moving", "missing"), {
                    "state": "returned", "returned_at": now, "ip_now": device.get("ip", "")})
            if action == "confirm":
                return self._change(number, ("returned", "missing"), {
                    "state": "confirmed", "closed_by": actor, "closed_at": now})
            if action == "cancel":
                return self._change(number, ("moving", "missing"), {
                    "state": "cancelled", "closed_by": actor, "closed_at": now})
            raise MoveError("bad_request")

    # ── watching ────────────────────────────────────────────────────────────

    def tick(self) -> list[tuple[str, dict]]:
        """Look at the devices that are moving.  Returns the news to tell, once each."""
        rows = self._own()
        with self._lock:
            now, news, changed, moves = self._clock(), [], False, []
            for move in self._moves:
                after = dict(move)
                if move["state"] in ("moving", "missing"):
                    row = rows.get(move["device_id"])
                    status = (row or {}).get("status")
                    elsewhere = self._found_at(move["device_id"])
                    if status == "DOWN":
                        after["away"] = True
                    back = elsewhere or (move["away"] and status in ("OK", "WARN"))
                    if back:
                        after.update(state="returned", returned_at=now.isoformat(),
                                     ip_now=elsewhere or row.get("ip", ""))
                        news.append(("move_returned", {"device": move["name"], "room": move["to_room"],
                                                       "ip": after["ip_now"]}))
                    elif move["state"] == "moving" and now > datetime.fromisoformat(move["until"]):
                        after["state"] = "missing"
                        news.append(("move_missing", {"device": move["name"], "room": move["to_room"]}))
                changed = changed or after != move
                moves.append(after)
            if changed:
                self._save(moves, self._next)       # before telling: never twice
            return news

    # ── reading ─────────────────────────────────────────────────────────────

    def _address_check(self, move: dict, ranges: list[dict]) -> dict:
        """Whether the address now in use belongs to the destination department's range."""
        wanted = [r for r in ranges if move["to_dept"] and r["dept"] == move["to_dept"]]
        address = move["ip_now"] or move["ip_before"]
        if not wanted:
            return {"ip_check": "no_range", "range_id": 0, "range_name": ""}
        try:
            here = ipaddress.IPv4Address(address)
        except ValueError:
            return {"ip_check": "no_address", "range_id": wanted[0]["id"], "range_name": wanted[0]["name"]}
        for item in wanted:
            if ipaddress.IPv4Address(item["first"]) <= here <= ipaddress.IPv4Address(item["last"]):
                return {"ip_check": "fits", "range_id": item["id"], "range_name": item["name"]}
        return {"ip_check": "outside", "range_id": wanted[0]["id"], "range_name": wanted[0]["name"]}

    def listed(self) -> dict:
        rows, ranges = self._own(), self._ranges()
        with self._lock:
            moves = [dict(m) for m in self._moves]
        for move in moves:
            move.update(self._address_check(move, ranges))
            move.pop("away")
        moves.sort(key=lambda m: (m["state"] not in OPEN, -m["id"]))
        return {"moves": moves[:50],
                "devices": sorted(({"device_id": i, "name": r["name"], "room": r.get("room", "")}
                                   for i, r in rows.items()), key=lambda d: d["name"]),
                "rooms": sorted({r.get("room", "") for r in rows.values()} - {""})}


async def watch(book: MoveBook, tell: Callable[[str, dict], Any], *, every: float = WATCH_SEC) -> None:
    failing = False
    while True:
        await asyncio.sleep(every)
        try:
            for news in await asyncio.to_thread(book.tick):
                tell(*news)
            failing = False
        except Exception:  # noqa: BLE001 - keep watching
            if not failing:
                log.exception("moves: a round failed; will keep trying")
            failing = True
