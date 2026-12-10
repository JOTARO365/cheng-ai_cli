"""Ask the local network whether an IPv4 neighbour is there (ARP).

Many phones and computers ignore ping but must answer ARP to stay on the
network.  Windows only: ResolveIpNetEntry2 drops the cached entry and sends a
new ARP request, so an old cache entry cannot make a gone device look present
(SendARP, in contrast, answers from the cache).  No administrator rights are
needed.

An answer proves that the device's network interface is reachable, not that the
operating system or its services work.
"""
from __future__ import annotations

import ctypes
import ipaddress
import logging
import sys
from typing import Optional

from floormon.probes import scan_allowlist

__all__ = ["arp_alive", "arp_owner"]

log = logging.getLogger(__name__)

_AF_INET = 2
_NO_ERROR = 0
_ROUTE_DIRECT = 3          # MIB_IPROUTE_TYPE_DIRECT: the destination is on-link


class _SockaddrInet(ctypes.Structure):
    """SOCKADDR_INET holding an IPv4 address (28 bytes, as large as the IPv6 form)."""

    _fields_ = [("family", ctypes.c_ushort), ("port", ctypes.c_ushort),
                ("addr", ctypes.c_ubyte * 4), ("rest", ctypes.c_uint32 * 5)]


class _IpNetRow2(ctypes.Structure):
    """MIB_IPNET_ROW2."""

    _fields_ = [("address", _SockaddrInet), ("interface_index", ctypes.c_uint32),
                ("interface_luid", ctypes.c_uint64), ("mac", ctypes.c_ubyte * 32),
                ("mac_length", ctypes.c_uint32), ("state", ctypes.c_int),
                ("flags", ctypes.c_ubyte), ("reachability_time", ctypes.c_uint32)]


class _IpForwardRow(ctypes.Structure):
    """MIB_IPFORWARDROW: fourteen 32-bit fields."""

    _fields_ = [(name, ctypes.c_uint32) for name in (
        "dest", "mask", "policy", "next_hop", "if_index", "type", "proto", "age",
        "next_hop_as", "metric1", "metric2", "metric3", "metric4", "metric5")]


def _direct_interface(address: ipaddress.IPv4Address) -> Optional[int]:
    """Interface that reaches *address* without a router, else None."""
    route = _IpForwardRow()
    # IPAddr is the four address bytes as they sit in memory (network order).
    dest = int.from_bytes(address.packed, "little")
    code = ctypes.windll.iphlpapi.GetBestRoute(
        ctypes.c_uint32(dest), ctypes.c_uint32(0), ctypes.byref(route))
    if code != _NO_ERROR or route.type != _ROUTE_DIRECT:
        return None
    return int(route.if_index)


def resolve_mac(address: ipaddress.IPv4Address, interface: int) -> Optional[bytes]:
    """Send a fresh ARP request; the hardware address that answered, or None.  An address outside the scan allowlist is not asked."""
    if not scan_allowlist.allowed(address):
        return None
    row = _IpNetRow2()
    row.address.family = _AF_INET
    row.address.addr[:] = address.packed
    row.interface_index = interface
    code = ctypes.windll.iphlpapi.ResolveIpNetEntry2(ctypes.byref(row), None)
    if code != _NO_ERROR or not 0 < row.mac_length <= len(row.mac):
        return None
    mac = bytes(row.mac[: row.mac_length])
    return mac if any(mac) else None


def _resolve(address: ipaddress.IPv4Address, interface: int) -> bool:
    return resolve_mac(address, interface) is not None


def arp_owner(host: str) -> str:
    """The hardware address (aa:bb:cc:dd:ee:ff) that answers a fresh ARP request for *host*, or "" when it cannot be told.

    Same limits as arp_alive (Windows, on-link IPv4 only).  A fresh request, never the cache: an old entry cannot name a machine that is gone."""
    if sys.platform != "win32":
        return ""
    try:
        address = ipaddress.IPv4Address(host)
        if address.is_loopback or address.is_multicast or address.is_unspecified:
            return ""
        interface = _direct_interface(address)
        mac = resolve_mac(address, interface) if interface is not None else None
        return ":".join(f"{b:02x}" for b in mac) if mac and len(mac) == 6 else ""
    except (ValueError, OSError, AttributeError) as exc:
        log.debug("arp: cannot name the owner of %s: %s", host, exc)
        return ""


def arp_alive(host: str) -> Optional[bool]:
    """True/False when ARP can tell, None when it cannot.

    None for a host name, an address behind a router, this computer's loopback,
    a platform other than Windows, or a failing system call.
    """
    if sys.platform != "win32":
        return None
    try:
        address = ipaddress.IPv4Address(host)
        if address.is_loopback or address.is_multicast or address.is_unspecified:
            return None
        if not scan_allowlist.allowed(address):
            return None                                 # not asked: "cannot tell", never "gone"
        interface = _direct_interface(address)
        if interface is None:
            return None
        return _resolve(address, interface)
    except (ValueError, OSError, AttributeError) as exc:
        log.debug("arp: cannot check %s: %s", host, exc)
        return None
