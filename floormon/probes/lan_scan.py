"""List the devices that are on this computer's own network right now.

Every address of the local subnet is asked with ARP (see arp.py), so devices that
ignore ping are found too.  Only the subnet of the default network card is
scanned, only if it is private, and never more than 256 addresses.  No ports are
touched and nothing leaves the network (host names come from the local resolver).
Windows only.
"""
from __future__ import annotations

import concurrent.futures
import ctypes
import ipaddress
import socket
import sys
from dataclasses import dataclass
from typing import Callable, Optional

from floormon.probes import arp, scan_allowlist

__all__ = ["LanScanError", "LocalNetwork", "scan_lan"]

_WORKERS = 128
_NAME_TIMEOUT_SEC = 3.0
_OUTSIDE = ipaddress.IPv4Address("8.8.8.8")   # only used to look up the default route
_PRIVATE = tuple(ipaddress.ip_network(n)
                 for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


class LanScanError(RuntimeError):
    """The scan cannot be done on this computer right now."""


@dataclass(frozen=True)
class LocalNetwork:
    address: ipaddress.IPv4Address       # this computer
    network: ipaddress.IPv4Network       # what will be scanned
    gateway: Optional[ipaddress.IPv4Address]
    interface: int
    truncated: bool                      # the real subnet is larger than scanned


class _AddrRow(ctypes.Structure):
    """MIB_IPADDRROW."""

    _fields_ = [("addr", ctypes.c_uint32), ("index", ctypes.c_uint32),
                ("mask", ctypes.c_uint32), ("bcast", ctypes.c_uint32),
                ("reasm", ctypes.c_uint32), ("unused", ctypes.c_ushort),
                ("type", ctypes.c_ushort)]


def _ip(value: int) -> ipaddress.IPv4Address:
    """A Windows IPAddr (network-order bytes read as a number) as an address."""
    return ipaddress.IPv4Address(value.to_bytes(4, "little"))


def plan_network(address: ipaddress.IPv4Address, mask: ipaddress.IPv4Address,
                 gateway: Optional[ipaddress.IPv4Address], interface: int) -> LocalNetwork:
    """The part of the subnet that may be scanned."""
    if not any(address in net for net in _PRIVATE):
        raise LanScanError("the network of this computer is not a private network")
    network = ipaddress.IPv4Network(f"{address}/{mask}", strict=False)
    truncated = network.prefixlen < 24
    if truncated:
        network = ipaddress.IPv4Network(f"{address}/24", strict=False)
    return LocalNetwork(address, network, gateway, interface, truncated)


def _local_network() -> LocalNetwork:
    if sys.platform != "win32":
        raise LanScanError("finding devices works only when the server runs on Windows")
    iphlpapi = ctypes.windll.iphlpapi
    route = arp._IpForwardRow()
    if iphlpapi.GetBestRoute(
            ctypes.c_uint32(int.from_bytes(_OUTSIDE.packed, "little")),
            ctypes.c_uint32(0), ctypes.byref(route)) != 0:
        raise LanScanError("this computer has no default network")
    size = ctypes.c_uint32(0)
    iphlpapi.GetIpAddrTable(None, ctypes.byref(size), False)
    buffer = ctypes.create_string_buffer(size.value or 4)
    if iphlpapi.GetIpAddrTable(buffer, ctypes.byref(size), False) != 0:
        raise LanScanError("cannot read the addresses of this computer")
    count = ctypes.c_uint32.from_buffer(buffer).value
    rows = (_AddrRow * count).from_buffer(buffer, 4)
    for row in rows:
        if row.index == route.if_index and row.addr:
            gateway = _ip(route.next_hop) if route.next_hop else None
            return plan_network(_ip(row.addr), _ip(row.mask), gateway, row.index)
    raise LanScanError("the default network card has no IPv4 address")


def _host_name(ip: str) -> str:
    try:
        return socket.gethostbyaddr(ip)[0]
    except OSError:
        return ""


def scan_lan(
    *,
    local: Callable[[], LocalNetwork] = _local_network,
    resolve: Callable[[ipaddress.IPv4Address, int], Optional[bytes]] = arp.resolve_mac,
    name_of: Callable[[str], str] = _host_name,
) -> dict:
    """Ask every address; return {network, truncated, devices}.  Takes some seconds."""
    here = local()
    if not scan_allowlist.covers(here.network):
        raise LanScanError("the scan allowlist (floormon/devices/scan_allowlist.yaml) does not cover this network")
    hosts = list(here.network.hosts())
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=_WORKERS)
    try:
        answers = pool.map(lambda host: (host, resolve(host, here.interface)), hosts)
        found = [(host, mac) for host, mac in answers if mac]
        names = {pool.submit(name_of, str(host)): host for host, _ in found}
        done, _slow = concurrent.futures.wait(names, timeout=_NAME_TIMEOUT_SEC)
        by_host = {names[f]: f.result() for f in done if f.exception() is None}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    devices = []
    for host, mac in found:
        name = by_host.get(host, "")
        devices.append({
            "ip": str(host),
            "mac": "-".join(f"{b:02X}" for b in mac),
            "name": "" if name == str(host) else name,
            "gateway": host == here.gateway,
            "self": host == here.address,
        })
    return {"network": str(here.network), "truncated": here.truncated, "devices": devices}
