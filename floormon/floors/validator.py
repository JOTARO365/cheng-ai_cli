"""Floor model validator for CHENG Floor Monitor.

Validates .cub map files and floor.json metadata files according to
the schema defined in ARCHITECTURE_FLOORMON.md §5.3 and §5.3b.

Public API:
  validate_floor(cub_path, json_path) -> ValidationResult
  validate_building(building_path)    -> ValidationResult
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------

@dataclass
class ValidationResult:
    """Outcome of a validation pass.

    ok       — True only when every check passed.
    errors   — list of human-readable error strings, empty when ok.
    warnings — non-fatal issues (e.g. missing texture files); ok may still
               be True when warnings are present.
    """
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# .cub parser and validator
# ---------------------------------------------------------------------------

# Required header keys in a .cub file (order doesn't matter)
_REQUIRED_HEADERS = {"NO", "SO", "WE", "EA"}
_COLOR_HEADERS = {"F", "C"}
_PLAYER_CHARS = {"N", "S", "E", "W"}
_VALID_MAP_CHARS = {"0", "1", " "} | _PLAYER_CHARS


def _parse_cub(cub_path: Path) -> tuple[dict[str, str], list[str], list[str]]:
    """Parse a .cub file into (headers, map_rows, raw_errors).

    headers  — dict of key → value from the header section
    map_rows — list of strings, one per map row (empty lines preserved as "")
    raw_errors — list of format/syntax errors found during parsing
    """
    errors: list[str] = []
    headers: dict[str, str] = {}
    map_rows: list[str] = []
    in_map = False

    text = cub_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    for lineno, raw in enumerate(lines, start=1):
        # Once we have entered the map section, every line (including blank)
        # is part of the map until EOF.
        if in_map:
            map_rows.append(raw)
            continue

        stripped = raw.strip()

        if stripped == "":
            # Blank line after headers = start of map block.
            # (blank lines before any header are ignored)
            if headers:
                in_map = True
            continue

        # Header lines: first token is the key
        parts = stripped.split(None, 1)
        key = parts[0]
        value = parts[1] if len(parts) > 1 else ""

        if key in _REQUIRED_HEADERS or key in _COLOR_HEADERS:
            if key in headers:
                errors.append(
                    f"line {lineno}: duplicate header '{key}'"
                )
            else:
                headers[key] = value
        elif re.match(r"^[01NSEW ]+$", stripped):
            # Map row that appeared before the blank separator
            # Treat as start of map (some parsers allow this)
            in_map = True
            map_rows.append(raw)
        else:
            errors.append(
                f"line {lineno}: unrecognised header or bad map character '{stripped[:20]}'"
            )

    return headers, map_rows, errors


def _validate_cub_headers(headers: dict[str, str]) -> list[str]:
    """Check required headers present and color values valid."""
    errors: list[str] = []

    for key in _REQUIRED_HEADERS:
        if key not in headers:
            errors.append(f".cub missing required header '{key}'")

    for key in _COLOR_HEADERS:
        if key not in headers:
            errors.append(f".cub missing required header '{key}'")
            continue
        value = headers[key]
        # Must be three comma-separated integers 0-255
        m = re.fullmatch(r"\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*", value)
        if not m:
            errors.append(
                f".cub header '{key}': invalid color '{value}' (expected r,g,b)"
            )
            continue
        for i, component in enumerate(m.groups()):
            if int(component) > 255:
                errors.append(
                    f".cub header '{key}': component {i} value {component} exceeds 255"
                )

    return errors


def _validate_cub_map(map_rows: list[str]) -> list[str]:
    """Validate map content: valid chars, exactly 1 player, map enclosed."""
    errors: list[str] = []

    # Strip trailing blank rows (blank lines after the last map row are ok)
    rows = list(map_rows)
    while rows and rows[-1].strip() == "":
        rows.pop()

    if not rows:
        errors.append(".cub map is empty")
        return errors

    # --- Check for invalid characters ---
    player_positions: list[tuple[int, int]] = []
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch not in _VALID_MAP_CHARS:
                errors.append(
                    f".cub map ({x},{y}): invalid character '{ch}'"
                )
            if ch in _PLAYER_CHARS:
                player_positions.append((x, y))

    # --- Exactly one player ---
    if len(player_positions) == 0:
        errors.append(".cub map has no player start position (N/S/E/W)")
    elif len(player_positions) > 1:
        errors.append(
            f".cub map has {len(player_positions)} player start positions; must be exactly 1"
        )

    # --- Map must be enclosed (no floor cell adjacent to space or out-of-bounds) ---
    # A floor cell is any cell that is not a wall ('1') and not a space (' ').
    height = len(rows)
    for y, row in enumerate(rows):
        width = len(row)
        for x, ch in enumerate(row):
            if ch not in _PLAYER_CHARS and ch != "0":
                continue  # skip walls, spaces, already-flagged bad chars
            # This is a walkable cell — all 4 neighbors must be reachable
            for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
                nx, ny = x + dx, y + dy
                if ny < 0 or ny >= height:
                    errors.append(
                        f".cub map ({x},{y}): floor cell adjacent to map boundary (not enclosed)"
                    )
                    break
                neighbor_row = rows[ny]
                if nx < 0 or nx >= len(neighbor_row):
                    errors.append(
                        f".cub map ({x},{y}): floor cell adjacent to map boundary (not enclosed)"
                    )
                    break
                if neighbor_row[nx] == " ":
                    errors.append(
                        f".cub map ({x},{y}): floor cell adjacent to space (not enclosed)"
                    )
                    break

    return errors


def _validate_cub(cub_path: Path) -> tuple[list[str], list[str], int, int]:
    """Full .cub validation.  Returns (errors, map_rows_stripped, width, height).

    map_rows_stripped is the map rows without trailing blank lines.
    """
    headers, map_rows, parse_errors = _parse_cub(cub_path)
    errors = list(parse_errors)
    errors += _validate_cub_headers(headers)
    errors += _validate_cub_map(map_rows)

    # Build clean map rows for downstream use
    rows = list(map_rows)
    while rows and rows[-1].strip() == "":
        rows.pop()

    height = len(rows)
    width = max((len(r) for r in rows), default=0)
    return errors, rows, width, height


def _check_texture_warnings(headers: dict[str, str], cub_path: Path) -> list[str]:
    """Check texture paths from .cub headers; return warnings for missing files.

    Why warnings not errors: the viewer does not use texture files yet; until
    real textures are added a missing path is a heads-up rather than a hard
    failure (user decision 2026-11-26, FX-48).
    """
    warnings: list[str] = []
    for key in _REQUIRED_HEADERS:
        value = headers.get(key, "").strip()
        if not value:
            continue  # already flagged as missing header
        tex_path = (cub_path.parent / value).resolve()
        if not tex_path.exists():
            warnings.append(
                f".cub header '{key}': texture path '{value}' does not exist "
                f"(warning only until real textures are added)"
            )
    return warnings


# ---------------------------------------------------------------------------
# floor.json validator — split into sub-functions (each ≤ ~40 lines)
# ---------------------------------------------------------------------------

def _is_walkable(map_rows: list[str], x: int, y: int) -> bool:
    """Return True if cell (x, y) is a floor cell (0 or player start)."""
    if y < 0 or y >= len(map_rows):
        return False
    row = map_rows[y]
    if x < 0 or x >= len(row):
        return False
    return row[x] in _PLAYER_CHARS or row[x] == "0"


def _has_cycle(adj: dict[str, list[str]]) -> bool:
    """Iterative DFS cycle detection on a directed graph.

    Why iterative: recursive DFS hits Python's default recursion limit (~1000)
    on a link graph with many devices; iterative avoids that constraint while
    keeping the same O(V+E) complexity.
    """
    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = {v: WHITE for v in adj}

    for start in list(adj.keys()):
        if color[start] != WHITE:
            continue
        color[start] = GRAY
        # Stack entries: (node, neighbor_index)
        stack: list[tuple[str, int]] = [(start, 0)]

        while stack:
            node, idx = stack[-1]
            neighbors = adj.get(node, [])
            if idx >= len(neighbors):
                stack.pop()
                color[node] = BLACK
                continue
            nb = neighbors[idx]
            stack[-1] = (node, idx + 1)
            if nb not in color:
                continue  # unknown device — separate validation error
            if color[nb] == GRAY:
                return True  # back-edge → cycle
            if color[nb] == WHITE:
                color[nb] = GRAY
                stack.append((nb, 0))

    return False


# Valid room kind values (§5.3 schema v1 extension; default implied "room").
# Module-level so the set is allocated once, not inside the room loop.
_ROOM_KINDS: frozenset[str] = frozenset({"room", "corridor", "stairs", "outdoor"})


def _validate_room_rect(
    rect: Any,
    room_id: str,
    map_width: int,
    map_height: int,
    map_rows: list[str],
    source: str,
    errors: list[str],
) -> None:
    """Check that a room rect is valid and entirely inside the map.

    rect [x0,y0,x1,y1] is INCLUSIVE: x1 and y1 are the last included column/row.
    Valid bounds: 0 <= x0 <= x1 < W and 0 <= y0 <= y1 < H.
    User decision 2026-11-26.
    """
    if (
        not isinstance(rect, list)
        or len(rect) != 4
        or not all(isinstance(c, int) and not isinstance(c, bool) for c in rect)
    ):
        errors.append(f"{source}: room '{room_id}' rect must be [x0,y0,x1,y1] integers")
        return
    x0, y0, x1, y1 = rect
    if x0 > x1 or y0 > y1:
        errors.append(
            f"{source}: room '{room_id}' rect [{x0},{y0},{x1},{y1}] is degenerate "
            f"(x0>x1 or y0>y1)"
        )
        return
    # Inclusive end: x1 and y1 must be valid indices (< W and < H)
    if (
        x0 < 0 or y0 < 0
        or x1 >= map_width or y1 >= map_height
    ):
        errors.append(
            f"{source}: room '{room_id}' rect [{x0},{y0},{x1},{y1}] is outside map bounds "
            f"(map is {map_width}×{map_height})"
        )
        return
    # At least one walkable cell must exist inside the rect
    if map_rows and not any(
        _is_walkable(map_rows, x, y)
        for y in range(y0, y1 + 1)
        for x in range(x0, x1 + 1)
    ):
        errors.append(
            f"{source}: room '{room_id}' rect [{x0},{y0},{x1},{y1}] has no walkable cell "
            f"(entire area is walls)"
        )


def _validate_room_cells(
    cells: Any,
    room_id: str,
    map_width: int,
    map_height: int,
    map_rows: list[str],
    source: str,
    errors: list[str],
) -> None:
    """Check that every explicit cell is in-bounds and at least one is walkable.

    Why: a room whose cells are all outside the map or all on walls is unusable.
    """
    if not isinstance(cells, list):
        # Non-list cells is always an error (AF §5.3 schema v1); report it.
        errors.append(f"{source}: room '{room_id}' cells must be a list")
        return
    out_of_bounds: list[str] = []
    has_walkable = False
    for entry in cells:
        if (
            not isinstance(entry, list)
            or len(entry) != 2
            or not all(isinstance(c, int) and not isinstance(c, bool) for c in entry)
        ):
            # Report malformed entries (includes floats written as 1.0 — user decision 2026-11-27)
            errors.append(
                f"{source}: room '{room_id}' cells entry must be [x, y] integers"
            )
            continue
        x, y = entry
        if x < 0 or x >= map_width or y < 0 or y >= map_height:
            out_of_bounds.append(f"[{x},{y}]")
        elif _is_walkable(map_rows, x, y):
            has_walkable = True
    if out_of_bounds:
        errors.append(
            f"{source}: room '{room_id}' cells entries outside map bounds: "
            f"{', '.join(out_of_bounds)} (map is {map_width}×{map_height})"
        )
    if not has_walkable and not out_of_bounds:
        errors.append(
            f"{source}: room '{room_id}' cells has no walkable cell (entire area is walls)"
        )


def _validate_rooms(
    rooms_raw: list,
    map_rows: list[str],
    source: str,
) -> tuple[set[str], list[str]]:
    """Validate rooms list; return (room_ids, errors).

    Why split: the room-id set is reused by device validation for cross-refs,
    and keeping each step ≤ 40 lines makes the logic reviewable.
    """
    errors: list[str] = []
    room_ids: set[str] = set()
    map_height = len(map_rows)
    map_width = max((len(r) for r in map_rows), default=0)

    for i, room in enumerate(rooms_raw):
        if not isinstance(room, dict):
            errors.append(f"{source}: rooms[{i}] must be an object")
            continue
        rid = room.get("id")
        # FX-59: id must be a non-empty string; non-string ids (list, dict, …) would
        # crash the set.add(rid) call with TypeError: unhashable type.
        if not isinstance(rid, str) or not rid:
            errors.append(f"{source}: rooms[{i}] 'id' must be a non-empty string")
            continue
        if rid in room_ids:
            errors.append(f"{source}: duplicate room id '{rid}'")
        room_ids.add(rid)
        # Validate rect bounds and walkable cells against the map when available.
        # Use key-presence check (not "is not None") so explicit null is also validated.
        if "rect" in room and map_rows:
            _validate_room_rect(room["rect"], rid, map_width, map_height, map_rows, source, errors)
        # Validate explicit cells list: each entry must be in-bounds; at least one walkable.
        if "cells" in room and map_rows:
            _validate_room_cells(room["cells"], rid, map_width, map_height, map_rows, source, errors)
        # Optional name_en: string ≤ 60 Unicode code points (§5.3 — schema v1 extension).
        # Key-presence check so explicit null is caught ("name_en": null must error).
        # Python len(str) counts code points (not UTF-16 units), so len() is correct here.
        if "name_en" in room:
            name_en = room["name_en"]
            if not isinstance(name_en, str):
                errors.append(f"{source}: room '{rid}' name_en must be a string")
            elif len(name_en) > 60:
                errors.append(
                    f"{source}: room '{rid}' name_en exceeds 60 code points "
                    f"({len(name_en)})"
                )
        # Optional kind: enum (§5.3 — schema v1 extension; default implied "room").
        # Key-presence check so explicit null is caught. isinstance guard prevents
        # unhashable-type crash when kind is a list or dict.
        if "kind" in room:
            kind = room["kind"]
            if not isinstance(kind, str) or kind not in _ROOM_KINDS:
                errors.append(
                    f"{source}: room '{rid}' kind '{kind}' must be one of "
                    f"{sorted(_ROOM_KINDS)}"
                )

    return room_ids, errors


def _validate_device_pos(
    pos: Any,
    device_id: str,
    map_rows: list[str],
    source: str,
    errors: list[str],
) -> None:
    """Check pos is [x, y] integers on a walkable cell (integers only, bool rejected).

    Called only when the "pos" key is present in the device object.  Null (None)
    is also invalid — the caller already reported "missing field 'pos'" when the
    key is absent, so here we always need an array.
    """
    if (
        not isinstance(pos, list)
        or len(pos) != 2
        or not all(isinstance(c, int) and not isinstance(c, bool) for c in pos)
    ):
        errors.append(f"{source}: device '{device_id}' pos must be [x, y] integers")
        return
    if map_rows:
        x, y = pos
        if not _is_walkable(map_rows, x, y):
            errors.append(
                f"{source}: device '{device_id}' pos [{x},{y}] is outside map or on a wall"
            )


def _validate_devices(
    devices_raw: list,
    room_ids: set[str],
    map_rows: list[str],
    source: str,
) -> tuple[set[str], dict[str, list[str]], list[str]]:
    """Validate devices list; return (device_ids, adjacency_map, errors)."""
    errors: list[str] = []
    device_ids: set[str] = set()
    adj: dict[str, list[str]] = {}

    for i, dev in enumerate(devices_raw):
        if not isinstance(dev, dict):
            errors.append(f"{source}: devices[{i}] must be an object")
            continue
        did = dev.get("id")
        # FX-59: id must be a non-empty string (unhashable crash prevention).
        if not isinstance(did, str) or not did:
            errors.append(f"{source}: devices[{i}] 'id' must be a non-empty string")
            continue
        if did in device_ids:
            errors.append(f"{source}: duplicate device id '{did}'")
        device_ids.add(did)
        adj[did] = []

        for fld in ("room", "pos", "critical", "probe"):
            if fld not in dev:
                errors.append(f"{source}: device '{did}' missing field '{fld}'")

        room_ref = dev.get("room")
        # FX-59: room_ref must be a string before set lookup (unhashable crash prevention).
        if room_ref is not None and not isinstance(room_ref, str):
            errors.append(f"{source}: device '{did}' room must be a string")
        elif isinstance(room_ref, str) and room_ref and room_ref not in room_ids:
            errors.append(
                f"{source}: device '{did}' references unknown room '{room_ref}'"
            )

        # FX-59: only call pos validator when the key is present; absent key is
        # already reported by the missing-field loop above.  When the key is present
        # but its value is null (None), _validate_device_pos must report an error.
        if "pos" in dev:
            _validate_device_pos(dev["pos"], did, map_rows, source, errors)

        probe = dev.get("probe")
        if isinstance(probe, dict) and "type" not in probe:
            errors.append(f"{source}: device '{did}' probe missing 'type'")

    return device_ids, adj, errors


def _validate_links(
    links_raw: list,
    device_ids: set[str],
    adj: dict[str, list[str]],
    source: str,
) -> list[str]:
    """Validate links list (references + object shape) and check for cycles."""
    errors: list[str] = []

    for i, link in enumerate(links_raw):
        if not isinstance(link, dict):
            errors.append(f"{source}: links[{i}] must be an object")
            continue
        frm = link.get("from")
        to = link.get("to")
        if not frm:
            errors.append(f"{source}: links[{i}] missing 'from'")
        if not to:
            errors.append(f"{source}: links[{i}] missing 'to'")
        # FX-59: guard isinstance before set lookup to prevent unhashable crash.
        # When frm/to are present but not strings, report a type error too.
        if frm and not isinstance(frm, str):
            errors.append(f"{source}: link[{i}] 'from' must be a string")
        elif isinstance(frm, str) and frm and frm not in device_ids:
            errors.append(
                f"{source}: link[{i}].from '{frm}' is not a known device id"
            )
        if to and not isinstance(to, str):
            errors.append(f"{source}: link[{i}] 'to' must be a string")
        elif isinstance(to, str) and to and to not in device_ids:
            errors.append(
                f"{source}: link[{i}].to '{to}' is not a known device id"
            )
        if isinstance(frm, str) and isinstance(to, str) and frm and to and frm in adj:
            adj[frm].append(to)

    if _has_cycle(adj):
        errors.append(
            f"{source}: links contain a cycle (not allowed — used for root-cause inference)"
        )

    return errors


def _validate_doors(
    doors_raw: Any,
    map_rows: list[str],
    source: str,
    errors: list[str],
) -> None:
    """Validate top-level doors[] array (§5.3 schema v1 extension).

    Each entry [x, y, dir] must:
      - Be a 3-element list of [int, int, "h"|"v"]
      - Have x,y inside the map bounds
      - Sit on a boundary between two cells where at least one side is walkable.
        "h" = horizontal wall at top of cell (x,y) → boundary between (x,y-1) and (x,y).
        "v" = vertical wall at left of cell (x,y) → boundary between (x-1,y) and (x,y).
    """
    if not isinstance(doors_raw, list):
        errors.append(f"{source}: 'doors' must be a list")
        return
    map_height = len(map_rows)
    map_width  = max((len(r) for r in map_rows), default=0)
    _WALKABLE = set("0 NSEW")

    def cell_walkable(cx: int, cy: int) -> bool:
        if 0 <= cy < map_height and 0 <= cx < len(map_rows[cy]):
            return map_rows[cy][cx] in _WALKABLE
        return False

    for i, door in enumerate(doors_raw):
        if not isinstance(door, list) or len(door) != 3:
            errors.append(f"{source}: doors[{i}] must be [x, y, 'h'|'v']")
            continue
        x, y, d = door
        if not (isinstance(x, int) and not isinstance(x, bool)
                and isinstance(y, int) and not isinstance(y, bool)):
            errors.append(
                f"{source}: doors[{i}] x and y must be integers, got {type(x).__name__}/{type(y).__name__}"
            )
            continue
        if d not in ("h", "v"):
            errors.append(
                f"{source}: doors[{i}] direction must be 'h' or 'v', got {d!r}"
            )
            continue
        if not (0 <= x < map_width and 0 <= y < map_height):
            errors.append(
                f"{source}: doors[{i}] pos [{x},{y}] outside map {map_width}×{map_height}"
            )
            continue
        # Check boundary adjacency
        if d == "h":
            if y < 1:
                errors.append(
                    f"{source}: doors[{i}] 'h' door at y=0 has no cell above"
                )
                continue
            if not (cell_walkable(x, y) or cell_walkable(x, y - 1)):
                errors.append(
                    f"{source}: doors[{i}] 'h' door at [{x},{y}] has no walkable cell on either side"
                )
        else:  # "v"
            if x < 1:
                errors.append(
                    f"{source}: doors[{i}] 'v' door at x=0 has no cell to the left"
                )
                continue
            if not (cell_walkable(x, y) or cell_walkable(x - 1, y)):
                errors.append(
                    f"{source}: doors[{i}] 'v' door at [{x},{y}] has no walkable cell on either side"
                )


def _validate_floor_json(
    data: Any,
    map_rows: list[str],
    source: str,
) -> list[str]:
    """Validate floor.json structure against the parsed map rows.

    source — used in error messages (e.g. the file name).
    """
    errors: list[str] = []

    # Guard: floor.json must be a plain dict, not a list or null.
    if not isinstance(data, dict):
        errors.append(
            f"{source}: floor.json must be a JSON object, got {type(data).__name__}"
        )
        return errors

    if data.get("version") != 1:
        errors.append(f"{source}: 'version' must be 1")

    # FX-59: missing "rooms" or "devices" key is an error (not silently treated as []).
    # Explicit null is also an error (isinstance check below catches it).
    if "rooms" not in data or not isinstance(data.get("rooms"), list):
        errors.append(f"{source}: 'rooms' must be a list")
        rooms_raw = []
    else:
        rooms_raw = data["rooms"]
    if "devices" not in data or not isinstance(data.get("devices"), list):
        errors.append(f"{source}: 'devices' must be a list")
        devices_raw = []
    else:
        devices_raw = data["devices"]
    # Missing 'links' key = no links (same as []); only error if present but not a list.
    links_raw = data.get("links", [])
    if not isinstance(links_raw, list):
        errors.append(f"{source}: 'links' must be a list")
        links_raw = []

    room_ids, room_errors = _validate_rooms(rooms_raw, map_rows, source)
    errors.extend(room_errors)

    device_ids, adj, dev_errors = _validate_devices(
        devices_raw, room_ids, map_rows, source
    )
    errors.extend(dev_errors)

    link_errors = _validate_links(links_raw, device_ids, adj, source)
    errors.extend(link_errors)

    # Optional top-level doors[] (§5.3 schema v1 extension).
    # Key-presence check so explicit "doors": null is also validated (not silently skipped).
    if "doors" in data:
        doors_raw = data["doors"]
        if map_rows:
            _validate_doors(doors_raw, map_rows, source, errors)
        elif not isinstance(doors_raw, list):
            errors.append(f"{source}: 'doors' must be a list")

    return errors


# ---------------------------------------------------------------------------
# JSON file loader — shared by validate_floor and validate_building (FX-69)
# ---------------------------------------------------------------------------

def _read_json_file(path: Path) -> tuple[Any, str | None]:
    """Read and parse a JSON file, returning (data, None) or (None, error_msg).

    Why a dedicated helper: the three call sites in validate_floor and
    validate_building previously caught only json.JSONDecodeError, so
    RecursionError (JSON nested >~900 levels) and UnicodeDecodeError
    (non-UTF-8 bytes) leaked as unhandled exceptions (G-A25 / FX-69).
    Centralising the try/except here fixes all three sites at once.
    """
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, f"{path.name}: cannot decode as UTF-8: {exc}"
    except OSError as exc:
        return None, f"{path.name}: cannot read file: {exc}"
    try:
        return json.loads(text), None
    except json.JSONDecodeError as exc:
        return None, f"{path.name}: JSON parse error: {exc}"
    except RecursionError:
        return None, f"{path.name}: JSON too deeply nested (exceeds Python recursion limit)"
    except ValueError as exc:
        return None, f"{path.name}: JSON parse error: {exc}"


# ---------------------------------------------------------------------------
# Public API — single-floor validation
# ---------------------------------------------------------------------------

def validate_floor(cub_path: str | Path, json_path: str | Path) -> ValidationResult:
    """Validate a single-floor plan.

    Args:
        cub_path:  Path to the .cub map file.
        json_path: Path to the companion floor.json file.

    Returns:
        ValidationResult(ok=True) when both files are valid and consistent.
        ValidationResult(ok=False, errors=[...]) otherwise.
        ValidationResult may carry warnings (e.g. missing texture files) even
        when ok=True.

    Why we validate both files together: positions in floor.json are only
    meaningful relative to the map in the .cub file, so cross-checking them
    here catches mismatches early rather than at runtime.
    """
    cub_path = Path(cub_path)
    json_path = Path(json_path)
    errors: list[str] = []
    warnings: list[str] = []

    # FX-71: use is_file() so a directory path returns "not found" instead of PermissionError.
    if not cub_path.is_file():
        return ValidationResult(
            ok=False, errors=[f"CUB file not found: {cub_path}"]
        )
    if not json_path.exists():
        return ValidationResult(
            ok=False, errors=[f"JSON file not found: {json_path}"]
        )

    # Parse headers separately for the texture-warning check.
    headers, _map_rows_raw, _parse_errs = _parse_cub(cub_path)
    cub_errors, map_rows, _w, _h = _validate_cub(cub_path)
    errors.extend(cub_errors)

    # Texture warnings are non-blocking until real textures are added (FX-48).
    if not cub_errors:
        warnings.extend(_check_texture_warnings(headers, cub_path))

    data, json_err = _read_json_file(json_path)
    if json_err:
        errors.append(json_err)
        return ValidationResult(ok=False, errors=errors, warnings=warnings)

    # Pass map_rows only when cub had no structural errors (map usable)
    usable_map = map_rows if not cub_errors else []
    errors.extend(
        _validate_floor_json(data, usable_map, json_path.name)
    )

    return ValidationResult(ok=len(errors) == 0, errors=errors, warnings=warnings)


# ---------------------------------------------------------------------------
# Public API — multi-floor building validation
# ---------------------------------------------------------------------------

def validate_building(building_path: str | Path) -> ValidationResult:
    """Validate a building.json multi-floor plan.

    Loads each floor's .cub + floor.json (resolved relative to the
    building.json directory), validates each floor individually, then
    checks building-level constraints:
      * device_id and room.id unique across all floors
      * connector endpoints on walkable cells in correct levels
      * cross-floor links reference existing device ids
      * building-wide link graph has no cycle

    Args:
        building_path: Path to the building.json file.

    Returns:
        ValidationResult.
    """
    building_path = Path(building_path)
    base_dir = building_path.parent
    errors: list[str] = []

    if not building_path.exists():
        return ValidationResult(
            ok=False, errors=[f"building.json not found: {building_path}"]
        )

    bdata, json_err = _read_json_file(building_path)
    if json_err:
        return ValidationResult(ok=False, errors=[json_err])

    # FX-71: building.json top-level must be an object; [] / null / string / number
    # all trigger AttributeError on .get() without this guard.
    if not isinstance(bdata, dict):
        return ValidationResult(
            ok=False,
            errors=["building.json: must be a JSON object, not " + type(bdata).__name__],
        )

    if bdata.get("version") != 2:
        errors.append("building.json: 'version' must be 2")

    floors_meta = bdata.get("floors", [])
    if not isinstance(floors_meta, list) or not floors_meta:
        errors.append("building.json: 'floors' must be a non-empty list")
        return ValidationResult(ok=False, errors=errors)

    # --- Load and validate each floor ---
    # floor_data[level] = (map_rows, floor_json_data)
    floor_data: dict[int, tuple[list[str], dict]] = {}
    all_device_ids: dict[str, int] = {}   # device_id → level
    all_room_ids: dict[str, int] = {}     # room_id    → level

    for entry in floors_meta:
        # FX-71: each floor entry must be a dict; [1]/[null] entries trigger AttributeError.
        if not isinstance(entry, dict):
            errors.append("building.json: each floor entry must be an object")
            continue

        level = entry.get("level")
        floor_file = entry.get("floor")
        if level is None or not floor_file:
            errors.append(
                "building.json: each floor entry needs 'level' and 'floor' fields"
            )
            continue

        # FX-71: floor_file must be a string; a number/list causes TypeError on Path division.
        if not isinstance(floor_file, str):
            errors.append(
                f"building.json: floor entry 'floor' must be a string, got {type(floor_file).__name__}"
            )
            continue

        floor_json_path = base_dir / floor_file
        # Derive cub path from the floor.json's 'cub' field
        if not floor_json_path.exists():
            errors.append(
                f"building.json: floor level {level} file not found: {floor_json_path}"
            )
            continue

        fdata, json_err = _read_json_file(floor_json_path)
        if json_err:
            errors.append(f"floor level {level}: {json_err}")
            continue

        # FX-71: floor JSON inside building must also be a dict object.
        if not isinstance(fdata, dict):
            errors.append(
                f"floor level {level}: floor.json must be a JSON object, not {type(fdata).__name__}"
            )
            continue

        cub_name = fdata.get("cub", "")
        # FX-71: cub_name must be a non-empty string; a number/list causes TypeError on Path division.
        # An empty string becomes the floor_json_path.parent directory → PermissionError on read.
        if not isinstance(cub_name, str) or not cub_name:
            errors.append(
                f"floor level {level}: floor.json 'cub' must be a non-empty string"
            )
            # Still validate the floor JSON portion (skipping cub cross-checks)
            result = validate_floor(
                floor_json_path.parent / "_missing.cub", floor_json_path
            )
            for e in result.errors:
                errors.append(f"floor level {level}: {e}")
            # FX-71: level must be hashable (int/str); a list/dict would cause TypeError.
            if isinstance(level, (int, str)):
                floor_data[level] = ([], fdata)
            continue

        cub_path = floor_json_path.parent / cub_name
        result = validate_floor(cub_path, floor_json_path)
        for e in result.errors:
            errors.append(f"floor level {level}: {e}")

        # Even if there are errors, collect what we can for cross-floor checks
        # FX-71: use is_file() to avoid PermissionError on directory paths.
        cub_errs, map_rows, _, _ = _validate_cub(cub_path) if cub_path.is_file() else ([], [], 0, 0)
        # FX-71: level must be hashable (int/str); a list/dict would cause TypeError on dict key.
        if isinstance(level, (int, str)):
            floor_data[level] = (map_rows, fdata)
        else:
            errors.append(
                f"building.json: floor entry 'level' must be an int or string, got {type(level).__name__}"
            )

        for dev in fdata.get("devices", []):
            if not isinstance(dev, dict):
                continue
            did = dev.get("id")
            # FX-71: did must be a string to be used as a dict key.
            if did and isinstance(did, str):
                if did in all_device_ids:
                    errors.append(
                        f"building.json: device id '{did}' appears in both "
                        f"level {all_device_ids[did]} and level {level}"
                    )
                else:
                    all_device_ids[did] = level

        for room in fdata.get("rooms", []):
            if not isinstance(room, dict):
                continue
            rid = room.get("id")
            if rid:
                if rid in all_room_ids:
                    errors.append(
                        f"building.json: room id '{rid}' appears in both "
                        f"level {all_room_ids[rid]} and level {level}"
                    )
                else:
                    all_room_ids[rid] = level

    # --- Validate connectors ---
    # FX-71: valid_levels must only include hashable values.
    # Non-dict entries lack .get(); list/dict level values can't be added to a set.
    valid_levels: set[int | str] = {
        lev
        for e in floors_meta if isinstance(e, dict)
        for lev in (e.get("level"),)
        if isinstance(lev, (int, str))
    }
    # FX-71: connectors may be a non-list (object/string) — guard before iterating.
    raw_connectors = bdata.get("connectors", [])
    if not isinstance(raw_connectors, list):
        errors.append("building.json: 'connectors' must be a list")
        raw_connectors = []

    for i, conn in enumerate(raw_connectors):
        # FX-71: each connector must be a dict; [1]/[null] trigger AttributeError.
        if not isinstance(conn, dict):
            errors.append(f"building.json: connectors[{i}] must be an object")
            continue

        conn_id = conn.get("id", f"[{i}]")
        kind = conn.get("kind")
        if kind not in ("stairs", "elevator"):
            errors.append(
                f"building.json: connector '{conn_id}' kind must be 'stairs' or 'elevator'"
            )
        ends = conn.get("ends", [])
        # FX-71: ends must be a list; an int triggers TypeError on len().
        if not isinstance(ends, list):
            errors.append(
                f"building.json: connector '{conn_id}' 'ends' must be a list"
            )
            continue
        if len(ends) != 2:
            errors.append(
                f"building.json: connector '{conn_id}' must have exactly 2 ends"
            )
            continue
        for end in ends:
            # FX-71: each end must be a dict; [1]/[null] trigger AttributeError.
            if not isinstance(end, dict):
                errors.append(
                    f"building.json: connector '{conn_id}' end must be an object"
                )
                continue

            level = end.get("level")
            pos = end.get("pos")
            # FX-71: level must be hashable (int/str); a list triggers TypeError.
            if not isinstance(level, (int, str, type(None))):
                errors.append(
                    f"building.json: connector '{conn_id}' end 'level' must be int or string"
                )
                continue
            if level not in valid_levels:
                errors.append(
                    f"building.json: connector '{conn_id}' end references non-existent level {level}"
                )
                continue
            if level in floor_data:
                map_rows, _ = floor_data[level]
                if pos and isinstance(pos, list) and len(pos) == 2:
                    x, y = pos
                    # FX-71: x and y must be integers; floats cause TypeError in string indexing,
                    # and strings cause '<' not supported in comparisons inside _is_walkable.
                    if not isinstance(x, int) or not isinstance(y, int):
                        errors.append(
                            f"building.json: connector '{conn_id}' end at level {level} "
                            f"pos values must be integers"
                        )
                    elif not _is_walkable(map_rows, x, y):
                        errors.append(
                            f"building.json: connector '{conn_id}' end at level {level} "
                            f"pos [{x},{y}] is not on a walkable cell"
                        )
                else:
                    errors.append(
                        f"building.json: connector '{conn_id}' end at level {level} "
                        f"needs pos [x,y]"
                    )

    # --- Cross-floor links ---
    building_adj: dict[str, list[str]] = {did: [] for did in all_device_ids}
    # FX-71: links may be a non-list (object/string) — guard before iterating.
    raw_links = bdata.get("links", [])
    if not isinstance(raw_links, list):
        errors.append("building.json: 'links' must be a list")
        raw_links = []

    for i, link in enumerate(raw_links):
        # FX-71: each link must be a dict; [1]/[null] trigger AttributeError.
        if not isinstance(link, dict):
            errors.append(f"building.json: links[{i}] must be an object")
            continue

        frm = link.get("from")
        to = link.get("to")
        # FX-71: frm/to must be strings; a list/dict triggers TypeError on `not in`.
        if frm is not None and not isinstance(frm, str):
            errors.append(
                f"building.json: cross-floor link[{i}].from must be a string"
            )
            frm = None
        if to is not None and not isinstance(to, str):
            errors.append(
                f"building.json: cross-floor link[{i}].to must be a string"
            )
            to = None
        if frm and frm not in all_device_ids:
            errors.append(
                f"building.json: cross-floor link[{i}].from '{frm}' is not a known device id"
            )
        if to and to not in all_device_ids:
            errors.append(
                f"building.json: cross-floor link[{i}].to '{to}' is not a known device id"
            )
        if frm and to and frm in building_adj:
            building_adj[frm].append(to)

    # Also add per-floor links into the building graph for cycle check
    for level, (_, fdata) in floor_data.items():
        for link in fdata.get("links", []):
            # FX-71: each per-floor link must be a dict; [1] triggers AttributeError.
            if not isinstance(link, dict):
                continue
            frm = link.get("from")
            to = link.get("to")
            if frm and to and frm in building_adj:
                building_adj[frm].append(to)

    if _has_cycle(building_adj):
        errors.append(
            "building.json: building-wide link graph contains a cycle"
        )

    return ValidationResult(ok=len(errors) == 0, errors=errors)
