"""Only for devices that were set to have one (owner, 2026-12-08: "open it only for the devices that were set up, so there is no ticket spam").  *watched(device_id)* says
which; with none given, no device is watched and nothing opens by itself.  An announced move (declare) still gets its ticket: a person did that on purpose, once.

A move has a ticket (owner, 2026-12-08): "a move must open a ticket first; if a registered device shows up somewhere else and nobody opened one, the system opens it
and the ticket is the record".  This module finds the open move ticket of a device or opens one, so every announced or detected move leaves one case behind.

What opens a ticket on its own: a device that moved (relocated, with or without the right address), a wrong address in a room (ip_mismatch), a device back with no known
room (found_unlocated), an address used by another MAC (ip_conflict), a device in a zone that is not trusted (zone_breach).  `lost` does not: a lost device may only be
off, and it already raises its own alert.  At most one open move ticket per device, and at most MAX_PER_HOUR new ones per hour for the whole system (a floor-wide move must
not bury IT in tickets; the rest are counted and reported, not dropped silently).  The ticket holds the T-91 text, which is plain text that a screen must escape."""
from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from floormon.devices.relocation.notice import build_notice

OPENS_TICKET = frozenset({"relocated", "ip_mismatch", "found_unlocated", "ip_conflict", "zone_breach"})
MARK = "[ย้ายเครื่อง] "
ACTOR = "system"
MAX_PER_HOUR = 20


class MoveTicketError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class MoveTickets:
    """*open_ticket(actor, data) -> (ticket, created)* and *list_tickets() -> open tickets* are the work service's own calls.  Make ONE of these for the whole system: the lock is
    per object and the database has no unique key, so two objects on one desk could open two tickets."""

    def __init__(self, open_ticket: Callable[[str, dict], tuple[dict, bool]], list_tickets: Callable[[], list[dict]], *,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), max_per_hour: int = MAX_PER_HOUR,
                 watched: Callable[[str], bool] = lambda device_id: False,
                 audit: Callable[..., None] = lambda event, **f: None) -> None:
        self._open, self._list, self._clock, self._audit, self._max, self._watched = open_ticket, list_tickets, clock, audit, max_per_hour, watched
        self._made: deque[datetime] = deque()
        self._held_back = 0
        self._lock = threading.Lock()

    @property
    def held_back(self) -> int:
        return self._held_back

    def existing(self, device_id: str) -> dict | None:
        """The open move ticket of this device, if any."""
        for t in self._list():
            if t.get("device_id") == device_id and str(t.get("title", "")).startswith(MARK) and t.get("status") not in ("done", "cancelled", "closed")        # the real ones are in work/rules.py:
                return t
        return None

    def ensure(self, device_id: object, event: object, *, name: object = "", kind: object = "", plan: Any = None, taken: object = None, ot: bool = False) -> dict:
        """{"ticket": ticket-or-None, "created": bool, "held_back": bool}.  Nothing is opened for an event that is not a move, nor for a device that was not set up for it."""
        if not isinstance(device_id, str) or not device_id or not isinstance(event, dict):
            raise MoveTicketError("bad_request")
        if event.get("kind") not in OPENS_TICKET:
            return {"ticket": None, "created": False, "held_back": False}
        try:
            is_watched = self._watched(device_id) is True
        except Exception:  # noqa: BLE001 - a broken setting must not open tickets for everything
            is_watched = False
        if not is_watched:
            return {"ticket": None, "created": False, "held_back": False, "skipped": "not_watched"}
        with self._lock:
            found = self.existing(device_id)
            if found is not None:
                return {"ticket": found, "created": False, "held_back": False}
            now = self._clock()
            while self._made and now - self._made[0] > timedelta(hours=1):
                self._made.popleft()
            if len(self._made) >= self._max:
                self._held_back += 1
                self._audit("move_ticket_held_back", device=device_id[:64], kind=str(event.get("kind"))[:20])
                return {"ticket": None, "created": False, "held_back": True}
            note = build_notice(event, name=name, kind=kind, plan=plan, taken=taken, ot=ot)
            if not note["subject"]:
                return {"ticket": None, "created": False, "held_back": False}
            priority = "P1" if note["level"] == "critical" else "P2" if note["level"] == "warning" else "P3"
            try:
                ticket, created = self._open(ACTOR, {"title": MARK + note["subject"], "detail": "\n".join(note["lines"]), "priority": priority, "device_id": device_id, "reporter": "ระบบ"})
            except Exception as err:  # noqa: BLE001 - the ticket desk failed (unknown device, tables missing, database down): the detector's loop must not die of it
                self._audit("move_ticket_failed", device=device_id[:64], error=type(err).__name__)
                raise MoveTicketError("ticket_desk_failed") from None
            if created:
                self._made.append(now)
                self._audit("move_ticket_opened", device=device_id[:64], kind=str(event.get("kind"))[:20])
            return {"ticket": ticket, "created": created, "held_back": False}

    def for_declared_move(self, device_id: str, to_room: str, *, by: str) -> dict:
        """Called before a move is announced: the move needs a ticket first.  Opens one for the announcement if there is none, and returns it (its id goes with the announcement)."""
        if not isinstance(device_id, str) or not device_id or not isinstance(to_room, str) or not to_room or not isinstance(by, str) or not by:
            raise MoveTicketError("bad_request")
        with self._lock:
            found = self.existing(device_id)
            if found is not None:
                return found
            ticket, created = self._open(by, {"title": MARK + f"แจ้งย้าย {device_id} ไปที่ {to_room}"[:150], "detail": "ผู้ดูแลแจ้งย้ายล่วงหน้า ตรวจที่อยู่ใหม่หลังย้ายแล้ว", "priority": "P3",
                                              "device_id": device_id, "reporter": by})
            if created:
                self._audit("move_ticket_opened", device=device_id[:64], kind="declared")
            return ticket
