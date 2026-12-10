"""Feeds the relocation checker (T-90) with what the monitor already knows and hands its events to the move tickets.

Every round, for each monitored device that has an address: ping_ok comes from the monitor's own status (OK/WARN = answers, DOWN = does not, UNKNOWN = this round is skipped, not
guessed), the address from the device row, the room from the location book (so a device is only judged "somewhere else" when a socket scan, an announcement or IT said where).
No MAC table and no address plan are fed yet (mac_seen is None, plan is None): so "lost" needs 3 silent rounds and an address is never called wrong for a room, until those
are wired.  The checker's memory (Known) is kept in this object only: it starts again from "normal" after a restart (the device table has columns for it; no reader yet)."""
from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from floormon.devices.relocation import Known, Observation, step
from floormon.devices.relocation.notice import build_notice
from floormon.devices.relocation.store import _MAC, durable
from floormon.devices.relocation.tickets import MoveTicketError, MoveTickets

log = logging.getLogger(__name__)
WATCH_SEC = 60.0
LEARN_RETRY = timedelta(minutes=10)               # a device whose MAC cannot be read is not asked again every round
ANSWERING = frozenset({"OK", "WARN"})


class RelocationWatcher:
    def __init__(self, rows: Callable[[], list[dict]], where: Any, tickets: MoveTickets, *, plan: Callable[[], Any] = lambda: None,
                 zone_trusted: Callable[[str], bool] = lambda room: True, owner_of: Callable[[str], str] = lambda ip: "", ot: Callable[[str], bool] = lambda device_id: False,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), store: Any = None) -> None:
        self._rows, self._where, self._tickets, self._plan, self._zone, self._owner, self._ot, self._clock = rows, where, tickets, plan, zone_trusted, owner_of, ot, clock
        self._known: dict[str, Known] = {}
        self._store, self._loaded, self._store_failing = store, store is None, False
        self._ot_flags: dict[str, bool] = {}                                    # what a person set in the device table
        self._learn_after: dict[str, datetime] = {}
        self._blank: set[str] = set()                                           # seen while the old state could not be read: they started from "normal", not from what was known

    @property
    def store(self) -> Any:
        return self._store

    def state_of(self, device_id: str) -> str:
        k = self._known.get(device_id)
        return k.state if k else "normal"

    def _keep(self, action: str, call: Callable[[], None]) -> None:
        """A store trouble is logged once per streak and never stops the round; the checker goes on in memory."""
        try:
            call()
            self._store_failing = False
        except Exception:  # noqa: BLE001 - the database may be down
            if not self._store_failing:
                log.exception("relocation: store %s failed; going on in memory", action)
            self._store_failing = True

    def _load(self) -> None:
        def go() -> None:
            for device_id, known in self._store.load().items():
                if device_id not in self._known or device_id in self._blank:
                    self._known[device_id] = known                         # the saved row wins over a guess made without it
            self._blank.clear()
            self._loaded = True
        self._keep("load", go)

    def _learn_mac(self, device_id: str, owner: str, now: datetime) -> str:
        """First sight: the MAC that answers on the device's address becomes its MAC (a person chose this: the first answer is the trusted one).  Randomised MACs (the
        locally administered bit) are never kept: they change by design.  Returns the MAC that was kept, or ""."""
        if not _MAC.fullmatch(owner) or int(owner[:2], 16) & 0x02 or self._store is None or not self._loaded:
            return ""
        ok = False
        try:
            ok = self._store.set_mac(device_id, owner)
        except Exception:  # noqa: BLE001 - the database may be down: try again later
            log.exception("relocation: MAC of %s could not be saved", device_id[:64])
        if ok:
            log.info("relocation: %s MAC learned at first sight", device_id[:64])
            return owner
        log.warning("relocation: %s MAC not kept (another device holds it, or no row yet)", device_id[:64])
        return ""

    def check(self) -> list[dict]:
        """One round.  Returns what happened: {"device_id", "event", "ticket"} for each event (ticket is the ensure() answer, or {"error": code})."""
        out: list[dict] = []
        now = self._clock()
        if not self._loaded:
            self._load()                                                        # until the old state is read nothing is written: it would overwrite a lost device with "normal"
        if self._loaded and self._store is not None:
            def flags() -> None:
                self._ot_flags = self._store.flags()
                for device_id, mac in self._store.macs().items():     # a person may have cleared a MAC: the table is the truth
                    known = self._known.get(device_id)
                    if known is not None and known.mac != mac:
                        self._known[device_id] = replace(known, mac=mac)
                        self._learn_after.pop(device_id, None)        # cleared: learn the next answer now
            self._keep("flags", flags)
        for row in self._rows():
            device_id, ip, status = row.get("id"), row.get("ip") or "", row.get("status")
            if not isinstance(device_id, str) or not device_id or not ip or status not in ANSWERING | {"DOWN"}:
                continue
            if status == "DOWN" and row.get("sleeps") is True:
                continue                                                        # a device that sleeps when idle: silence is not a miss
            before = self._known.get(device_id)
            known = before or Known(device_id, expected_ip=ip)
            person_ot = self._ot_flags.get(device_id, False) if self._store is not None else known.ot
            known = replace(known, ot=bool(row.get("ot")) or self._ot(device_id) or person_ot)     # the flag lives in the device table; a person can set and clear it
            if not known.mac and isinstance(row.get("mac"), str):
                known = replace(known, mac=row["mac"].strip().lower().replace("-", ":"))    # only a MAC a person entered; never learned from the network
            if known.state in ("normal", "resolved") and known.expected_ip != ip:
                known = replace(known, expected_ip=ip)                          # the row's address is the plan's: an edit there is not a move
            if before is None and self._loaded and self._store is not None:         # the device's row must exist before a MAC can be kept on it
                self._keep("save", lambda: self._store.save(known, name=row.get("name", ""), kind=row.get("kind", "")))
            try:
                owner = ""
                if status in ANSWERING and (known.mac or (self._store is not None and self._loaded and now >= self._learn_after.get(device_id, now))):    # asked when there is a MAC to compare with, or to learn one
                    owner = self._owner(ip)
                    if not known.mac:
                        kept = self._learn_mac(device_id, owner, now) if owner else ""
                        if kept:
                            known = replace(known, mac=kept)
                        else:
                            self._learn_after[device_id] = now + LEARN_RETRY
                result = step(known, Observation(ping_ok=status in ANSWERING, ip=ip, owner_of_ip=owner), now, plan=self._plan(), where=self._where, zone_trusted=self._zone)
            except Exception:  # noqa: BLE001 - one device must not stop the round
                log.exception("relocation: %s skipped this round", device_id[:64])
                continue
            self._known[device_id] = result.known
            if not self._loaded:
                self._blank.add(device_id)
            if self._loaded and self._store is not None and (before is None or durable(before) != durable(result.known)):
                self._keep("save", lambda: self._store.save(result.known, name=row.get("name", ""), kind=row.get("kind", "")))
            if result.event is None:
                continue
            try:
                ticket = self._tickets.ensure(device_id, result.event, name=row.get("name", ""), kind=row.get("kind", ""), plan=self._plan(), ot=known.ot)
            except MoveTicketError as err:
                ticket = {"error": err.code}
            except Exception:  # noqa: BLE001 - a broken ticket desk must not drop the other devices of this round
                log.exception("relocation: ticket for %s failed", device_id[:64])
                ticket = {"error": "ticket_failed"}
            if self._loaded and self._store is not None:
                self._keep("event", lambda: self._store.add_event(device_id, result.event, now))
            try:
                note = build_notice(result.event, name=row.get("name", ""), kind=row.get("kind", ""), plan=self._plan(), ot=known.ot)
            except Exception:  # noqa: BLE001 - the message is extra; the event and its ticket stand without it
                log.exception("relocation: message for %s failed", device_id[:64])
                note = {"subject": "", "lines": []}
            out.append({"device_id": device_id, "event": result.event, "ticket": ticket, "notice": note})
        return out


async def watch(watcher: RelocationWatcher, *, every: float = WATCH_SEC, tell: Callable[[str, dict], Any] | None = None) -> None:
    """Runs a round every `every` seconds.  `tell("device_event", {"title", "detail", "device"})` hands each event's message to e-mail/chat (it must return quickly)."""
    import asyncio
    failing = False
    while True:
        try:
            for item in await asyncio.to_thread(watcher.check):
                log.info("relocation: %s %s", item["device_id"][:64], item["event"].get("kind"))
                note = item.get("notice") or {}
                if tell is not None and note.get("subject"):
                    try:
                        tell("device_event", {"title": note["subject"], "detail": " · ".join(note.get("lines") or []), "device": item["device_id"]})
                    except Exception:  # noqa: BLE001 - a channel trouble must not stop the watch
                        log.exception("relocation: message could not be handed on")
            failing = False
        except Exception:  # noqa: BLE001 - keep watching
            if not failing:
                log.exception("relocation: round failed; will keep trying")
            failing = True
        await asyncio.sleep(every)
