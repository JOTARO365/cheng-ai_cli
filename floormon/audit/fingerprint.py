"""Who made it and what it probably is.  A guess, said as a guess: every answer carries how sure it is and why."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# A short list of prefixes that are well known; add more in oui.csv (prefix,vendor) beside the scope file.
OUI = {
    "00-50-56": "VMware", "00-0C-29": "VMware", "00-15-5D": "Microsoft (Hyper-V)", "08-00-27": "Oracle (VirtualBox)",
    "52-54-00": "QEMU/KVM", "00-00-0C": "Cisco", "B8-27-EB": "Raspberry Pi", "DC-A6-32": "Raspberry Pi",
}
_CAMERA = re.compile(r"camera|ipcam|\bipc\b|\bnvr\b|\bdvr\b|hikvision|dahua|onvif|rtsp", re.I)
_PRINTER = re.compile(r"printer|laserjet|officejet|deskjet|brother|epson|canon|jetdirect|kyocera|ricoh", re.I)
KINDS = ("camera", "printer", "switch", "server", "pc", "web_device", "unknown")


@dataclass
class Fingerprint:
    vendor: str = ""
    kind: str = "unknown"
    confidence: str = "low"
    why: list[str] = field(default_factory=list)
    randomised: bool = False


def vendor_of(mac: str, extra: dict[str, str] | None = None) -> str:
    prefix = mac.upper().replace(":", "-")[:8]
    return (extra or {}).get(prefix) or OUI.get(prefix, "")


def is_randomised(mac: str) -> bool:
    """The "locally administered" bit: a made-up address (a phone's private address, a virtual machine)."""
    try:
        return bool(int(mac[:2], 16) & 0x02)
    except ValueError:
        return False


def guess(mac: str, ports: list[int], banner: str, onvif: bool, extra_oui: dict[str, str] | None = None) -> Fingerprint:
    fp = Fingerprint(vendor=vendor_of(mac, extra_oui), randomised=bool(mac) and is_randomised(mac))
    p = set(ports)
    if onvif or 554 in p or _CAMERA.search(banner or ""):
        fp.kind, fp.confidence = "camera", "high" if (onvif or _CAMERA.search(banner or "")) else "medium"
        fp.why.append("onvif or camera words" if fp.confidence == "high" else "port 554 (RTSP)")
    elif 9100 in p or _PRINTER.search(banner or ""):
        fp.kind, fp.confidence = "printer", "high" if _PRINTER.search(banner or "") else "medium"
        fp.why.append("printer words" if fp.confidence == "high" else "port 9100 (raw printing)")
    elif fp.vendor == "Cisco" and 22 in p:
        fp.kind, fp.confidence = "switch", "medium"
        fp.why.append("Cisco address and SSH")
    elif p & {80, 443, 8000, 8080} and not p & {22}:
        fp.kind, fp.confidence = "web_device", "low"
        fp.why.append("answers on a web port only")
    elif 22 in p:
        fp.kind, fp.confidence = "server", "low"
        fp.why.append("answers on SSH")
    if fp.randomised:
        fp.why.append("made-up MAC: the vendor cannot be read")
        fp.vendor = ""
    return fp
