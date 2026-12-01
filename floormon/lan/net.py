"""Which address the staff door may listen on."""
from __future__ import annotations

import ipaddress
import socket

PRIVATE_NETWORKS = tuple(ipaddress.ip_network(n) for n in
                         ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
LOOPBACK = ipaddress.ip_network("127.0.0.0/8")


def _address(value: object) -> ipaddress.IPv4Address | None:
    try:
        return ipaddress.IPv4Address(str(value))
    except ValueError:
        return None


def is_lan_or_local(value: object) -> bool:
    address = _address(value)
    return address is not None and (address in LOOPBACK
                                    or any(address in n for n in PRIVATE_NETWORKS))


def check_bind(value: str) -> str:
    """The address, if it is one of this network's own; never "every interface" or public."""
    if not is_lan_or_local(value):
        raise ValueError(f"the staff door listens on a private network address only, not {value!r}")
    return str(_address(value))


def primary_address() -> str:
    """This machine's private address on the way to the router.  Sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))          # a documentation address: only picks a route
            found = probe.getsockname()[0]
        except OSError:
            found = ""
    address = _address(found)
    if address is None or not any(address in n for n in PRIVATE_NETWORKS):
        raise ValueError("no private network address found; give one with --lan 192.168.x.x")
    return found
