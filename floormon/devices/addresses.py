"""Remember the hardware address (MAC) behind each device on the user's floors, and
say when something else answers, when two machines share an address, or when a
device turns up at another address.

Read only: it asks "who has this address?" (ARP) on this computer's own network
and changes nothing there.  The first hardware seen at a device's address is
remembered; IT accepts a new one after a replacement.  Limits, which the page
states too: only the same network segment can be asked; a MAC can be copied; the
randomised MACs of phones do not identify anything and are never remembered; two
machines on one address are noticed when different ones answer at different
times, not instantly.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.lan.net import is_lan_or_local
from floormon.probes import arp, lan_scan

log = logging.getLogger(__name__)

SHARED_WINDOW = timedelta(minutes=15)      # two machines seen this close together: a conflict
WATCH_SEC = 60.0
FIND_SEC = 600.0                           # the search for a silent device's hardware sweeps the local network: not more often than this
SCAN_REUSE_SEC = 20.0
SEEN_KEPT = 6


class AddressError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def mac_text(raw: bytes) -> str:
    return "-".join(f"{b:02X}" for b in raw)


def is_stable(mac: str) -> bool:
    """A maker's address: not randomised (locally administered) and not a group address."""
    try:
        first = int(mac[:2], 16)
    except ValueError:
        return False
    return len(mac) == 17 and not first & 0x03 and mac != "00-00-00-00-00-00"


def ask_network(ip: str) -> str | None:
    """The MAC that answers at *ip* now; "" if none answers; None if it cannot be asked."""
    if sys.platform != "win32":
        return None
    try:
        address = ipaddress.IPv4Address(ip)
        interface = arp._direct_interface(address)
        if interface is None:                      # behind a router, or this computer
            return None
        raw = arp.resolve_mac(address, interface)
    except (ValueError, OSError, AttributeError) as exc:
        log.debug("addresses: cannot ask %s: %s", ip, exc)
        return None
    return mac_text(raw) if raw else ""


def _now() -> datetime:
    return datetime.now(timezone.utc)


class SharedMacs:
    """The MACs in the device table (PostgreSQL), so the address page and the floor plan read one thing.  The table writes `aa:bb:..`, this module `AA-BB-..`."""

    def __init__(self, store: Any) -> None:
        self._store = store

    def known(self) -> dict[str, dict]:
        return {r["device_id"]: {"mac": r["mac"].upper().replace(":", "-"), "since": r["learned"].isoformat() if r["learned"] else "", "accepted_by": r["confirmed_by"]}
                for r in self._store.mac_rows() if r["mac"]}

    def put(self, device_id: str, mac: str, *, by: str, name: str, kind: str) -> bool:
        return self._store.put_mac(device_id, mac.lower().replace("-", ":"), by=by, name=name, kind=kind)

    def drop(self, device_id: str) -> None:
        self._store.drop_mac(device_id)

    def forget(self, device_id: str, keep_mac: bool = False) -> None:
        self._store.forget(device_id, keep_mac=keep_mac)


class AddressBook:
    def __init__(self, path: Path | None, rows: Callable[[], list[dict]], *,
                 resolve: Callable[[str], str | None] = ask_network,
                 scan: Callable[[], dict] = lan_scan.scan_lan,
                 clock: Callable[[], datetime] = _now, macs: SharedMacs | None = None) -> None:
        self.path = path                       # None keeps everything in memory
        self._rows = rows                      # monitored devices (monitor_api rows)
        self._resolve = resolve
        self._scan = scan
        self._clock = clock
        self.macs = macs                       # None: the MACs are kept in the file with the rest
        self._lock = threading.RLock()
        self._to_forget: dict[str, bool] = {}  # removed devices the table could not be told about yet: keep the MAC?
        self._data: dict | None = None
        self._asked: dict[str, str] = {}       # what the last check heard, per device
        self._checked_at = ""
        self._heard: dict[str, str] = {}       # the same by address
        self._scanned: tuple[datetime, dict] | None = None

    def answers_at(self, ip: str) -> str | None:
        """The hardware that answers at *ip* now: "" nobody, None cannot ask."""
        return self._resolve(ip)

    def moved_to(self, device_id: str) -> str:
        """The other address its remembered hardware was found at, or ""."""
        with self._lock:
            finding = self._book()["findings"].get(device_id) or {}
            return finding.get("found_ip", "") if finding.get("kind") == "moved" else finding.get("moved_ip", "")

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
                    log.error("addresses: cannot read %s (%s); starting empty",
                              self.path, type(exc).__name__)
                    data = {}
            if not isinstance(data, dict):
                data = {}
            self._data = {key: data[key] if isinstance(data.get(key), dict) else {}
                          for key in ("known", "seen", "findings")}
            if data.get("moved_to_table") is True:
                self._data["moved_to_table"] = True
        return self._data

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
            log.error("addresses: cannot save: %s", type(exc).__name__)

    # ── the shared table ────────────────────────────────────────────────────

    def _read_macs(self, *, strict: bool = False) -> dict[str, dict]:
        """Replace what is remembered with what the table holds (it is the truth); returns a copy to compare against after a change.  When the table cannot be read the
        warnings go on with what is in memory (strict: a person's decision must not be taken on old data, so the error goes up)."""
        book = self._book()
        if self.macs is not None:
            try:
                held = self.macs.known()
                if not book.get("moved_to_table"):
                    self._import_file(held)
                book["known"] = held
            except Exception as exc:  # noqa: BLE001 - the database is away
                if strict:
                    raise
                log.warning("addresses: the device table cannot be read (%s); going on with what is in memory", type(exc).__name__)
        return {i: dict(k) for i, k in book["known"].items()}

    def forget(self, device_ids: set[str], *, keep_mac: bool = False) -> None:
        """A person took these devices off a floor plan: nothing about them is kept (the id may be given to another machine),
        except the MAC when that person may not clear MACs."""
        with self._lock:
            book = self._book()
            for device_id in device_ids:
                for part in (("seen", "findings") if keep_mac else ("known", "seen", "findings")):
                    book[part].pop(device_id, None)
                self._asked.pop(device_id, None)
                self._forget_in_table(device_id, keep_mac)
            self._save()

    def _forget_in_table(self, device_id: str, keep_mac: bool = False) -> None:
        if self.macs is None:
            return
        try:
            self.macs.forget(device_id, keep_mac)
            self._to_forget.pop(device_id, None)
        except Exception as exc:  # noqa: BLE001 - the database is away: tried again at the next check
            self._to_forget[device_id] = keep_mac
            log.warning("addresses: %s: could not be forgotten in the device table (%s)", device_id[:64], type(exc).__name__)

    def _retry_forgetting(self, on_plans: set[str]) -> None:
        for device_id, keep_mac in list(self._to_forget.items()):
            if device_id in on_plans:                   # drawn again meanwhile: it is not gone
                self._to_forget.pop(device_id, None)
            else:
                self._forget_in_table(device_id, keep_mac)

    def _import_file(self, held: dict[str, dict]) -> None:
        """Once: what the file remembered before there was a table.  A MAC a person accepted wins over one the table only learned by itself.  The file is copied aside first."""
        book = self._book()
        if book["known"] and self.path is not None and self.path.exists():
            self.path.with_name(self.path.name + ".before-table").write_bytes(self.path.read_bytes())
        for device_id, known in book["known"].items():
            there = held.get(device_id)
            if there is not None and not (known.get("accepted_by") and not there.get("accepted_by")):
                continue
            if self._write_mac(device_id, known):
                held[device_id] = known
            else:
                log.warning("addresses: %s: the MAC in the old file was not moved (another device holds it)", device_id[:64])
        book["moved_to_table"] = True

    def _write_mac(self, device_id: str, known: dict) -> bool:
        row = next((d for d in self._rows() if d.get("id") == device_id), {})
        return self.macs.put(device_id, known["mac"], by=known.get("accepted_by", ""), name=row.get("name", ""), kind=row.get("kind", ""))

    def _write_macs(self, before: dict[str, dict], *, strict: bool = False) -> None:
        if self.macs is None:
            return
        try:
            self._push(before)
        except Exception as exc:  # noqa: BLE001 - the findings of this round must still be told
            if strict:
                raise
            log.warning("addresses: the device table cannot be written (%s)", type(exc).__name__)

    def _push(self, before: dict[str, dict]) -> None:
        after = self._book()["known"]
        for device_id in before.keys() - after.keys():      # first, so that a MAC that moved to another device is free
            self.macs.drop(device_id)
        for device_id, known in after.items():
            old = before.get(device_id, {})
            if (old.get("mac"), old.get("accepted_by")) != (known["mac"], known.get("accepted_by", "")):
                self._write_mac(device_id, known)

    def owner_at(self, ip: str) -> str:
        """Whose hardware is at *ip* (`aa:bb:..`): the other one an open finding saw there, else what the last check heard, else "".  The relocation checker takes its
        address conflicts, and their end, from here, so nothing is asked twice."""
        with self._lock:
            for finding in self._book()["findings"].values():
                if finding.get("ip") == ip and finding.get("kind") in ("shared", "changed", "other_device"):
                    return str(finding.get("found", "")).lower().replace("-", ":")
            return self._heard.get(ip, "").lower().replace("-", ":")      # a randomised one too: it is not the device's MAC

    def in_conflict(self, device_id: str) -> bool:
        """Other hardware is at this device's address right now (an open finding).  Read without the lock: web requests ask this and must not wait for a round."""
        if self._data is None:
            with self._lock:
                self._book()                   # the first question after a start reads what was found before it
        data = self._data
        return data is not None and (data["findings"].get(device_id) or {}).get("kind") in ("shared", "changed", "other_device")

    def unanswered(self) -> bool:
        """Some remembered device gave no answer at its address in the last check."""
        with self._lock:
            sleepers = {d["id"] for d in self._rows() if d.get("sleeps")}          # silent at night is normal for them: no sweep for that
            return any(self._asked.get(i) == "" and i not in sleepers for i in self._book()["known"])

    def _targets(self) -> dict[str, dict]:
        return {d["id"]: d for d in self._rows()
                if d.get("source") == "user" and d.get("ip") and is_lan_or_local(d["ip"])}

    def _owner(self, mac: str, besides: str) -> str:
        return next((i for i, k in self._book()["known"].items()
                     if k["mac"] == mac and i != besides), "")

    # ── findings ────────────────────────────────────────────────────────────

    def _found(self, device_id: str, kind: str, row: dict, **facts: str) -> dict | None:
        """Keep a finding.  Returns it when it is new (so IT is told once)."""
        findings = self._book()["findings"]
        before = findings.get(device_id)
        finding = {"kind": kind, "ip": row["ip"], "since": self._clock().isoformat(), **facts}
        same = before is not None and all(before.get(k) == v for k, v in finding.items()
                                          if k != "since")
        if same:
            return None
        findings[device_id] = finding
        return {"device_id": device_id, "name": row["name"], **finding}

    def _judge(self, device_id: str, row: dict, mac: str) -> dict | None:
        book, now = self._book(), self._clock()
        known = book["known"].get(device_id)
        # The answers in the order they changed, newest first: one row per run of the same one.
        history = [s for s in book["seen"].get(device_id, []) if s["ip"] == row["ip"]]
        if history and history[0]["mac"] == mac:
            history.pop(0)
        history = [{"mac": mac, "ip": row["ip"], "at": now.isoformat()}] + history
        book["seen"][device_id] = history[:SEEN_KEPT]
        if not is_stable(mac):                     # nothing to remember or compare
            return None
        owner = self._owner(mac, device_id)
        if known is None:
            if owner:                              # another device's hardware is here
                return self._found(device_id, "other_device", row, found=mac, expected="",
                                   owner=owner)
            book["known"][device_id] = {"mac": mac, "since": now.isoformat(), "accepted_by": ""}
            book["findings"].pop(device_id, None)
            return None
        recent = [s["mac"] for s in book["seen"][device_id]
                  if now - datetime.fromisoformat(s["at"]) <= SHARED_WINDOW
                  and is_stable(s["mac"])]
        other = next((m for m in recent if m != known["mac"]), "")
        # Back and forth means two machines; a single change is a replacement.
        if other and known["mac"] in recent and len(recent) >= 3:
            return self._found(device_id, "shared", row, expected=known["mac"], found=other,
                               owner=self._owner(other, device_id))
        if mac != known["mac"]:
            return self._found(device_id, "changed", row, expected=known["mac"], found=mac,
                               owner=owner)
        book["findings"].pop(device_id, None)      # the right one answers alone again, here
        return None

    # ── what others ask ─────────────────────────────────────────────────────

    def check(self) -> list[dict]:
        """Ask every device's address once.  Returns the findings that are new.  Blocking."""
        targets = self._targets()
        answers = {i: self._resolve(row["ip"]) for i, row in targets.items()}
        with self._lock:
            book, new = self._book(), []
            on_plans = {d["id"] for d in self._rows() if d.get("source") == "user"}
            # A plan may have been saved while the network was being asked: what was heard for a device that is gone, or has another address now, is dropped.
            now_there = self._targets()
            answers = {i: mac for i, mac in answers.items() if i in now_there and now_there[i]["ip"] == targets[i]["ip"]}
            self._retry_forgetting(on_plans)
            self._read_macs()
            # Not on the plans now: leave it out of this round.  With a table its MAC stays there: a floor that is missing or unreadable is not a removal (see forget).
            for part in ("known", "seen", "findings"):
                for gone in set(book[part]) - on_plans:
                    del book[part][gone]
            before = {i: dict(k) for i, k in book["known"].items()}
            for device_id, mac in answers.items():
                self._asked[device_id] = "cannot" if mac is None else mac
                if mac:
                    finding = self._judge(device_id, targets[device_id], mac)
                    if finding:
                        new.append(finding)
            self._write_macs(before)
            self._heard = {targets[i]["ip"]: mac for i, mac in answers.items() if mac}
            self._checked_at = self._clock().isoformat()
            self._save()
            return new

    def find_moved(self) -> list[dict]:
        """Look through the local network for remembered hardware at other addresses."""
        now = self._clock()
        if self._scanned is None or (now - self._scanned[0]).total_seconds() >= SCAN_REUSE_SEC:
            try:
                self._scanned = (now, self._scan())
            except lan_scan.LanScanError as exc:
                log.warning("addresses: cannot scan: %s", exc)
                raise AddressError("scan_unavailable", 503) from None
        at: dict[str, list[str]] = {}
        for device in self._scanned[1].get("devices", []):
            at.setdefault(str(device.get("mac", "")), []).append(str(device.get("ip", "")))
        targets = self._targets()
        with self._lock:
            new = []
            self._read_macs()
            for device_id, known in self._book()["known"].items():
                row = targets.get(device_id)
                places = at.get(known["mac"])
                if row is None or not places or row["ip"] in places:
                    (book_finding := self._book()["findings"].get(device_id)) and book_finding.pop("moved_ip", None)      # not seen elsewhere any more
                    continue
                open_one = self._book()["findings"].get(device_id)
                if open_one and open_one.get("kind") in ("changed", "shared", "other_device"):
                    # One finding per device: keep the question IT has to answer and note where the hardware went (told once), or the two would take turns for ever.
                    if open_one.get("moved_ip") != places[0]:
                        open_one["moved_ip"] = places[0]
                        new.append({"device_id": device_id, "name": row["name"], "kind": "moved", "ip": row["ip"], "since": now.isoformat(),
                                    "expected": known["mac"], "found": known["mac"], "found_ip": places[0], "owner": ""})
                    continue
                finding = self._found(device_id, "moved", row, expected=known["mac"],
                                      found=known["mac"], found_ip=places[0], owner="")
                if finding:
                    new.append(finding)
            self._save()
            return new

    def accept(self, actor: str, device_id: str, mac: object) -> None:
        """IT says the hardware now at this device's address is the right one."""
        with self._lock:
            book = self._book()
            before = self._read_macs(strict=True)
            finding = book["findings"].get(device_id)
            if finding is None or finding["kind"] not in ("changed", "shared", "other_device"):
                raise AddressError("nothing_to_accept", 409)
            if mac != finding["found"]:
                raise AddressError("changed", 409)     # something newer was found meanwhile
            for other, known in list(book["known"].items()):
                if known["mac"] == mac and other != device_id:
                    del book["known"][other]           # it belongs here now
            book["known"][device_id] = {"mac": mac, "since": self._clock().isoformat(),
                                        "accepted_by": actor}
            book["seen"].pop(device_id, None)
            del book["findings"][device_id]
            self._write_macs(before, strict=True)
            self._save()

    def listed(self) -> dict:
        rows = {d["id"]: d for d in self._rows() if d.get("source") == "user"}
        with self._lock:
            book = self._book()
            self._read_macs()
            shown = []
            for device_id, row in rows.items():
                known = book["known"].get(device_id) or {}
                finding = book["findings"].get(device_id)
                if finding and finding.get("owner") in rows:
                    finding = {**finding, "owner_name": rows[finding["owner"]]["name"]}
                heard = self._asked.get(device_id)
                if not row.get("ip"):
                    state = "no_address"
                elif heard is None:
                    state = "not_checked"
                elif heard == "cannot":
                    state = "cannot_ask"
                elif heard == "":
                    state = "silent"
                else:
                    state = "answers" if is_stable(heard) else "random"
                shown.append({"device_id": device_id, "name": row["name"], "room": row["room"],
                              "floor": row["floor"], "ip": row.get("ip", ""),
                              "mac": known.get("mac", ""), "since": known.get("since", ""),
                              "accepted_by": known.get("accepted_by", ""), "state": state,
                              "finding": finding})
            shown.sort(key=lambda d: (d["finding"] is None, d["name"]))
            return {"devices": shown, "checked_at": self._checked_at}

    def annotate(self, rows: list[dict]) -> list[dict]:
        """The device rows with a note on each address problem, for the AI's status text."""
        words = {"shared": "two machines answer at its address",
                 "changed": "different hardware answers at its address",
                 "other_device": "another listed device answers at its address",
                 "moved": "its hardware was found at another address"}
        with self._lock:
            found = {i: words[f["kind"]] for i, f in self._book()["findings"].items()
                     if f.get("kind") in words}
        return [{**d, "note": "; ".join(p for p in (d.get("note"), found[d["id"]]) if p)}
                if d["id"] in found else d for d in rows]


def notice_of(finding: dict) -> tuple[str, dict]:
    """(notice kind, its words) for a new finding."""
    return ("address_" + finding["kind"], {
        "device": finding["name"], "ip": finding["ip"], "expected": finding.get("expected", ""),
        "found": finding.get("found", ""), "found_ip": finding.get("found_ip", "")})


async def watch(book: AddressBook, tell: Callable[[str, dict], Any], *,
                every: float = WATCH_SEC, find_every: float = FIND_SEC) -> None:
    """Check now and then while the system runs, and tell IT about what is new.  When a remembered device is silent at its address, the local network is also searched
    for its hardware at another address (at most once every `find_every` seconds)."""
    import asyncio
    failing = False
    looked = float("-inf")
    while True:
        try:
            for finding in await asyncio.to_thread(book.check):
                tell(*notice_of(finding))
            now = asyncio.get_running_loop().time()
            if now - looked >= find_every and book.unanswered():
                looked = now
                try:
                    for finding in await asyncio.to_thread(book.find_moved):
                        tell(*notice_of(finding))
                except AddressError as exc:                # cannot scan here: the check itself still ran
                    log.info("addresses: search for moved devices skipped: %s", exc.code)
            failing = False
        except Exception:  # noqa: BLE001 - keep watching
            if not failing:
                log.exception("addresses: check failed; will keep trying")
            failing = True
        await asyncio.sleep(every)
