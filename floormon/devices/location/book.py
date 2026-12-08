"""fm_device_location and the "came back, room unknown" list, in one JSON file written in one piece.

Sources, most trusted first: device (a port or access point says so: level 2-3, not here), declared (IT announced a move), user_reported
(somebody scanned the QR at a socket), unknown.  declared and user_reported stay labelled until IT confirms."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

SOURCES = ("device", "declared", "user_reported", "unknown")
MATCH_WINDOW_SEC = 120                 # a setting, not a measured truth: see docs/LOCATION.md
HOURS_MAX = 168
SCANS_KEPT = 100
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
ADMIN = "it_admin"


class LocationError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code, self.status = code, status


@dataclass
class Location:
    device_id: str
    source: str = "unknown"
    confidence: str = "none"
    location_id: str = ""
    confirmed: bool = False
    observed_ts: str = ""
    expires_ts: str = ""


def _ident(value: object, code: str = "bad_id") -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise LocationError(code)
    return value


class LocationBook:
    def __init__(self, path: Path | None, *, outlets: dict[str, str] | None = None, codes: Callable[[str], str | None] = lambda c: None,
                 rooms: Callable[[], set[str]] = lambda: set(), clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 window_sec: int = MATCH_WINDOW_SEC, audit: Callable[..., None] = lambda event, **f: None,
                 on_located: Callable[[str, str], None] = lambda device_id, location_id: None,
                 ticket_gate: Callable[[str, str, str], object] | None = None) -> None:
        """outlets: socket id -> room id.  codes: the code printed on a device -> device id.  rooms: the room ids that exist."""
        self._path, self._outlets, self._codes, self._rooms = path, dict(outlets or {}), codes, rooms
        self._now, self._window, self._audit, self._on_located = clock, window_sec, audit, on_located
        self._ticket_gate = ticket_gate                  # when set, a move cannot be announced until its ticket exists (the gate opens or finds it; if it raises, nothing is announced)
        self._lock = threading.Lock()
        self._loc: dict[str, dict] = {}
        self._found: dict[str, dict] = {}
        self._scans: list[dict] = []
        if path and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self._loc, self._found, self._scans = dict(data.get("loc", {})), dict(data.get("found", {})), list(data.get("scans", []))
            except (OSError, ValueError, AttributeError):
                pass

    # ── the LocationSource interface ────────────────────────────────────────

    def current(self, device_id: str) -> dict:
        with self._lock:
            row = self._loc.get(device_id)
            if row is None or self._expired(row):
                return {"location_id": "", "source": "unknown", "confidence": "none", "confirmed": False}
            return {"location_id": row["location_id"], "source": row["source"], "confidence": row["confidence"], "confirmed": row["confirmed"]}

    def _expired(self, row: dict) -> bool:
        return bool(row["expires_ts"]) and datetime.fromisoformat(row["expires_ts"]) <= self._now()

    # ── IT announces a move ─────────────────────────────────────────────────

    def declare(self, device_id: str, to_room: str, *, by: str, role: str, hours: int = 24) -> dict:
        """Only an IT administrator.  Valid for *hours*; the label stays "declared" until IT confirms."""
        if role != ADMIN:
            raise LocationError("only_it_admin", 403)
        _ident(device_id), _ident(to_room, "bad_room")
        if not isinstance(hours, int) or isinstance(hours, bool) or not 1 <= hours <= HOURS_MAX:
            raise LocationError("bad_hours")
        self._need_room(to_room)
        if self._ticket_gate is not None:
            try:
                self._ticket_gate(device_id, to_room, by)
            except Exception:  # noqa: BLE001 - no ticket, no announced move
                raise LocationError("ticket_needed", 409) from None
        now = self._now()
        with self._lock:
            self._loc[device_id] = asdict(Location(device_id, "declared", "declared", to_room, False, now.isoformat(), (now + timedelta(hours=hours)).isoformat()))
            self._found.pop(device_id, None)
            self._save()
        self._audit("location_declared", device=device_id, room=to_room, by=by)
        return self.current(device_id)

    # ── a device came back without notice ───────────────────────────────────

    def came_back(self, device_id: str, at: datetime | None = None) -> str:
        """Called when a device that was lost answers again.  Gives "located" if a live announcement or a confirmed place covers it, else the
        device goes on the list "back, room unknown"."""
        _ident(device_id)
        at = at or self._now()
        with self._lock:
            row = self._loc.get(device_id)
            if row and not self._expired(row):
                return "located"
            self._loc[device_id] = asdict(Location(device_id, "unknown", "none", "", False, at.isoformat()))
            self._found[device_id] = {"device_id": device_id, "since": at.isoformat()}
            self._save()
        self._audit("found_unlocated", device=device_id)
        return "found_unlocated"

    # ── the QR at the socket (no sign-in) ───────────────────────────────────

    def scan(self, outlet_id: object, *, code: object = "", waiting: bool = False) -> str:
        """What the person at the socket did.  The answer never names a device and is the same for an unknown socket:
        "thanks" (recorded), "matched" or "wait" (IT will look).  Returns one of those words."""
        if not isinstance(outlet_id, str) or not _ID.fullmatch(outlet_id) or outlet_id not in self._outlets:
            return "thanks"                                   # nothing to learn from the answer
        room = self._outlets[outlet_id]
        now = self._now()
        result = "wait"
        with self._lock:
            device_id = self._codes(code) if isinstance(code, str) and code.strip() else None
            if device_id and device_id in self._found:
                self._report(device_id, room, "high", now)
                result = "matched"
            elif not waiting and not code:
                near = [f for f in self._found.values() if abs((now - datetime.fromisoformat(f["since"])).total_seconds()) <= self._window]
                if len(near) == 1:
                    self._report(near[0]["device_id"], room, "medium", now)
                    result = "matched"
                # none or several: the scan is kept for IT, nothing is guessed
            self._scans = (self._scans + [{"outlet": outlet_id, "room": room, "at": now.isoformat(), "result": result}])[-SCANS_KEPT:]
            self._save()
        self._audit("location_scan", outlet=outlet_id, result=result)
        return result

    def _report(self, device_id: str, room: str, confidence: str, now: datetime) -> None:
        self._loc[device_id] = asdict(Location(device_id, "user_reported", confidence, room, False, now.isoformat()))

    # ── IT decides ──────────────────────────────────────────────────────────

    def confirm(self, device_id: str, *, by: str, role: str, room: str = "") -> dict:
        """Only an IT administrator.  With *room* IT chooses the room; without it the reported or declared one is confirmed."""
        if role != ADMIN:
            raise LocationError("only_it_admin", 403)
        _ident(device_id)
        with self._lock:
            row = self._loc.get(device_id)
            chosen = _ident(room, "bad_room") if room else (row["location_id"] if row else "")
            if not chosen:
                raise LocationError("no_room_to_confirm", 409)
            self._need_room(chosen)
            self._loc[device_id] = asdict(Location(device_id, row["source"] if row and row["source"] != "unknown" else "declared", "confirmed", chosen, True,
                                                   self._now().isoformat()))
            self._found.pop(device_id, None)
            self._save()
        self._audit("location_confirmed", device=device_id, room=chosen, by=by)
        self._on_located(device_id, chosen)               # the move detector (T-90) sums up the state from this signal
        return self.current(device_id)

    def _need_room(self, room: str) -> None:
        known = self._rooms()
        if known and room not in known:
            raise LocationError("unknown_room", 404)

    # ── what the page shows ─────────────────────────────────────────────────

    def board(self) -> dict:
        with self._lock:
            live = [r for r in self._loc.values() if not self._expired(r)]
            return {"unlocated": sorted(self._found.values(), key=lambda f: f["since"]),
                    "to_confirm": [r for r in live if r["source"] in ("declared", "user_reported") and not r["confirmed"]],
                    "confirmed": [r for r in live if r["confirmed"]], "scans": list(reversed(self._scans))[:30],
                    "outlets": sorted(self._outlets), "window_sec": self._window}

    def _save(self) -> None:
        if not self._path:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"loc": self._loc, "found": self._found, "scans": self._scans}, fh)
        os.replace(tmp, self._path)
