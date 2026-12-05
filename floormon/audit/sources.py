"""Where observations come from.  Each source only reads.  The Sim network stands in for a real one in tests."""
from __future__ import annotations

import re
import socket
import subprocess
from dataclasses import dataclass, field
from typing import Iterable, Protocol

from floormon.devices.addresses import is_stable  # noqa: F401  (a randomised or virtual MAC is told apart in fingerprint)

from .scope import PORTS

_ARP = re.compile(r"(?P<ip>\d{1,3}(?:\.\d{1,3}){3})\)?\s+(?:at\s+|\S+\s+)?(?P<mac>(?:[0-9a-fA-F]{2}[-:]){5}[0-9a-fA-F]{2})")
CONNECT_SEC = 1.0
BANNER_MAX = 200


@dataclass
class Observation:
    ip: str
    mac: str = ""
    ports: list[int] = field(default_factory=list)
    banner: str = ""
    onvif: bool = False
    firmware: str = ""
    source: str = ""


def norm_mac(text: str) -> str:
    return text.strip().upper().replace(":", "-")


def parse_arp(text: str) -> dict[str, str]:
    """The table printed by `arp -a` (Windows or Linux): ip -> MAC.  Broadcast, multicast and empty entries are left out."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = _ARP.search(line)
        if not m:
            continue
        mac = norm_mac(m.group("mac"))
        if mac in ("FF-FF-FF-FF-FF-FF", "00-00-00-00-00-00") or mac.startswith("01-00-5E"):
            continue
        out[m.group("ip")] = mac
    return out


class Network(Protocol):
    def arp(self) -> dict[str, str]: ...
    def open_ports(self, ip: str, ports: Iterable[int]) -> tuple[list[int], str]: ...
    def rtsp(self, ip: str, port: int) -> int | None: ...
    def onvif(self, ip: str) -> bool: ...
    def firmware(self, ip: str) -> str: ...


class RealNetwork:
    """The computer's own ARP table, and plain connections to the short list of ports.  Nothing is sent that
    asks for a login; nothing is read beyond a short banner."""

    def arp(self) -> dict[str, str]:
        done = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=15, check=False)  # nosec B603 B607 - fixed command, no input
        return parse_arp(done.stdout)

    def open_ports(self, ip: str, ports: Iterable[int]) -> tuple[list[int], str]:
        found, banner = [], ""
        for port in ports:
            try:
                with socket.create_connection((ip, port), timeout=CONNECT_SEC) as conn:
                    found.append(port)
                    if port in (80, 8000, 8080) and not banner:
                        conn.settimeout(CONNECT_SEC)
                        conn.sendall(b"HEAD / HTTP/1.0\r\n\r\n")
                        banner = conn.recv(BANNER_MAX).decode("latin-1", "replace")
            except OSError:
                continue
        return found, banner

    def rtsp(self, ip: str, port: int) -> int | None:
        try:
            with socket.create_connection((ip, port), timeout=CONNECT_SEC) as conn:
                conn.settimeout(CONNECT_SEC)
                conn.sendall(f"DESCRIBE rtsp://{ip}:{port}/ RTSP/1.0\r\nCSeq: 1\r\n\r\n".encode("ascii"))
                head = conn.recv(256).decode("latin-1", "replace")
        except OSError:
            return None
        m = re.match(r"RTSP/1\.\d (\d{3})", head)
        return int(m.group(1)) if m else None

    def onvif(self, ip: str) -> bool:
        return False                                   # WS-Discovery is multicast; not done from here

    def firmware(self, ip: str) -> str:
        return ""                                      # read only from what a device shows without a login; none here


@dataclass
class SimDevice:
    mac: str
    ports: tuple[int, ...] = ()
    banner: str = ""
    rtsp: int | None = None
    onvif: bool = False
    firmware: str = ""


class SimNetwork:
    """A pretend network.  Keeps a log of what was asked so that tests can see that nothing outside the scope was touched."""

    def __init__(self, devices: dict[str, SimDevice]) -> None:
        self.devices = devices
        self.touched: list[tuple[str, str]] = []

    def arp(self) -> dict[str, str]:
        return {ip: norm_mac(d.mac) for ip, d in self.devices.items()}

    def open_ports(self, ip: str, ports: Iterable[int]) -> tuple[list[int], str]:
        self.touched.append(("ports", ip))
        dev = self.devices.get(ip)
        return ([p for p in ports if dev and p in dev.ports], dev.banner if dev else "")

    def rtsp(self, ip: str, port: int) -> int | None:
        self.touched.append(("rtsp", ip))
        dev = self.devices.get(ip)
        return dev.rtsp if dev and port in dev.ports else None

    def onvif(self, ip: str) -> bool:
        dev = self.devices.get(ip)
        return bool(dev and dev.onvif)

    def firmware(self, ip: str) -> str:
        dev = self.devices.get(ip)
        return dev.firmware if dev else ""


def short_ports() -> tuple[int, ...]:
    return PORTS
