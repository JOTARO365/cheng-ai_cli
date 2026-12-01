"""Check a floor plan sent by the browser and turn it into floor files.

The browser (floor editor) sends one JSON object:

    {"name": "My room", "width": 24, "height": 16,
     "rooms":   [{"name": "Bedroom", "cells": [[1,1], [2,1]]}],
     "walls":   [[1,3, 6,3]],      # optional straight lines between grid corners
     "doors":   [[2,3, "h"]],      # optional, on a wall next to a room (§5.3)
     "devices": [{"id": "macbook", "name": "MacBook", "type": "laptop",
                  "pos": [1,1], "ip": "192.168.1.20",
                  "critical": false, "sleeps": true}],
     "links":   [{"from": "router", "to": "macbook"}]}

WHY two outputs: floor.json holds layout only (AF §5.3 / A-67: no IP addresses);
addresses and device details go into a separate device registry.

Everything here is untrusted input, so every field is type-checked and bounded.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any

GRID_MIN, GRID_MAX = 5, 96
MAX_ROOMS = 40
MAX_DEVICES = 100
MAX_WALLS = 600
MAX_DOORS = 400
MAX_NAME = 60

DEVICE_TYPES = (
    "router", "switch", "ap", "server", "pc", "laptop",
    "tablet", "phone", "printer", "camera",
)
# These drop off the network when idle, so "no reply" is not an outage.
_SLEEPY_TYPES = frozenset({"laptop", "tablet", "phone"})

_DEVICE_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")
# WHY private ranges only: the server pings whatever is entered here; it must
# never be usable to probe hosts on the internet.
_PRIVATE_NETS = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


class PlanError(ValueError):
    """The plan is not acceptable.  `errors` lists every problem found."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class Plan:
    """A checked plan in its normal form (safe to store and send back)."""

    data: dict

    @property
    def name(self) -> str:
        return self.data["name"]

    @property
    def device_ids(self) -> list[str]:
        return [d["id"] for d in self.data["devices"]]


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value: Any) -> str | None:
    """A trimmed, printable, non-empty label of at most MAX_NAME characters."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > MAX_NAME or not value.isprintable():
        return None
    return value


def _cell(value: Any) -> tuple[int, int] | None:
    if isinstance(value, list) and len(value) == 2 and all(_is_int(c) for c in value):
        return value[0], value[1]
    return None


def _private_ip(value: str) -> str | None:
    try:
        address = ipaddress.IPv4Address(value)
    except ValueError:
        return None
    for net in _PRIVATE_NETS:
        if address in net:
            if address in (net.network_address, net.broadcast_address):
                return None
            return str(address)
    return None


def _has_cycle(edges: dict[str, list[str]]) -> bool:
    state: dict[str, int] = {}   # 1 = on the current path, 2 = finished

    def visit(node: str) -> bool:
        if state.get(node):
            return state[node] == 1
        state[node] = 1
        if any(visit(nxt) for nxt in edges.get(node, [])):
            return True
        state[node] = 2
        return False

    return any(visit(node) for node in list(edges))


def parse_plan(raw: Any) -> Plan:
    """Return the checked Plan, or raise PlanError listing what is wrong."""
    if not isinstance(raw, dict):
        raise PlanError(["plan must be a JSON object"])
    errors: list[str] = []

    name = _text(raw.get("name"))
    if name is None:
        errors.append(f"name: 1-{MAX_NAME} printable characters required")

    width, height = raw.get("width"), raw.get("height")
    for label, value in (("width", width), ("height", height)):
        if not _is_int(value) or not GRID_MIN <= value <= GRID_MAX:
            errors.append(f"{label}: whole number from {GRID_MIN} to {GRID_MAX}")
    rooms_raw = raw.get("rooms")
    devices_raw = raw.get("devices", [])
    links_raw = raw.get("links", [])
    walls_raw = raw.get("walls", [])
    doors_raw = raw.get("doors", [])
    if not isinstance(rooms_raw, list) or not 1 <= len(rooms_raw) <= MAX_ROOMS:
        errors.append(f"rooms: a list of 1 to {MAX_ROOMS} rooms")
    if not isinstance(devices_raw, list) or len(devices_raw) > MAX_DEVICES:
        errors.append(f"devices: a list of at most {MAX_DEVICES} devices")
    if not isinstance(links_raw, list) or len(links_raw) > MAX_DEVICES * 2:
        errors.append(f"links: a list of at most {MAX_DEVICES * 2} links")
    if not isinstance(walls_raw, list) or len(walls_raw) > MAX_WALLS:
        errors.append(f"walls: a list of at most {MAX_WALLS} lines")
    if not isinstance(doors_raw, list) or len(doors_raw) > MAX_DOORS:
        errors.append(f"doors: a list of at most {MAX_DOORS} doors")
    if errors:
        raise PlanError(errors)

    # ── walls: straight lines between grid corners ──────────────────────────
    walls: set[tuple[int, int, int, int]] = set()
    for index, wall in enumerate(walls_raw):
        if not (isinstance(wall, list) and len(wall) == 4 and all(_is_int(v) for v in wall)):
            errors.append(f"wall {index + 1}: four whole numbers [x0, y0, x1, y1]")
            continue
        x0, y0, x1, y1 = wall
        inside = all(0 <= x <= width for x in (x0, x1)) and all(0 <= y <= height for y in (y0, y1))
        if not inside:
            errors.append(f"wall {index + 1}: outside the drawing area")
        elif (x0 == x1) == (y0 == y1):
            errors.append(f"wall {index + 1}: must be a horizontal or vertical line")
        else:
            walls.add((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))

    # ── rooms ───────────────────────────────────────────────────────────────
    cell_room: dict[tuple[int, int], int] = {}
    rooms: list[dict] = []
    for index, room in enumerate(rooms_raw):
        where = f"room {index + 1}"
        if not isinstance(room, dict):
            errors.append(f"{where}: must be an object")
            continue
        room_name = _text(room.get("name"))
        if room_name is None:
            errors.append(f"{where}: name required (max {MAX_NAME} characters)")
        cells = room.get("cells")
        if not isinstance(cells, list) or not cells or len(cells) > GRID_MAX * GRID_MAX:
            errors.append(f"{where}: cells must be a non-empty list")
            continue
        own: set[tuple[int, int]] = set()
        for value in cells:
            cell = _cell(value)
            # The outer ring stays wall, so the map is always enclosed.
            if cell is None or not (1 <= cell[0] <= width - 2 and 1 <= cell[1] <= height - 2):
                errors.append(f"{where}: cell {str(value)[:40]} is outside the drawable area")
                break
            if cell_room.get(cell, index) != index:
                errors.append(f"{where}: cell [{cell[0]},{cell[1]}] already belongs to another room")
                break
            cell_room[cell] = index
            own.add(cell)
        rooms.append({"name": room_name, "cells": [list(c) for c in sorted(own, key=lambda c: (c[1], c[0]))]})

    # ── doors: on a wall piece that touches a room ──────────────────────────
    doors: set[tuple[int, int, str]] = set()
    for index, door in enumerate(doors_raw):
        if not (isinstance(door, list) and len(door) == 3 and _is_int(door[0])
                and _is_int(door[1]) and door[2] in ("h", "v")):
            errors.append(f'door {index + 1}: must be [x, y, "h" or "v"]')
            continue
        x, y, side = door
        here = cell_room.get((x, y))
        beyond = cell_room.get((x, y - 1) if side == "h" else (x - 1, y))
        if side == "h":
            drawn = any(y0 == y1 == y and x0 <= x < x1 for x0, y0, x1, y1 in walls)
        else:
            drawn = any(x0 == x1 == x and y0 <= y < y1 for x0, y0, x1, y1 in walls)
        if (here is None and beyond is None) or (here == beyond and not drawn):
            errors.append(f"door {index + 1}: must be on a wall next to a room")
        else:
            doors.add((x, y, side))

    # ── devices ─────────────────────────────────────────────────────────────
    devices: list[dict] = []
    seen_ids: set[str] = set()
    seen_ips: set[str] = set()
    seen_pos: set[tuple[int, int]] = set()
    for index, device in enumerate(devices_raw):
        where = f"device {index + 1}"
        if not isinstance(device, dict):
            errors.append(f"{where}: must be an object")
            continue
        did = device.get("id")
        if not isinstance(did, str) or not _DEVICE_ID_RE.fullmatch(did):
            errors.append(f"{where}: id must be a-z, 0-9 or '-', at most 31 characters")
            continue
        where = f"device '{did}'"
        if did in seen_ids:
            errors.append(f"{where}: id used twice")
        seen_ids.add(did)

        kind = device.get("type")
        if not isinstance(kind, str) or kind not in DEVICE_TYPES:
            errors.append(f"{where}: type must be one of {', '.join(DEVICE_TYPES)}")
            kind = "pc"
        label = _text(device.get("name", did))
        if label is None:
            errors.append(f"{where}: name is too long or not printable")

        pos = _cell(device.get("pos"))
        if pos is None or pos not in cell_room:
            errors.append(f"{where}: must be placed inside a room")
        elif pos in seen_pos:
            errors.append(f"{where}: another device is already on that cell")
        else:
            seen_pos.add(pos)

        ip = device.get("ip") or ""
        if ip:
            checked = _private_ip(ip.strip()) if isinstance(ip, str) else None
            if checked is None:
                errors.append(f"{where}: IP must be a private IPv4 address "
                              "(10.x, 172.16-31.x or 192.168.x)")
                ip = ""
            elif checked in seen_ips:
                errors.append(f"{where}: IP {checked} is used by another device")
                ip = checked
            else:
                seen_ips.add(checked)
                ip = checked

        flags = {}
        for flag, default in (("critical", False), ("sleeps", kind in _SLEEPY_TYPES)):
            value = device.get(flag, default)
            if not isinstance(value, bool):
                errors.append(f"{where}: {flag} must be true or false")
                value = default
            flags[flag] = value

        devices.append({"id": did, "name": label, "type": kind,
                        "pos": list(pos) if pos else None, "ip": ip, **flags})

    # ── links (cable / uplink: "from" feeds "to") ───────────────────────────
    links: list[dict] = []
    edges: dict[str, list[str]] = {}
    for index, link in enumerate(links_raw):
        source = link.get("from") if isinstance(link, dict) else None
        target = link.get("to") if isinstance(link, dict) else None
        if not (isinstance(source, str) and isinstance(target, str)
                and source in seen_ids and target in seen_ids):
            errors.append(f"link {index + 1}: both ends must be devices on this plan")
            continue
        if source == target:
            errors.append(f"link {index + 1}: a device cannot link to itself")
            continue
        if target in edges.get(source, []):
            continue
        edges.setdefault(source, []).append(target)
        links.append({"from": source, "to": target})
    if _has_cycle(edges):
        errors.append("links: they must not form a loop")

    if errors:
        raise PlanError(errors)
    return Plan({"name": name, "width": width, "height": height, "rooms": rooms,
                 "walls": [list(w) for w in sorted(walls, key=lambda w: (w[1], w[0], w[3], w[2]))],
                 "doors": [list(d) for d in sorted(doors, key=lambda d: (d[1], d[0], d[2]))],
                 "devices": devices, "links": links})


def to_floor_files(plan: Plan, floor_id: str) -> tuple[str, dict]:
    """Return (.cub text, floor.json object) for a checked plan."""
    data = plan.data
    rows = [["1"] * data["width"] for _ in range(data["height"])]
    cell_room: dict[tuple[int, int], str] = {}
    rooms = []
    for index, room in enumerate(data["rooms"], 1):
        # Prefixed with the floor id so ids stay unique across monitored floors.
        room_id = f"{floor_id}-r{index}"
        for x, y in room["cells"]:
            rows[y][x] = "0"
            cell_room[(x, y)] = room_id
        rooms.append({"id": room_id, "name": room["name"], "name_en": room["name"],
                      "cells": room["cells"]})
    start_x, start_y = data["rooms"][0]["cells"][0]
    rows[start_y][start_x] = "N"   # the .cub format needs exactly one start cell

    header = [
        "NO ./textures/north.xpm", "SO ./textures/south.xpm",
        "WE ./textures/west.xpm", "EA ./textures/east.xpm",
        "F 180,180,180", "C 50,80,120", "",
    ]
    cub = "\n".join(header + ["".join(r) for r in rows]) + "\n"

    devices = [
        {"id": d["id"], "room": cell_room[tuple(d["pos"])], "pos": d["pos"],
         "critical": d["critical"], "probe": {"type": "ping"}}
        for d in data["devices"]
    ]
    floor = {"version": 1, "cub": "floor.cub", "rooms": rooms, "walls": data["walls"],
             "doors": data["doors"], "devices": devices, "links": data["links"]}
    return cub, floor
