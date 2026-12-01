"""Address ranges an administrator writes down, checked against the floor plans.

The system never guesses a range.  Nothing here changes anything on the network;
a suggested free address is only a suggestion.
"""
from __future__ import annotations

import ipaddress
from typing import Callable

from floormon.accounts.service import DEPARTMENTS
from floormon.userfloors.model import DEVICE_TYPES
from floormon.work.triage import clean

RANGES_MAX = 50
SIZE_MAX = 65536
RESERVED_MAX = 100
NAME_MAX = 60
ASKED_MAX = 20                     # addresses asked on the network for one suggestion
_PRIVATE = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


class AssetError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _address(text: str) -> ipaddress.IPv4Address:
    try:
        return ipaddress.IPv4Address(text.strip())
    except ValueError:
        raise AssetError("bad_address") from None


def span(text: object) -> tuple[ipaddress.IPv4Address, ipaddress.IPv4Address]:
    """(first, last) usable address of "192.168.1.0/24" or "192.168.1.10-192.168.1.99"."""
    if not isinstance(text, str) or not text.strip() or len(text) > 40:
        raise AssetError("bad_range")
    if "/" in text:
        try:
            network = ipaddress.IPv4Network(text.strip(), strict=True)
        except ValueError:
            raise AssetError("bad_range") from None
        first, last = network[0], network[-1]
        if network.num_addresses > 2:             # not the network and broadcast addresses
            first, last = first + 1, last - 1
    else:
        parts = text.split("-")
        if len(parts) != 2:
            raise AssetError("bad_range")
        first, last = _address(parts[0]), _address(parts[1])
    if last < first or int(last) - int(first) >= SIZE_MAX:
        raise AssetError("bad_range")
    if not any(first in n and last in n for n in _PRIVATE):
        raise AssetError("not_private")
    return first, last


def new_range(data: object, existing: list[dict]) -> dict:
    """The checked fields of a range; it may not overlap another one."""
    if not isinstance(data, dict):
        raise AssetError("bad_request")
    name = clean(data.get("name"), NAME_MAX)
    if not name:
        raise AssetError("name_required")
    first, last = span(data.get("addresses"))
    dept = data.get("dept") or ""
    kinds = data.get("kinds") or []
    reserved = data.get("reserved") or []
    if dept not in ("", *DEPARTMENTS) or not isinstance(kinds, list) or not isinstance(reserved, list):
        raise AssetError("bad_request")
    if any(k not in DEVICE_TYPES for k in kinds):
        raise AssetError("bad_request")
    if len(reserved) > RESERVED_MAX or any(not isinstance(r, str) for r in reserved):
        raise AssetError("bad_reserved")
    kept = sorted({_address(r) for r in reserved if r.strip()})
    if any(not first <= address <= last for address in kept):
        raise AssetError("bad_reserved")
    for other in existing:
        if first <= _address(other["last"]) and _address(other["first"]) <= last:
            raise AssetError("overlaps", 409)
    return {"name": name, "first": str(first), "last": str(last), "dept": dept,
            "kinds": sorted(set(kinds)), "reserved": [str(a) for a in kept]}


def _holding(ranges: list[dict], address: ipaddress.IPv4Address) -> dict | None:
    return next((r for r in ranges
                 if _address(r["first"]) <= address <= _address(r["last"])), None)


def addressed(rows: list[dict]) -> list[tuple[ipaddress.IPv4Address, dict]]:
    found = []
    for row in rows:
        try:
            found.append((ipaddress.IPv4Address(str(row.get("ip") or "").strip()), row))
        except ValueError:
            continue
    return found


def check(ranges: list[dict], rows: list[dict]) -> dict:
    """How each range is used, and what does not fit.  *rows*: name, ip, kind, dept."""
    placed = addressed(rows)
    by_address: dict = {}
    for address, row in placed:
        by_address.setdefault(address, []).append(row)
    problems: list[dict] = []
    for address, owners in sorted(by_address.items()):
        if len(owners) > 1:
            problems.append({"code": "duplicate", "ip": str(address),
                             "devices": [o["name"] for o in owners], "range": ""})
    for address, row in sorted(placed, key=lambda found: (found[0], str(found[1].get("name", "")))):
        found = _holding(ranges, address)
        if found is None:
            if ranges:
                problems.append({"code": "outside", "ip": str(address), "devices": [row["name"]],
                                 "range": ""})
            continue
        for code, wrong in (
                ("reserved_used", str(address) in found["reserved"]),
                ("wrong_kind", bool(found["kinds"]) and row.get("kind") not in found["kinds"]),
                ("wrong_dept", bool(found["dept"] and row.get("dept")) and row["dept"] != found["dept"])):
            if wrong:
                problems.append({"code": code, "ip": str(address), "devices": [row["name"]],
                                 "range": found["name"]})
    shown = []
    for item in ranges:
        first, last = _address(item["first"]), _address(item["last"])
        used = {a for a in by_address if first <= a <= last}
        taken = used | {_address(r) for r in item["reserved"]}
        size = int(last) - int(first) + 1
        shown.append({**item, "size": size, "used": len(used), "free": size - len(taken)})
    return {"ranges": shown, "problems": problems}


def suggest(item: dict, rows: list[dict], ask: Callable[[str], str | None]) -> dict:
    """An address of the range that no listed device uses.  *ask* returns the hardware
    that answers there, "" for nobody, None when this computer cannot ask."""
    first, last = _address(item["first"]), _address(item["last"])
    taken = {a for a, _ in addressed(rows)} | {_address(r) for r in item["reserved"]}
    address, asked = first, 0
    while address <= last:
        if address not in taken:
            answer = ask(str(address))
            if answer is None:
                return {"ip": str(address), "checked": False, "answered": asked}
            if answer == "":
                return {"ip": str(address), "checked": True, "answered": asked}
            asked += 1
            if asked >= ASKED_MAX:
                raise AssetError("all_answer", 409)
        address += 1
    raise AssetError("range_full", 409)
