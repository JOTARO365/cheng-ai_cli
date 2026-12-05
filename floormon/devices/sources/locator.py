"""Puts the sources in order of trust and answers "where is this MAC".  The answer carries its source and how sure it is, and
"room unknown" is an answer.  A MAC on an uplink port is on a trunk: that says nothing about a room.  A MAC seen on two access ports
at once is not placed (a loop, a cloned address or a table that has not settled)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .location_map import LocationMap


@dataclass(frozen=True)
class Sighting:
    mac: str
    where: str               # "sw1/12" or "ap-2"
    kind: str                # "port" | "ap"


class Locator:
    def __init__(self, location_map: LocationMap, *, level: int = 3) -> None:
        """level 1: subnet only; level 2: access points and routers; level 3: switch ports (AF 5.32)."""
        self._map, self._level = location_map, level

    def place(self, mac: str, ports: list[tuple[str, str]], ap_clients: dict[str, list[str]], ip: str = "") -> dict:
        mac = mac.upper().replace(":", "-")
        if self._level >= 3:
            seen = sorted({p for m, p in ports if m == mac})
            access = [p for p in seen if p not in self._map.uplinks]
            known = [p for p in access if p in self._map.ports]
            rooms = {self._map.ports[p] for p in known}
            if len(rooms) == 1 and len(access) == len(known) == 1:
                return self._answer(next(iter(rooms)), "device", "high", f"port {known[0]}")
            if len(access) > 1:
                return self._answer("", "unknown", "none", "seen on more than one access port")
            if access and not known:
                return self._answer("", "unknown", "none", f"port {access[0]} is not in the map")
        if self._level >= 2:
            aps = sorted(ap for ap, macs in ap_clients.items() if mac in macs)
            if len(aps) == 1 and aps[0] in self._map.aps:
                return self._answer(self._map.aps[aps[0]], "device", "medium", f"access point {aps[0]}")
        room = self._map.room_of_subnet(ip) if ip else ""
        if room:
            return self._answer(room, "device", "low", "subnet")
        return self._answer("", "unknown", "none", "no source could say")

    @staticmethod
    def _answer(room: str, source: str, confidence: str, why: str) -> dict:
        return {"location_id": room, "source": source, "confidence": confidence, "why": why}

    def place_all(self, devices: dict[str, str], ports: list[tuple[str, str]], ap_clients: dict[str, list[str]], ips: dict[str, str] | None = None) -> dict[str, Any]:
        """devices: device_id -> MAC."""
        return {d: self.place(m, ports, ap_clients, (ips or {}).get(m, "")) for d, m in devices.items()}
