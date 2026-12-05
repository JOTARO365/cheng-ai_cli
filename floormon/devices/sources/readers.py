"""Readers for the lists that switches, routers and access points give.  Pure parsers plus a pretend network for tests.
A real read (SNMP with a read-only community) belongs to the "probe" executor, which holds the credential; here is only
the reading of what comes back, and a reader that is handed the answer."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_FDB = re.compile(r"(?:1|iso)\.3\.6\.1\.2\.1\.17\.4\.3\.1\.2\.((?:\d{1,3}\.){5}\d{1,3})\s*=\s*INTEGER:\s*(\d+)")
_QFDB = re.compile(r"(?:1|iso)\.3\.6\.1\.2\.1\.17\.7\.1\.2\.2\.1\.2\.\d+\.((?:\d{1,3}\.){5}\d{1,3})\s*=\s*INTEGER:\s*(\d+)")
_IFNAME = re.compile(r"(?:1|iso)\.3\.6\.1\.2\.1\.31\.1\.1\.1\.1\.(\d+)\s*=\s*STRING:\s*\"?([^\"\r\n]{1,40})\"?")
_DHCP = re.compile(r"^\d+\s+(?P<mac>(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2})\s+(?P<ip>\d{1,3}(?:\.\d{1,3}){3})\s+(?P<host>\S+)", re.M)


def _mac(octets: str) -> str:
    parts = [int(o) for o in octets.split(".")]
    if len(parts) != 6 or any(p > 255 for p in parts):
        return ""
    return "-".join(f"{p:02X}" for p in parts)


def parse_fdb(walk_text: str, ifnames_text: str = "", switch: str = "sw") -> list[tuple[str, str]]:
    """The bridge forwarding table from `snmpwalk` output (BRIDGE-MIB or Q-BRIDGE-MIB): [(mac, "switch/port")].  The port number is the
    bridge port; with an ifName walk it becomes the name the switch prints, otherwise the number."""
    names = {int(i): n.strip() for i, n in _IFNAME.findall(ifnames_text)}
    out = []
    for pattern in (_FDB, _QFDB):
        for octets, port in pattern.findall(walk_text):
            mac = _mac(octets)
            if mac:
                out.append((mac, f"{switch}/{names.get(int(port), port)}"))
    return sorted(set(out))


def parse_dhcp_leases(text: str) -> list[dict]:
    """dnsmasq-style lease lines: expiry mac ip hostname.  The hostname is text from a machine: cut and not trusted."""
    return [{"mac": m["mac"].upper().replace(":", "-"), "ip": m["ip"], "host": re.sub(r"[^\w.-]", "", m["host"])[:40]} for m in _DHCP.finditer(text)]


@dataclass
class SimSwitch:
    name: str
    fdb: list[tuple[str, str]] = field(default_factory=list)       # (mac, port)
    managed: bool = True


class SimNetwork:
    """A pretend set of switches, one access point list and one router table."""

    def __init__(self, switches: list[SimSwitch], ap_clients: dict[str, list[str]] | None = None, arp: dict[str, str] | None = None) -> None:
        self.switches, self.ap_clients, self._arp = {s.name: s for s in switches}, ap_clients or {}, arp or {}

    def fdb(self) -> list[tuple[str, str]]:
        return [(mac.upper().replace(":", "-"), f"{s.name}/{port}") for s in self.switches.values() if s.managed for mac, port in s.fdb]

    def ap(self) -> dict[str, list[str]]:
        return {ap: [m.upper().replace(":", "-") for m in macs] for ap, macs in self.ap_clients.items()}

    def arp(self) -> dict[str, str]:
        return dict(self._arp)
