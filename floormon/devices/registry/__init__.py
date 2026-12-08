"""IP plan and location map validators (T-89, the file part).  Pure checks on data read from `ip_plan.yaml` and `location_map.yaml`; any doubt is an error,
nothing is guessed.  The device tables (`fm_device`, `fm_device_event`) are not built here: they need PostgreSQL.

ip_plan.yaml:   ranges: [{name, cidr, purpose?, dept?, reserved: [ip, ...]}]
location_map.yaml: places: [{key, room}], uplink_ports: [key, ...], trunk_ports: [key, ...]   (a key is a switch port, an access point, a subnet or a socket)"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Callable

_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,63}")
RANGES_MAX = 512


def _plain(addr):
    """An IPv4 address written as ::ffff:a.b.c.d is the IPv4 address."""
    return addr.ipv4_mapped if getattr(addr, "ipv4_mapped", None) else addr


class PlanError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code + (":" + detail if detail else ""))
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class Range:
    name: str
    net: ipaddress.IPv4Network | ipaddress.IPv6Network
    purpose: str
    dept: str
    reserved: frozenset
    room: str = ""                     # the room this range belongs to, when the company has such an agreement


@dataclass(frozen=True)
class IpPlan:
    ranges: tuple[Range, ...]

    def range_of(self, ip: object) -> Range | None:
        try:
            if not isinstance(ip, str):
                return None
            addr = _plain(ipaddress.ip_address(ip))
        except ValueError:
            return None
        for r in self.ranges:
            if addr in r.net:
                return r
        return None

    def is_reserved(self, ip: object) -> bool:
        r = self.range_of(ip)
        try:
            return bool(r and _plain(ipaddress.ip_address(ip)) in r.reserved)      # type: ignore[arg-type]
        except ValueError:
            return False


def parse_ip_plan(data: object, *, real_subnets: Callable[[], list[str]] | None = None) -> IpPlan:
    """Ranges must not overlap, reserved addresses must sit inside their own range (and not be the network or broadcast address), and when the real subnets are
    known every range must lie inside one of them."""
    rows = data.get("ranges") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows or len(rows) > RANGES_MAX:
        raise PlanError("ranges_bad")
    out: list[Range] = []
    for row in rows:
        if not isinstance(row, dict):
            raise PlanError("range_not_an_object")
        name = row.get("name")
        if not isinstance(name, str) or not _NAME.fullmatch(name) or any(r.name == name for r in out):
            raise PlanError("name_bad_or_twice", str(name)[:40])
        cidr = row.get("cidr")
        if not isinstance(cidr, str) or not re.fullmatch(r"[0-9a-fA-F:.]+/[0-9]{1,3}", cidr):
            raise PlanError("cidr_bad", name)                         # not a netmask form, not a bare address
        try:
            net = ipaddress.ip_network(cidr, strict=True)             # 10.0.0.5/24 (host bits set) is refused
            if net.version == 6 and net.network_address.ipv4_mapped:
                net = ipaddress.ip_network(str(net.network_address.ipv4_mapped) + "/" + str(net.prefixlen - 96), strict=True)
        except ValueError:
            raise PlanError("cidr_bad", name) from None
        if net.prefixlen < (8 if net.version == 4 else 16):
            raise PlanError("range_too_wide", name)
        reserved_in = row.get("reserved", [])
        if not isinstance(reserved_in, list) or len(reserved_in) > 4096:
            raise PlanError("reserved_bad", name)
        reserved = set()
        for text in reserved_in:
            try:
                if not isinstance(text, str):
                    raise ValueError
                addr = _plain(ipaddress.ip_address(text))
            except ValueError:
                raise PlanError("reserved_bad", name) from None
            if addr not in net:
                raise PlanError("reserved_outside_range", f"{name}:{addr}")
            if net.version == 4 and net.prefixlen < 31 and addr in (net.network_address, net.broadcast_address):
                raise PlanError("reserved_is_network_or_broadcast", f"{name}:{addr}")
            reserved.add(addr)
        purpose, dept = row.get("purpose", ""), row.get("dept", "")
        if not isinstance(purpose, str) or not isinstance(dept, str) or len(purpose) > 80 or len(dept) > 32:
            raise PlanError("text_bad", name)
        room = row.get("room", "")
        if not isinstance(room, str) or len(room) > 64:
            raise PlanError("text_bad", name)
        out.append(Range(name, net, purpose, dept, frozenset(reserved), room))
    for i, a in enumerate(out):
        for b in out[i + 1:]:
            if a.net.version == b.net.version and a.net.overlaps(b.net):
                raise PlanError("ranges_overlap", f"{a.name}/{b.name}")
    if real_subnets is not None:
        try:
            real = [ipaddress.ip_network(s, strict=False) for s in real_subnets()]
        except (ValueError, TypeError):
            raise PlanError("real_subnets_bad") from None
        for r in out:
            if not any(r.net.version == n.version and r.net.subnet_of(n) for n in real):
                raise PlanError("range_not_in_a_real_subnet", r.name)
    return IpPlan(tuple(out))


@dataclass(frozen=True)
class LocationMap:
    places: dict[str, str]                 # key -> room id
    uplinks: frozenset[str]


def parse_location_map(data: object, room_ids: set[str]) -> LocationMap:
    """Every room must exist on the floor plan, a key may name one room only, and uplink/trunk ports (which carry many machines) never tell where a machine is."""
    if not isinstance(data, dict):
        raise PlanError("location_map_bad")
    places_in = data.get("places")
    if not isinstance(places_in, list) or not places_in or len(places_in) > 5000:
        raise PlanError("places_bad")
    uplinks: set[str] = set()
    for field in ("uplink_ports", "trunk_ports"):
        listed = data.get(field, [])
        if not isinstance(listed, list) or not all(isinstance(k, str) and _KEY.fullmatch(k) for k in listed):
            raise PlanError("uplinks_bad", field)
        uplinks |= set(listed)
    places: dict[str, str] = {}
    for row in places_in:
        if not isinstance(row, dict):
            raise PlanError("place_not_an_object")
        key, room = row.get("key"), row.get("room")
        if not isinstance(key, str) or not _KEY.fullmatch(key) or not isinstance(room, str):
            raise PlanError("place_bad")
        if room not in room_ids:
            raise PlanError("room_not_on_the_floor_plan", room[:40])
        if key.casefold() in {k.casefold() for k in places}:
            raise PlanError("key_twice", key)                          # Gi1/0/1 and gi1/0/1 are the same port
        if key.casefold() in {k.casefold() for k in uplinks}:
            raise PlanError("uplink_used_as_a_place", key)
        places[key] = room
    return LocationMap(places, frozenset(uplinks))
