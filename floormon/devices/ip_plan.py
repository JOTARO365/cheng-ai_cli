"""The IP plan (SET-IP): the networks, and which addresses are for what.  The one place ranges are written down.

Two layers: a network (CIDR, VLAN, gateway) and sub-ranges inside it, each for a room, department, device types and/or one device.  The more specific rule wins
(device > type > room > department); no rule for a device means nothing to say about it.  `judge` is the one place that decides whether an address fits: the
"try it" box, the list of what does not fit and (later) the warnings all ask it.  Nothing here changes anything on the network.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from floormon.accounts.service import DEPARTMENTS
from floormon.userfloors.model import DEVICE_TYPES
from floormon.work.triage import clean

log = logging.getLogger(__name__)

TYPES = (*DEVICE_TYPES, "ot")                       # "ot": whatever is marked as a control device
MODES = ("", "dhcp", "static", "reservation", "blocked")          # "": not said (ranges moved over from the asset register)
NETWORKS_MAX, RANGES_MAX, RESERVED_MAX = 64, 256, 100          # the asset register allowed 50 ranges, each may need its own network
_PRIVATE = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_SCOPES = ("device", "types", "room", "dept")


class PlanError(ValueError):
    def __init__(self, code: str, detail: str = "", status: int = 400) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail, self.status = code, detail, status


def _address(value: object) -> ipaddress.IPv4Address:
    try:
        if not isinstance(value, str):
            raise ValueError
        return ipaddress.IPv4Address(value.strip())
    except ValueError:
        raise PlanError("bad_address", str(value)[:40]) from None


def _text(value: object, limit: int) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise PlanError("bad_request")
    return clean(value, limit)


def checked(data: object) -> dict:
    """A whole plan, checked: {"networks": [...], "ranges": [...]}.  Ranges lie inside one declared network and do not overlap."""
    if not isinstance(data, dict) or not isinstance(data.get("networks"), list) or not isinstance(data.get("ranges"), list):
        raise PlanError("bad_request")
    if len(data["networks"]) > NETWORKS_MAX or len(data["ranges"]) > RANGES_MAX:
        raise PlanError("too_many")
    networks, nets = [], []
    for row in data["networks"]:
        if not isinstance(row, dict):
            raise PlanError("bad_request")
        name = _text(row.get("name"), 32)
        if not name or any(n["name"] == name for n in networks):
            raise PlanError("name_twice", name)
        try:
            net = ipaddress.IPv4Network(str(row.get("cidr", "")).strip(), strict=True)
        except ValueError:
            raise PlanError("cidr_bad", name) from None
        if "/" not in str(row.get("cidr")) or not 8 <= net.prefixlen <= 30:
            raise PlanError("cidr_bad", name)
        if not any(net.subnet_of(p) for p in _PRIVATE):
            raise PlanError("not_private", name)
        if any(net.overlaps(other) for other in nets):
            raise PlanError("net_overlap", name)
        gw = ""
        if row.get("gw"):
            address = _address(row["gw"])
            if address not in net or address in (net.network_address, net.broadcast_address):
                raise PlanError("gateway_outside", name)
            gw = str(address)
        vlan = str(row.get("vlan") or "").strip()
        if vlan and not (vlan.isdigit() and 1 <= int(vlan) <= 4094):
            raise PlanError("vlan_bad", name)
        nets.append(net)
        networks.append({"name": name, "cidr": str(net), "vlan": vlan, "gw": gw})
    ranges: list[dict] = []
    for row in data["ranges"]:
        if not isinstance(row, dict):
            raise PlanError("bad_request")
        first, last = _address(row.get("from")), _address(row.get("to"))
        label = f"{first}-{last}"
        if last < first:
            raise PlanError("range_backwards", label)
        home = next((n for n in nets if first in n and last in n), None)
        if home is None:
            raise PlanError("range_outside", label)
        if first == home.network_address or last == home.broadcast_address:
            raise PlanError("range_edges", label)
        clash = next((r for r in ranges if first <= _address(r["to"]) and _address(r["from"]) <= last), None)
        if clash:
            raise PlanError("range_overlap", f"{clash['from']}-{clash['to']}")
        mode, manage, action = row.get("mode", ""), row.get("manage", "check"), row.get("action", "notify")
        types = row.get("types") or []
        reserved_in = row.get("reserved") or []
        if mode not in MODES or manage not in ("check", "self") or action not in ("notify", "ticket") or not isinstance(types, list) or any(t not in TYPES for t in types):
            raise PlanError("bad_request")
        if not isinstance(reserved_in, list) or len(reserved_in) > RESERVED_MAX:
            raise PlanError("reserved_bad", label)
        reserved = sorted({_address(r) for r in reserved_in if r != ""})
        if any(not first <= a <= last for a in reserved):
            raise PlanError("reserved_bad", label)
        dept, room, device = _text(row.get("dept"), 32), _text(row.get("room"), 64), _text(row.get("device"), 64)
        if dept and dept not in DEPARTMENTS:
            raise PlanError("bad_request")
        if mode == "blocked":                      # nobody may: who it is for has no meaning
            dept = room = device = manage = ""
            types, manage = [], "check"
        ranges.append({"id": 0, "name": _text(row.get("name"), 60), "from": str(first), "to": str(last), "room": room, "dept": dept, "types": sorted(set(types)),
                       "device": device, "mode": mode, "manage": manage, "action": action, "reserved": [str(a) for a in reserved]})
    ranges.sort(key=lambda r: int(_address(r["from"])))
    for row in ranges:
        row["id"] = int(_address(row["from"]))      # ranges do not overlap, so the start names one; it stays the same across saves
    return {"networks": networks, "ranges": ranges}


def _scoped(r: dict) -> bool:
    return any(r[k] for k in _SCOPES)


def _rank(r: dict) -> tuple:
    return tuple(bool(r[k]) for k in _SCOPES)


def _kinds(plan: dict, device: dict) -> set[str]:
    """What the device counts as.  A marked control device goes by the control-device rules when the plan has any, not by "PC" or whatever it is built as."""
    if device.get("ot") and any("ot" in r["types"] for r in plan["ranges"]):
        return {"ot"}
    return {device.get("kind", "")}


def _matches(r: dict, device: dict, kinds: set[str]) -> bool:
    return ((not r["device"] or r["device"] == device.get("id")) and (not r["types"] or bool(kinds & set(r["types"])))
            and (not r["room"] or r["room"] == device.get("room")) and (not r["dept"] or r["dept"] == device.get("dept")))


def _kept_for_others(r: dict, device: dict, kinds: set[str]) -> str:
    """Why this range is for somebody else: "kind", "dept", "room", "device" or "".  A device whose department nobody filled in is not called wrong for it."""
    if r["device"] and r["device"] != device.get("id"):
        return "device"
    if r["types"] and not kinds & set(r["types"]):
        return "kind"
    if r["dept"] and device.get("dept") and r["dept"] != device["dept"]:
        return "dept"
    if r["room"] and r["room"] != device.get("room"):
        return "room"
    return ""


def _holds(r: dict, address: ipaddress.IPv4Address) -> bool:
    return _address(r["from"]) <= address <= _address(r["to"])


def judge(plan: dict, device: dict, ip: str, taken: set[str] = frozenset()) -> dict:
    """Does *device* belong at *ip*?  {"ok": bool, "code": str, ...}.  *taken*: addresses other devices use (for the suggestion)."""
    address = _address(ip)
    if not plan["networks"]:
        return {"ok": True, "code": "no_plan"}
    if not any(address in ipaddress.IPv4Network(n["cidr"]) for n in plan["networks"]):
        return {"ok": False, "code": "outside_network"}
    inside = next((r for r in plan["ranges"] if _holds(r, address)), None)
    if inside and inside["mode"] == "blocked":
        return {"ok": False, "code": "blocked", "range": inside, "action": inside["action"]}
    if inside and str(address) in inside["reserved"]:
        return {"ok": False, "code": "reserved", "range": inside, "action": inside["action"]}
    kinds = _kinds(plan, device)
    mine = sorted((r for r in plan["ranges"] if r["mode"] != "blocked" and _scoped(r) and _matches(r, device, kinds)), key=_rank, reverse=True)
    if not mine:
        why = _kept_for_others(inside, device, kinds) if inside else ""
        if why:
            return {"ok": False, "code": "other_scope", "why": why, "range": inside, "action": inside["action"]}
        return {"ok": True, "code": "no_rule"}
    if (inside and inside["dept"] and not device.get("dept") and not _kept_for_others(inside, device, kinds)
            and (not mine or _rank(inside) >= _rank(mine[0]))):            # a rule more specific than that range still moves it
        # Only the department is unknown: where it is now may well be its department's range, so it is not sent elsewhere.
        return {"ok": True, "code": "self" if inside["manage"] == "self" else "in_range", "range": inside}
    best = [r for r in mine if _rank(r) == _rank(mine[0])]
    managed = next((r for r in best if r["manage"] == "self"), None)
    if managed:
        return {"ok": True, "code": "self", "range": managed}
    hit = next((r for r in best if _holds(r, address)), None)
    if hit:
        return {"ok": True, "code": "in_range", "range": hit}
    free = ""
    if best[0]["mode"] != "dhcp":                  # a DHCP address is the router's to give
        a, last = _address(best[0]["from"]), _address(best[0]["to"])
        while a <= last and not free:
            if str(a) not in taken and str(a) not in best[0]["reserved"]:
                free = str(a)
            a += 1
    return {"ok": False, "code": "wrong_range", "range": best[0], "expected": [f"{r['from']}-{r['to']}" for r in best], "suggest": free, "action": best[0]["action"]}


def code_of(verdict: dict) -> str:
    """What a "does not fit" verdict is called in lists and warnings."""
    code = {"outside_network": "outside", "blocked": "reserved_used", "reserved": "reserved_used", "wrong_range": "wrong_range"}.get(verdict["code"])
    return code or {"dept": "wrong_dept", "room": "wrong_room"}.get(verdict["why"], "wrong_kind")       # else: a range kept for others


def problems(plan: dict, rows: list[dict]) -> list[dict]:
    """What does not fit, in the shape the asset register shows: {"code", "ip", "devices", "range"}.  *rows*: id, name, ip, kind, room, dept, ot."""
    placed = []
    for row in rows:
        try:
            placed.append((_address(str(row.get("ip") or "")), row))
        except PlanError:
            continue
    placed.sort(key=lambda found: (found[0], str(found[1].get("name", ""))))
    by_address: dict = {}
    for address, row in placed:
        by_address.setdefault(address, []).append(row)
    found = [{"code": "duplicate", "ip": str(a), "devices": [o["name"] for o in owners], "range": ""} for a, owners in by_address.items() if len(owners) > 1]
    for address, row in placed:
        verdict = judge(plan, row, str(address))
        if verdict["ok"]:
            continue
        r = verdict.get("range") or {}
        found.append({"code": code_of(verdict), "ip": str(address), "devices": [row["name"]], "range": r.get("name") or (f"{r['from']}-{r['to']}" if r else "")})
    return found


def as_asset_ranges(plan: dict) -> list[dict]:
    """The ranges in the asset register's shape (it shows how full each one is, and suggests a free address).  Reserved-for-nobody ranges have no free address."""
    return [{"id": r["id"], "name": r["name"] or f"{r['from']}-{r['to']}", "first": r["from"], "last": r["to"], "dept": r["dept"],
             "kinds": [t for t in r["types"] if t != "ot"], "reserved": r["reserved"]} for r in plan["ranges"] if r["mode"] != "blocked"]


def from_asset_ranges(old: list[dict]) -> dict:
    """The ranges written in the asset register before this plan existed, each inside a network made around it (/24, or wider when a range needs it)."""
    nets: list[ipaddress.IPv4Network] = []
    taken = []
    for item in old:
        first, last = _address(item["first"]), _address(item["last"])
        # The register allowed a range to start at x.x.x.0 or end at .255: those two are not addresses a device can have, so they are left out.
        if int(first) % 256 == 0 and last > first:
            first += 1
        if int(last) % 256 == 255 and last > first:
            last -= 1
        if first == last and int(first) % 256 in (0, 255):
            log.warning("ip plan: old range %s-%s is not a device address and is not taken over", item["first"], item["last"])
            continue
        taken.append({**item, "first": str(first), "last": str(last), "reserved": [a for a in item.get("reserved", []) if first <= _address(a) <= last]})
        net = ipaddress.IPv4Network(f"{first}/24", strict=False)
        while net.prefixlen > 8 and (last not in net or first == net.network_address or last == net.broadcast_address
                                     or any(net.overlaps(n) and not n.subnet_of(net) for n in nets)):
            net = net.supernet()
        nets = [n for n in nets if not n.subnet_of(net)]
        if not any(net.subnet_of(n) for n in nets):
            nets.append(net)
    return checked({"networks": [{"name": str(n), "cidr": str(n)} for n in sorted(nets)],
                    "ranges": [{"name": i["name"], "from": i["first"], "to": i["last"], "dept": i.get("dept", ""), "types": i.get("kinds", []),
                                "reserved": i.get("reserved", [])} for i in taken]})


class _Span:
    """First to last address, with what the relocation checker asks of a network: contains, usable hosts, version, a readable name."""
    version = 4

    def __init__(self, first: ipaddress.IPv4Address, last: ipaddress.IPv4Address) -> None:
        self.first, self.last = first, last

    def __contains__(self, address: ipaddress.IPv4Address) -> bool:
        return address.version == 4 and self.first <= address <= self.last

    def hosts(self):
        return (ipaddress.IPv4Address(n) for n in range(int(self.first), int(self.last) + 1))

    def __str__(self) -> str:
        return f"{self.first}-{self.last}"


@dataclass(frozen=True)
class _RoomRange:
    room: str
    net: _Span
    reserved: frozenset


@dataclass(frozen=True)
class RoomRanges:
    """The plan's ranges that belong to a room and to nothing narrower, for the relocation checker (T-90).  A range for a type, department or one device
    says nothing about "this room", and one the users manage themselves is not judged."""
    ranges: tuple[_RoomRange, ...]

    def range_of(self, ip: object) -> _RoomRange | None:
        try:
            address = ipaddress.IPv4Address(ip) if isinstance(ip, str) else None
        except ValueError:
            return None
        return next((r for r in self.ranges if address is not None and address in r.net), None)


def room_ranges(plan: dict) -> RoomRanges:
    return RoomRanges(tuple(
        _RoomRange(r["room"], _Span(_address(r["from"]), _address(r["to"])), frozenset(_address(a) for a in r["reserved"]))
        for r in plan["ranges"] if r["room"] and r["mode"] != "blocked" and r["manage"] != "self" and not (r["device"] or r["types"] or r["dept"])))


class IpPlanBook:
    """The saved plan, in one file.  `rev` guards against two people saving over each other."""

    def __init__(self, path: Path | None, old_ranges: Callable[[], list[dict]] = list) -> None:
        self.path, self._old = path, old_ranges
        self._lock = threading.RLock()
        self._data: dict | None = None

    def get(self) -> dict:
        """{"rev", "networks", "ranges", "moved_in": ranges were taken over from the asset register and not saved by a person yet}."""
        with self._lock:
            if self._data is None:
                self._data = self._load()
            return json.loads(json.dumps(self._data))

    def _load(self) -> dict:
        if self.path is not None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                return {"rev": int(data["rev"]), "moved_in": bool(data.get("moved_in")), **checked(data)}
            except FileNotFoundError:
                pass
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # Never start over silently on a damaged plan: a save would replace it.
                log.error("ip plan: cannot read %s (%s)", self.path, type(exc).__name__)
                raise PlanError("unreadable", status=500) from None
        old = self._old()
        if not old:
            return {"rev": 0, "moved_in": False, "networks": [], "ranges": []}
        try:
            data = {"rev": 1, "moved_in": True, **from_asset_ranges(old)}
        except PlanError as exc:
            log.error("ip plan: the old ranges could not be taken over (%s)", exc)
            raise PlanError("old_ranges", exc.code, 500) from None
        self._write(data)
        return data

    def _write(self, data: dict) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            staging = self.path.with_name(self.path.name + ".new")
            staging.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(staging, self.path)
        except OSError:
            raise PlanError("cannot_save", status=500) from None

    def save(self, rev: Any, data: object) -> dict:
        with self._lock:
            current = self.get()
            if rev != current["rev"]:
                raise PlanError("changed_meanwhile", status=409)
            new = {"rev": current["rev"] + 1, "moved_in": False, **checked(data)}
            self._write(new)
            self._data = new
            return self.get()
