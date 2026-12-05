"""The zone of a request.  The address is the one the operating system saw on the TCP connection.  A forwarding
header is read only when that peer is a proxy the owner listed, and then only from the right-hand end of the
chain, so a value the client put in front of it is never believed."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from .model import UNKNOWN, Zone, ZoneMap, parse_ip

HEADER = "x-forwarded-for"
HOPS_MAX = 20


@dataclass(frozen=True)
class ClientZone:
    address: str
    zone: Zone
    via_proxy: bool = False


def _hosts(items: Iterable[str]) -> set[Any]:
    return {ip for ip in (parse_ip(i) for i in items) if ip is not None}


def client_address(peer: object, headers: Mapping[str, str] | None = None, proxies: Iterable[str] = ()) -> tuple[str, bool]:
    """(address, came_through_a_listed_proxy).  An unreadable peer gives "" so the caller falls to untrusted."""
    peer_ip = parse_ip(peer)
    if peer_ip is None:
        return "", False
    listed = _hosts(proxies)
    if peer_ip not in listed:
        return str(peer_ip), False                          # nobody vouches for a header: it is ignored
    raw = ""
    for key, value in (headers or {}).items():
        if isinstance(key, str) and key.lower() == HEADER and isinstance(value, str):
            raw = value
    hops = [h.strip() for h in raw.split(",")][-HOPS_MAX:] if raw.strip() else []
    for hop in reversed(hops):                                  # from our side outwards
        ip = parse_ip(hop)
        if ip is None:
            return "", True                                     # a hop that is not an address: do not guess
        if ip not in listed:
            return str(ip), True
    return str(peer_ip), True


def client_zone(zones: ZoneMap, peer: object, headers: Mapping[str, str] | None = None, proxies: Iterable[str] = ()) -> ClientZone:
    address, proxied = client_address(peer, headers, proxies)
    return ClientZone(address, zones.zone_of(address) if address else UNKNOWN, proxied)
