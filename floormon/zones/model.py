"""zones.yaml: {id, trust: trusted|untrusted, cidrs: [...], vlan?, ssid?}.  An address that is in no zone is untrusted."""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

TRUSTS = ("trusted", "untrusted")
UNKNOWN_ID = "unknown"                     # the zone of every address that no listed zone holds
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
SSID_MAX, CIDRS_MAX, ZONES_MAX = 32, 64, 64


class ZoneError(ValueError):
    pass


@dataclass(frozen=True)
class Zone:
    id: str
    trust: str
    cidrs: tuple[Any, ...] = ()
    vlan: int | None = None
    ssid: str = ""

    @property
    def trusted(self) -> bool:
        return self.trust == "trusted"


UNKNOWN = Zone(UNKNOWN_ID, "untrusted")


def _network(text: object) -> Any:
    if not isinstance(text, str) or not text.strip():
        raise ZoneError("cidr_not_text")
    try:
        return ipaddress.ip_network(text.strip(), strict=False)
    except ValueError:
        raise ZoneError("cidr_bad") from None


@dataclass
class ZoneMap:
    zones: tuple[Zone, ...] = field(default_factory=tuple)

    def by_id(self, zone_id: object) -> Zone | None:
        return next((z for z in self.zones if z.id == zone_id), None)

    def zone_of(self, address: object) -> Zone:
        """The zone whose network holds the address; the narrowest network wins.  Anything that is not an
        address, and any address no zone holds, is the untrusted "unknown" zone."""
        ip = parse_ip(address)
        if ip is None:
            return UNKNOWN
        best: tuple[int, Zone] | None = None
        for zone in self.zones:
            for net in zone.cidrs:
                if net.version == ip.version and ip in net and (best is None or net.prefixlen > best[0]):
                    best = (net.prefixlen, zone)
        if best is None:
            return UNKNOWN
        # equal narrowness in two zones with different trust: the untrusted one decides
        ties = [z for z in self.zones for n in z.cidrs if n.version == ip.version and ip in n and n.prefixlen == best[0]]
        return next((z for z in ties if not z.trusted), best[1])

    def worse(self, before: Zone, after: Zone) -> bool:
        return before.trusted and not after.trusted


def parse_ip(address: object) -> Any:
    if not isinstance(address, str):
        return None
    text = address.strip().split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def parse_zones(data: object) -> ZoneMap:
    rows = data.get("zones") if isinstance(data, dict) else data
    if not isinstance(rows, list) or len(rows) > ZONES_MAX:
        raise ZoneError("zones_not_a_list")
    seen: set[str] = set()
    zones: list[Zone] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ZoneError("zone_not_an_object")
        zone_id = row.get("id")
        if not isinstance(zone_id, str) or not _ID.fullmatch(zone_id) or zone_id == UNKNOWN_ID:
            raise ZoneError("zone_id_bad")
        if zone_id in seen:
            raise ZoneError("zone_id_twice")
        seen.add(zone_id)
        trust = row.get("trust")
        if trust not in TRUSTS:
            raise ZoneError("trust_bad")                      # no default: a zone must say what it is
        cidrs = row.get("cidrs", [])
        if not isinstance(cidrs, list) or len(cidrs) > CIDRS_MAX:
            raise ZoneError("cidrs_bad")
        vlan = row.get("vlan")
        if vlan is not None and (isinstance(vlan, bool) or not isinstance(vlan, int) or not 1 <= vlan <= 4094):
            raise ZoneError("vlan_bad")
        ssid = row.get("ssid", "")
        if not isinstance(ssid, str) or len(ssid) > SSID_MAX or any(ord(c) < 32 for c in ssid):
            raise ZoneError("ssid_bad")
        zones.append(Zone(zone_id, trust, tuple(_network(c) for c in cidrs), vlan, ssid))
    return ZoneMap(tuple(zones))


def load_zones(path: str | Path) -> ZoneMap:
    """zones.yaml (or zones.json).  A missing file is a zone map with no zones: everything is untrusted."""
    p = Path(path)
    if not p.is_file():
        return ZoneMap()
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        import yaml
        data = yaml.safe_load(text)
    return parse_zones(data or [])


def check_devices(floor: object, zones: ZoneMap) -> list[str]:
    """floor.json devices may name a zone.  The name must be a listed zone; the field is optional."""
    problems: list[str] = []
    devices = floor.get("devices") if isinstance(floor, dict) else None
    for i, dev in enumerate(devices if isinstance(devices, list) else []):
        zone = dev.get("zone") if isinstance(dev, dict) else None
        if zone is None:
            continue
        if not isinstance(zone, str) or (zone != UNKNOWN_ID and zones.by_id(zone) is None):
            problems.append(f"devices[{i}]: zone is not a listed zone")
    return problems


def trusted_ids(zones: Iterable[Zone]) -> list[str]:
    return [z.id for z in zones if z.trusted]
