"""What is on the local network right now, put beside the floor plans: the "IP overview" page (NET-IP).

Only shows.  Nothing here warns anybody or changes a device: the address watch (addresses.py) is what tells IT.  Kept in one file: the last scan and what
a person declared about how a machine gets its address (static or DHCP), which a scan cannot find out.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.devices.addresses import is_stable
from floormon.probes import lan_scan

log = logging.getLogger(__name__)

MODES = ("", "static", "dhcp")
REUSE_SEC = 60.0                    # a second press shortly after shows the same scan
# The proposal of "make a plan from what is seen": (key, first, last host number, how addresses are given, device types).  Control devices (OT) go by their mark.
BLOCKS = (("net", 1, 19, "static", ("router", "switch", "ap")), ("printer", 20, 39, "reservation", ("printer",)),
          ("camera", 40, 59, "static", ("camera",)), ("server", 60, 89, "static", ("server",)), ("ot", 90, 99, "static", ()),
          ("user", 100, 220, "dhcp", ("pc", "laptop", "tablet", "phone")))


class ScanError(RuntimeError):
    pass


def _mac(text: str) -> str:
    return str(text or "").lower().replace("-", ":")


class IpOverview:
    def __init__(self, path: Path | None, rows: Callable[[], list[dict]], *, addresses: Callable[[], dict] = lambda: {"devices": []},
                 ot: Callable[[], dict] = dict, scan: Callable[[], dict] = lan_scan.scan_lan,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.path = path
        self._rows, self._addresses, self._ot, self._scan, self._clock = rows, addresses, ot, scan, clock
        self._lock = threading.RLock()
        self._data: dict | None = None

    def _book(self) -> dict:
        if self._data is None:
            data: Any = {}
            if self.path is not None:
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    pass
                except (OSError, ValueError) as exc:
                    log.error("ip overview: cannot read %s (%s); starting empty", self.path, type(exc).__name__)
            data = data if isinstance(data, dict) else {}
            self._data = {"scan": data["scan"] if isinstance(data.get("scan"), dict) else None,
                          "modes": data["modes"] if isinstance(data.get("modes"), dict) else {}}
        return self._data

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            staging = self.path.with_name(self.path.name + ".new")
            staging.write_text(json.dumps(self._book(), ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(staging, self.path)
        except OSError as exc:
            log.error("ip overview: cannot save: %s", type(exc).__name__)

    def scan(self) -> tuple[str, int] | None:
        """Look at the local network now (blocking, some seconds).  (network, how many answered), or None when the last scan is still fresh."""
        with self._lock:
            last = self._book()["scan"]
            if last and (self._clock() - datetime.fromisoformat(last["at"])).total_seconds() < REUSE_SEC:
                return None
            try:
                found = self._scan()
            except lan_scan.LanScanError as exc:
                raise ScanError(str(exc)) from exc
            self._book()["scan"] = {**found, "at": self._clock().isoformat()}
            self._save()
            return found["network"], len(found["devices"])

    def set_mode(self, mac: str, mode: str) -> bool:
        """What a person says about how this machine gets its address.  False when the MAC or the word is not one."""
        mac = _mac(mac)
        if len(mac) != 17 or any(c not in "0123456789abcdef:" for c in mac) or mode not in MODES:
            return False
        with self._lock:
            modes = self._book()["modes"]
            if mode:
                modes[mac] = mode
            else:
                modes.pop(mac, None)
            self._save()
        return True

    def view(self) -> dict:
        with self._lock:
            book = self._book()
            scan, modes = book["scan"], dict(book["modes"])
        if not scan:
            return {"scanned_at": "", "network": "", "truncated": False, "rows": [], "counts": {}, "draft": []}
        network = ipaddress.ip_network(scan["network"])
        devices = [d for d in self._rows() if d.get("ip")]
        try:
            marked = self._ot()
        except Exception as exc:  # noqa: BLE001 - the database is away: no OT block, the page still works
            log.warning("ip overview: OT marks unreadable: %s", type(exc).__name__)
            marked = {}
        known = {d["device_id"]: d for d in self._addresses()["devices"]}
        by_mac = {_mac(d["mac"]): i for i, d in known.items() if d.get("mac")}
        by_id = {d["id"]: d for d in devices}

        rows = []
        for found in scan["devices"]:
            ip, mac = found["ip"], _mac(found["mac"])
            on_plan = [d for d in devices if d["ip"] == ip]
            device = on_plan[0] if on_plan else by_id.get(by_mac.get(mac, ""))
            finding = (known.get(device["id"]) or {}).get("finding") if device else None
            kind_of = (finding or {}).get("kind", "")
            if len(on_plan) > 1 or kind_of == "shared":
                state = "dup"
            elif device is None:
                state = "unregistered"
            elif not on_plan:
                state = "moved"
            elif kind_of in ("changed", "other_device"):
                state = "changed"
            else:
                state = "registered"
            others = [d["name"] for d in on_plan[1:]]
            if state == "dup" and finding:
                others += [m for m in (_mac(finding.get("expected")), _mac(finding.get("found"))) if m and m != mac]
            rows.append({"ip": ip, "host": int(ipaddress.ip_address(ip)) - int(network.network_address), "mac": mac, "random": not is_stable(found["mac"]),
                         "name": device["name"] if device else found.get("name", ""), "device_id": device["id"] if device else "",
                         "kind": device.get("kind", "") if device else "", "room": device.get("room", "") if device else "",
                         "ot": bool(device and marked.get(device["id"])), "state": state, "also": others,
                         "planned_ip": device["ip"] if device and not on_plan else "", "gateway": bool(found.get("gateway")), "self": bool(found.get("self")),
                         "mode": modes.get(mac, "")})
        rows.sort(key=lambda r: r["host"])
        used = {r["host"] for r in rows}
        counts = {"used": len(used), "free": max(network.num_addresses - 2 - len(used), 0), "unregistered": sum(r["state"] == "unregistered" for r in rows),
                  "dup": len({r["host"] for r in rows if r["state"] == "dup"}), "unknown": sum(not r["mode"] for r in rows)}
        return {"scanned_at": scan["at"], "network": scan["network"], "truncated": bool(scan.get("truncated")), "size": network.num_addresses,
                "rows": rows, "counts": counts, "draft": self._draft(network, rows)}

    @staticmethod
    def _draft(network: Any, rows: list[dict]) -> list[dict]:
        out = []
        for key, first, last, how, kinds in BLOCKS:
            if last >= network.num_addresses - 1:
                continue
            mine = [r for r in rows if r["device_id"] and (r["ot"] if key == "ot" else (not r["ot"] and r["kind"] in kinds))]
            outside = [r["name"] for r in mine if not first <= r["host"] <= last]
            out.append({"key": key, "from": str(network.network_address + first), "to": str(network.network_address + last), "mode": how,
                        "total": len(mine), "inside": len(mine) - len(outside), "outside": outside})
        return out
