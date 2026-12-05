"""location_map.yaml: the network does not know room names, so people write them down once.

    ports:   {"sw1/12": "room-b"}          a switch port (an access port: one machine)
    uplinks: ["sw1/24"]                     ports that carry many machines (to another switch): never a place
    aps:     {"ap-2": "room-c"}             an access point
    subnets: {"192.168.20.0/24": "room-d"}  a network or VLAN that is one room or department area
"""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_NAME = re.compile(r"[A-Za-z0-9_.:/-]{1,64}")      # ports and access points: "sw1/12"
_ROOM = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.:-]{0,63}")   # a room id: no slash, never starts with a dot
ENTRIES_MAX = 2000


class MapError(ValueError):
    pass


def _room(value: object) -> str:
    if not isinstance(value, str) or not _ROOM.fullmatch(value) or ".." in value:
        raise MapError("room_bad")
    return value


@dataclass
class LocationMap:
    ports: dict[str, str] = field(default_factory=dict)
    uplinks: frozenset[str] = frozenset()
    aps: dict[str, str] = field(default_factory=dict)
    subnets: tuple[tuple[Any, str], ...] = ()

    def room_of_subnet(self, ip: object) -> str:
        try:
            address = ipaddress.ip_address(str(ip))
        except ValueError:
            return ""
        best: tuple[int, str] | None = None
        for net, room in self.subnets:
            if net.version == address.version and address in net and (best is None or net.prefixlen > best[0]):
                best = (net.prefixlen, room)
        return best[1] if best else ""

    def as_dict(self) -> dict:
        return {"ports": dict(self.ports), "uplinks": sorted(self.uplinks), "aps": dict(self.aps), "subnets": {str(n): r for n, r in self.subnets}}


def parse_map(data: object) -> LocationMap:
    if data is None:
        return LocationMap()
    if not isinstance(data, dict):
        raise MapError("map_not_an_object")
    out = LocationMap()
    for key in ("ports", "aps"):
        raw = data.get(key, {})
        if not isinstance(raw, dict) or len(raw) > ENTRIES_MAX:
            raise MapError(f"{key}_bad")
        table = {}
        for name, room in raw.items():
            if not isinstance(name, str) or not _NAME.fullmatch(name):
                raise MapError(f"{key}_name_bad")
            table[name] = _room(room)
        setattr(out, key, table)
    ups = data.get("uplinks", [])
    if not isinstance(ups, list) or not all(isinstance(u, str) and _NAME.fullmatch(u) for u in ups):
        raise MapError("uplinks_bad")
    if set(ups) & set(out.ports):
        raise MapError("port_is_uplink_and_access")           # one port cannot be both
    out.uplinks = frozenset(ups)
    subs = data.get("subnets", {})
    if not isinstance(subs, dict):
        raise MapError("subnets_bad")
    rows = []
    for cidr, room in subs.items():
        try:
            rows.append((ipaddress.ip_network(str(cidr), strict=False), _room(room)))
        except ValueError:
            raise MapError("subnet_bad") from None
    out.subnets = tuple(rows)
    return out


def load_map(path: str | Path) -> LocationMap:
    p = Path(path)
    if not p.is_file():
        return LocationMap()
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".json":
        return parse_map(json.loads(text))
    import yaml
    return parse_map(yaml.safe_load(text))
