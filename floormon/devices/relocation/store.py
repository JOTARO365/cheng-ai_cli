"""Where the relocation checker's memory (T-90 `Known`) is kept between restarts: the `fm_device` row of each device (migration 202612080002), and the history of events in
`fm_device_event` (INSERT-only).  Two stores with the same four methods: MemoryStore (tests, the lab) and PgStore.

Only what the checker owns is written: state, expected room/address, last seen address/room, lost/moving times, the miss/answer counters and stale_told.  What a person sets (`ot`,
`ticket_on_move`, `mac`, `ip_assignment`) is read, never overwritten.  Nothing is written to the network from here."""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from floormon.devices.relocation import STATES, Known

EVENT_KINDS = frozenset({"lost", "found", "relocated", "ip_mismatch", "ip_conflict", "resolved", "moving", "declared", "zone_breach", "returned", "zone_cleared", "found_unlocated"})
_KIND = re.compile(r"[a-z_]{2,24}")
_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")


def durable(known: Known) -> tuple:
    """What is worth a write: the counters are saved along with a change of this, not on their own (a restart may forget a miss or two, never a state)."""
    return (known.state, known.expected_ip, known.expected_room, known.last_seen_ip, known.last_seen_room, known.lost_since, known.moving_until, known.stale_told)


def _ip(value: str) -> str | None:
    try:
        return str(ipaddress.ip_address(value)) if value else None
    except ValueError:
        return None


def _clip(text: object, limit: int) -> str:
    return "".join(c if c.isprintable() else " " for c in str(text or ""))[:limit]


class MemoryStore:
    def __init__(self) -> None:
        self.rows: dict[str, Known] = {}
        self.events: list[tuple[str, dict, datetime]] = []
        self.mac_meta: dict[str, dict] = {}
        self.grants: dict[str, str] = {}                      # username -> who granted the MAC right
        self.other_grants: dict[str, dict[str, str]] = {}     # right name -> the same, for other rights

    def load(self) -> dict[str, Known]:
        return dict(self.rows)

    def save(self, known: Known, *, name: str = "", kind: str = "") -> None:
        self.rows[known.device_id] = known

    def add_event(self, device_id: str, event: dict, at: datetime) -> None:
        self.events.append((device_id, event, at))

    def flags(self) -> dict[str, bool]:
        return {d: k.ot for d, k in self.rows.items()}

    def set_ot(self, device_id: str, value: bool) -> bool:
        if device_id not in self.rows:
            return False
        self.rows[device_id] = replace(self.rows[device_id], ot=bool(value))
        return True

    def set_mac(self, device_id: str, mac: str) -> bool:
        if device_id not in self.rows or not _MAC.fullmatch(mac) or any(k.mac == mac for d, k in self.rows.items() if d != device_id):
            return False
        self.rows[device_id] = replace(self.rows[device_id], mac=mac)
        self.mac_meta[device_id] = {"learned": datetime.now(timezone.utc), "confirmed_by": "", "confirmed": None}
        return True

    def put_mac(self, device_id: str, mac: str, *, by: str = "", name: str = "", kind: str = "") -> bool:
        if not _MAC.fullmatch(mac) or any(k.mac == mac for d, k in self.rows.items() if d != device_id):
            return False
        before = self.rows.get(device_id) or Known(device_id)
        meta = self.mac_meta.get(device_id) if before.mac == mac else None
        now = datetime.now(timezone.utc)
        self.rows[device_id] = replace(before, mac=mac)
        self.mac_meta[device_id] = {"learned": (meta or {}).get("learned") or now, "confirmed_by": by, "confirmed": now if by else None}
        return True

    def drop_mac(self, device_id: str) -> None:
        if device_id in self.rows:
            self.rows[device_id] = replace(self.rows[device_id], mac="")
            self.mac_meta.pop(device_id, None)

    def forget(self, device_id: str, keep_mac: bool = False) -> None:
        if device_id in self.rows:                          # the OT mark stays (a person set it; losing it silently is the unsafe side)
            old = self.rows[device_id]
            self.rows[device_id] = Known(device_id, ot=old.ot, mac=old.mac if keep_mac else "")
        if not keep_mac:
            self.mac_meta.pop(device_id, None)

    def macs(self) -> dict[str, str]:
        return {d: k.mac for d, k in self.rows.items()}

    def mac_rows(self) -> list[dict]:
        return [{"device_id": d, "mac": k.mac, "state": k.state, **self.mac_meta.get(d, {"learned": None, "confirmed_by": "", "confirmed": None})} for d, k in self.rows.items()]

    def confirm_mac(self, device_id: str, mac: str, who: str) -> bool:
        if not mac or device_id not in self.rows or self.rows[device_id].mac != mac:
            return False
        self.mac_meta.setdefault(device_id, {"learned": None}).update(confirmed_by=who, confirmed=datetime.now(timezone.utc))
        return True

    def clear_mac(self, device_id: str, mac: str) -> bool:
        if not mac or device_id not in self.rows or self.rows[device_id].mac != mac:
            return False
        self.rows[device_id] = replace(self.rows[device_id], mac="")
        self.mac_meta.pop(device_id, None)
        return True

    def granted(self, right: str = "mac.manage") -> dict[str, str]:
        return dict(self.grants if right == "mac.manage" else self.other_grants.get(right, {}))

    def set_grant(self, username: str, granted: bool, by: str, right: str = "mac.manage") -> None:
        held = self.grants if right == "mac.manage" else self.other_grants.setdefault(right, {})
        if granted:
            held.setdefault(username, by)
        else:
            held.pop(username, None)


class PgStore:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def ready(self) -> bool:
        with self._pool.connection() as conn:
            return bool(conn.execute("SELECT to_regclass('fm_device') AS t").fetchone()["t"])

    def load(self) -> dict[str, Known]:
        out: dict[str, Known] = {}
        with self._pool.connection() as conn:
            for r in conn.execute("SELECT device_id, mac, ot, state, expected_location_id, host(expected_ip) AS expected_ip, host(last_seen_ip) AS last_seen_ip, last_seen_location, "
                                  "lost_since, moving_until, fails, oks, stale_told FROM fm_device").fetchall():
                if r["state"] not in STATES:
                    continue
                out[r["device_id"]] = Known(r["device_id"], mac=r["mac"] or "", expected_ip=r["expected_ip"] or "", expected_room=r["expected_location_id"], state=r["state"],
                                            moving_until=r["moving_until"], lost_since=r["lost_since"], fails=r["fails"], oks=r["oks"], ot=bool(r["ot"]),
                                            last_seen_ip=r["last_seen_ip"] or "", last_seen_room=r["last_seen_location"], stale_told=bool(r["stale_told"]))
        return out

    def save(self, known: Known, *, name: str = "", kind: str = "") -> None:
        if not _ID.fullmatch(known.device_id):
            return
        kind = kind if _KIND.fullmatch(str(kind)) else "unknown"
        with self._pool.connection() as conn:
            conn.execute(
                "INSERT INTO fm_device (device_id, name, kind, ot, state, expected_location_id, expected_ip, last_seen_ip, last_seen_location, lost_since, moving_until, fails, oks, stale_told) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (device_id) DO UPDATE SET name = EXCLUDED.name, kind = EXCLUDED.kind, state = EXCLUDED.state, expected_location_id = EXCLUDED.expected_location_id, "
                "expected_ip = EXCLUDED.expected_ip, last_seen_ip = EXCLUDED.last_seen_ip, last_seen_location = EXCLUDED.last_seen_location, lost_since = EXCLUDED.lost_since, "
                "moving_until = EXCLUDED.moving_until, fails = EXCLUDED.fails, oks = EXCLUDED.oks, stale_told = EXCLUDED.stale_told, updated = now()",
                (known.device_id, _clip(name, 120), kind, known.ot, known.state, _clip(known.expected_room, 64), _ip(known.expected_ip), _ip(known.last_seen_ip),
                 _clip(known.last_seen_room, 64), known.lost_since, known.moving_until, min(known.fails, 1000), min(known.oks, 1000), known.stale_told))

    def flags(self) -> dict[str, bool]:
        """What a person set: which devices are control devices (OT)."""
        with self._pool.connection() as conn:
            return {r["device_id"]: bool(r["ot"]) for r in conn.execute("SELECT device_id, ot FROM fm_device").fetchall()}

    def set_ot(self, device_id: str, value: bool) -> bool:
        """False when the device has no row yet (the checker makes the row the first time it sees the device)."""
        if not _ID.fullmatch(device_id):
            return False
        with self._pool.connection() as conn:
            return conn.execute("UPDATE fm_device SET ot = %s, updated = now() WHERE device_id = %s", (bool(value), device_id)).rowcount == 1

    def set_mac(self, device_id: str, mac: str) -> bool:
        """False when the MAC is not well formed, the device has no row, or another device already holds this MAC (one identity per MAC)."""
        from psycopg.errors import UniqueViolation
        if not _ID.fullmatch(device_id) or not _MAC.fullmatch(mac):
            return False
        try:
            with self._pool.connection() as conn:
                return conn.execute("UPDATE fm_device SET mac = %s, mac_learned_ts = now(), mac_confirmed_by = '', mac_confirmed_ts = NULL, updated = now() "
                                    "WHERE device_id = %s AND mac IS NULL", (mac, device_id)).rowcount == 1
        except UniqueViolation:
            return False

    def put_mac(self, device_id: str, mac: str, *, by: str = "", name: str = "", kind: str = "") -> bool:
        """Remember `mac` for the device (the address book decides what it is), making the row if needed.  False when another device holds this MAC."""
        from psycopg.errors import UniqueViolation
        if not _ID.fullmatch(device_id) or not _MAC.fullmatch(mac):
            return False
        kind = kind if _KIND.fullmatch(str(kind)) else "unknown"
        try:
            with self._pool.connection() as conn:
                conn.execute(
                    "INSERT INTO fm_device (device_id, name, kind, mac, mac_learned_ts, mac_confirmed_by, mac_confirmed_ts) "
                    "VALUES (%(id)s, %(name)s, %(kind)s, %(mac)s, now(), %(by)s, CASE WHEN %(by)s <> '' THEN now() END) "
                    "ON CONFLICT (device_id) DO UPDATE SET mac = EXCLUDED.mac, "
                    "mac_learned_ts = CASE WHEN fm_device.mac IS DISTINCT FROM EXCLUDED.mac THEN now() ELSE fm_device.mac_learned_ts END, "
                    "mac_confirmed_by = EXCLUDED.mac_confirmed_by, mac_confirmed_ts = EXCLUDED.mac_confirmed_ts, updated = now()",
                    {"id": device_id, "name": _clip(name, 120), "kind": kind, "mac": mac, "by": _clip(by, 64)})
            return True
        except UniqueViolation:
            return False

    def drop_mac(self, device_id: str) -> None:
        with self._pool.connection() as conn:
            conn.execute("UPDATE fm_device SET mac = NULL, mac_learned_ts = NULL, mac_confirmed_by = '', mac_confirmed_ts = NULL, updated = now() WHERE device_id = %s", (device_id,))

    def forget(self, device_id: str, keep_mac: bool = False) -> None:
        """The device was taken off the plans: back to a blank row (events and tickets point at it, so the row stays).  The OT mark is kept: moving a device to
        another floor takes it off the first one, and losing the mark silently is the unsafe side."""
        mac = "" if keep_mac else "mac = NULL, mac_learned_ts = NULL, mac_confirmed_by = '', mac_confirmed_ts = NULL, "
        with self._pool.connection() as conn:
            conn.execute("UPDATE fm_device SET " + mac + "state = 'normal', "   # nosec B608 - two fixed texts
                         "expected_location_id = '', expected_ip = NULL, last_seen_ip = NULL, last_seen_location = '', lost_since = NULL, moving_until = NULL, "
                         "fails = 0, oks = 0, stale_told = false, updated = now() WHERE device_id = %s", (device_id,))

    def macs(self) -> dict[str, str]:
        with self._pool.connection() as conn:
            return {r["device_id"]: r["mac"] or "" for r in conn.execute("SELECT device_id, mac FROM fm_device").fetchall()}

    def mac_rows(self) -> list[dict]:
        with self._pool.connection() as conn:
            return [{"device_id": r["device_id"], "mac": r["mac"] or "", "state": r["state"], "learned": r["mac_learned_ts"], "confirmed_by": r["mac_confirmed_by"],
                     "confirmed": r["mac_confirmed_ts"]}
                    for r in conn.execute("SELECT device_id, mac, state, mac_learned_ts, mac_confirmed_by, mac_confirmed_ts FROM fm_device").fetchall()]

    def confirm_mac(self, device_id: str, mac: str, who: str) -> bool:
        """True only when the device still holds the MAC the person was looking at."""
        with self._pool.connection() as conn:
            return conn.execute("UPDATE fm_device SET mac_confirmed_by = %s, mac_confirmed_ts = now(), updated = now() WHERE device_id = %s AND mac = %s",
                                (_clip(who, 64), device_id, mac)).rowcount == 1

    def clear_mac(self, device_id: str, mac: str) -> bool:
        """Forget the MAC so that the next answer is learned.  True only when the device still holds the MAC the person was looking at."""
        with self._pool.connection() as conn:
            return conn.execute("UPDATE fm_device SET mac = NULL, mac_learned_ts = NULL, mac_confirmed_by = '', mac_confirmed_ts = NULL, updated = now() "
                                "WHERE device_id = %s AND mac = %s", (device_id, mac)).rowcount == 1

    def granted(self, right: str = "mac.manage") -> dict[str, str]:
        with self._pool.connection() as conn:
            return {r["username"]: r["granted_by"] for r in conn.execute("SELECT username, granted_by FROM fm_right_grant WHERE right_name = %s", (right,)).fetchall()}

    def set_grant(self, username: str, granted: bool, by: str, right: str = "mac.manage") -> None:
        with self._pool.connection() as conn:
            if granted:
                conn.execute("INSERT INTO fm_right_grant (username, right_name, granted_by) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (username, right, _clip(by, 64)))
            else:
                conn.execute("DELETE FROM fm_right_grant WHERE username = %s AND right_name = %s", (username, right))

    def add_event(self, device_id: str, event: dict, at: datetime) -> None:
        kind = event.get("kind") if isinstance(event, dict) else None
        if kind not in EVENT_KINDS or not _ID.fullmatch(device_id):
            return
        detail = json.dumps(event, default=str)
        with self._pool.connection() as conn:
            conn.execute("INSERT INTO fm_device_event (device_id, kind, at, detail) VALUES (%s, %s, %s, %s::jsonb)", (device_id, kind, at, detail if len(detail) <= 4000 else "{}"))
