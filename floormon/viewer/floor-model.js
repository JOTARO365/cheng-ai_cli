/**
 * floor-model.js — load and validate floor.json; build room/device maps.
 *
 * Python validate_floor is the sole validator of floor.json correctness
 * (user decision 2026-11-28).  buildFloorModel renders safely — it never
 * throws and never hangs — but does not enforce every Python rule.
 * No DOM, no network — pure data processing.
 *
 * FX-68 (option A, 2026-11-28): the JS written-form scanner
 * (_scanCoordLiterals and helpers) has been removed.  JSON.parse converts
 * 1.0 → 1 so the written-form rule is invisible to JS; Python enforces it
 * on import/save (T-07).  The rawJson parameter is kept for call-site
 * compatibility but is no longer used.
 *
 * @module floor-model
 */

"use strict";

/** Module-level set so it is allocated once, not per-room-loop. */
const _ROOM_KINDS = new Set(["room", "corridor", "stairs", "outdoor"]);

// ---------------------------------------------------------------------------
// Public API — build floor model
// ---------------------------------------------------------------------------

/**
 * Validate and build a floor model from parsed floor.json data and the cub grid.
 *
 * @param {object} data         Parsed floor.json object (must be a plain object).
 * @param {Uint8Array[]} grid   Grid rows from parseCub(); empty array = skip position checks.
 * @param {string} source       Filename for error messages.
 * @param {string|null} rawJson Kept for call-site compatibility; no longer used (FX-68).
 * @returns {{ ok: boolean, errors: string[], rooms: Map, devices: Map, roomAt: Function }}
 */
export function buildFloorModel(data, grid, source, rawJson) {
  // FX-63: outer try/catch ensures this function never throws — any unexpected
  // error from a sub-validator or the lookup builder is returned as ok:false.
  try {
    return _buildFloorModelInner(data, grid, source, rawJson);
  } catch (err) {
    return {
      ok: false,
      errors: [`${source}: unexpected internal error — ${err.message}`],
      rooms:  new Map(),
      devices: new Map(),
      roomAt: () => "",
    };
  }
}

/** Inner implementation — called only from buildFloorModel's try/catch. */
function _buildFloorModelInner(data, grid, source, rawJson) {
  const errors = [];

  // Guard: floor.json must be a plain object, not null, array, or primitive.
  if (data === null || typeof data !== "object" || Array.isArray(data)) {
    errors.push(
      `${source}: floor.json must be a JSON object, got ${
        data === null ? "null" : Array.isArray(data) ? "array" : typeof data
      }`,
    );
    return { ok: false, errors, rooms: new Map(), devices: new Map(), roomAt: () => "" };
  }

  if (data.version !== 1) {
    errors.push(`${source}: 'version' must be 1`);
  }

  const roomsRaw = Array.isArray(data.rooms) ? data.rooms : [];
  const devsRaw  = Array.isArray(data.devices) ? data.devices : [];
  // Missing 'links' key = no links (same as []). Error only when present but not an array.
  const linksRaw = data.links === undefined
    ? []
    : Array.isArray(data.links) ? data.links : [];

  if (!Array.isArray(data.rooms))   errors.push(`${source}: 'rooms' must be a list`);
  if (!Array.isArray(data.devices)) errors.push(`${source}: 'devices' must be a list`);
  if (data.links !== undefined && !Array.isArray(data.links))
    errors.push(`${source}: 'links' must be a list`);

  const rooms   = _validateRooms(roomsRaw, grid, source, errors);
  const { devices, adj } = _validateDevices(devsRaw, rooms, grid, source, errors);
  _validateLinks(linksRaw, devices, adj, source, errors);

  // Optional top-level doors[] (§5.3 schema v1 extension)
  if (data.doors !== undefined && grid.length > 0) {
    _validateDoors(data.doors, grid, source, errors);
  } else if (data.doors !== undefined && !Array.isArray(data.doors)) {
    errors.push(`${source}: 'doors' must be a list`);
  }

  const { lookup, height, width } = _buildLookup(rooms, grid);

  function roomAt(x, y) {
    if (y < 0 || y >= height || x < 0 || x >= width) return "";
    return lookup[y * width + x];
  }

  return { ok: errors.length === 0, errors, rooms, devices, roomAt };
}

// ---------------------------------------------------------------------------
// Sub-validators (each ≤ ~40 lines)
// ---------------------------------------------------------------------------

/** Validate rooms array. Returns Map<id, room>. Pushes errors in-place. */
function _validateRooms(roomsRaw, grid, source, errors) {
  const rooms = new Map();
  const mapHeight = grid.length;
  // Use reduce instead of spread to avoid RangeError on maps with many rows (G-A23).
  const mapWidth  = mapHeight > 0 ? grid.reduce((m, r) => r.length > m ? r.length : m, 0) : 0;

  for (let i = 0; i < roomsRaw.length; i++) {
    const r = roomsRaw[i];
    if (r === null || typeof r !== "object" || Array.isArray(r)) {
      errors.push(`${source}: rooms[${i}] must be an object`);
      continue;
    }
    if (typeof r.id !== "string" || r.id === "") {
      errors.push(`${source}: rooms[${i}] 'id' must be a non-empty string`);
      continue;
    }
    if (rooms.has(r.id)) errors.push(`${source}: duplicate room id '${r.id}'`);
    rooms.set(r.id, r);

    if (r.rect !== undefined && mapHeight > 0) {
      _checkRoomRect(r.id, r.rect, mapWidth, mapHeight, grid, source, errors);
    }
    if (r.cells !== undefined && mapHeight > 0) {
      _checkRoomCells(r.id, r.cells, mapWidth, mapHeight, grid, source, errors);
    }
    // Optional name_en: string ≤ 60 Unicode code points (§5.3 schema v1 extension).
    // Use spread iterator ([...str].length) not str.length (which counts UTF-16 code
    // units, so each astral-plane character e.g. emoji counts as 2). User decision 2026-11-27.
    if (r.name_en !== undefined) {
      if (typeof r.name_en !== "string") {
        errors.push(`${source}: room '${r.id}' name_en must be a string`);
      } else {
        const cpLen = [...r.name_en].length;
        if (cpLen > 60) {
          errors.push(
            `${source}: room '${r.id}' name_en exceeds 60 code points (${cpLen})`,
          );
        }
      }
    }
    // Optional kind: enum (§5.3 schema v1 extension; default implied "room").
    // _ROOM_KINDS is defined at module level (not inside the loop) to avoid
    // allocating a new Set on every room.
    if (r.kind !== undefined && !_ROOM_KINDS.has(r.kind)) {
      errors.push(
        `${source}: room '${r.id}' kind '${r.kind}' must be one of ` +
        `['corridor','outdoor','room','stairs']`,
      );
    }
  }
  return rooms;
}

/**
 * Check room rect is valid and entirely inside the map.
 * rect [x0,y0,x1,y1] is INCLUSIVE: valid when 0 <= x0 <= x1 < W and 0 <= y0 <= y1 < H.
 * User decision 2026-11-26.
 */
function _checkRoomRect(roomId, rect, mapWidth, mapHeight, grid, source, errors) {
  if (!Array.isArray(rect) || rect.length !== 4 ||
      !rect.every((c) => Number.isInteger(c))) {
    errors.push(`${source}: room '${roomId}' rect must be [x0,y0,x1,y1] integers`);
    return;
  }
  const [x0, y0, x1, y1] = rect;
  if (x0 > x1 || y0 > y1) {
    errors.push(`${source}: room '${roomId}' rect [${x0},${y0},${x1},${y1}] is degenerate`);
    return;
  }
  // Inclusive end: x1 and y1 must be valid indices (< W and < H)
  if (x0 < 0 || y0 < 0 || x1 >= mapWidth || y1 >= mapHeight) {
    errors.push(
      `${source}: room '${roomId}' rect [${x0},${y0},${x1},${y1}] is outside map bounds ` +
      `(map is ${mapWidth}×${mapHeight})`,
    );
    return;
  }
  // At least one walkable cell must exist inside the rect
  if (grid.length > 0) {
    let hasWalkable = false;
    outer: for (let y = y0; y <= y1; y++) {
      for (let x = x0; x <= x1; x++) {
        if (y < grid.length && x < grid[y].length && grid[y][x] === 0) {
          hasWalkable = true;
          break outer;
        }
      }
    }
    if (!hasWalkable) {
      errors.push(
        `${source}: room '${roomId}' rect [${x0},${y0},${x1},${y1}] has no walkable cell ` +
        `(entire area is walls)`,
      );
    }
  }
}

/**
 * Check explicit cells list: each entry must be in-bounds; at least one must be walkable.
 * Why: a room whose cells are all outside the map or all on walls is unusable.
 */
function _checkRoomCells(roomId, cells, mapWidth, mapHeight, grid, source, errors) {
  // Non-list cells is always an error (AF §5.3 schema v1); report it.
  if (!Array.isArray(cells)) {
    errors.push(`${source}: room '${roomId}' cells must be a list`);
    return;
  }
  const outOfBounds = [];
  let hasWalkable = false;
  for (const entry of cells) {
    if (!Array.isArray(entry) || entry.length !== 2 ||
        !entry.every((c) => Number.isInteger(c))) {
      // Every malformed entry is reported; we do not silently skip it.
      errors.push(
        `${source}: room '${roomId}' cells entry must be [x, y] integers ` +
        `(got ${JSON.stringify(entry)})`,
      );
      continue;
    }
    const [x, y] = entry;
    if (x < 0 || x >= mapWidth || y < 0 || y >= mapHeight) {
      outOfBounds.push(`[${x},${y}]`);
    } else if (y < grid.length && x < grid[y].length && grid[y][x] === 0) {
      hasWalkable = true;
    }
  }
  if (outOfBounds.length > 0) {
    errors.push(
      `${source}: room '${roomId}' cells entries outside map bounds: ` +
      `${outOfBounds.join(", ")} (map is ${mapWidth}×${mapHeight})`,
    );
  }
  if (!hasWalkable && outOfBounds.length === 0) {
    errors.push(
      `${source}: room '${roomId}' cells has no walkable cell (entire area is walls)`,
    );
  }
}

/** Validate devices array. Returns Map<id, device> and adjacency Map. Pushes errors in-place. */
function _validateDevices(devsRaw, rooms, grid, source, errors) {
  const devices = new Map();
  const adj = new Map();

  for (let i = 0; i < devsRaw.length; i++) {
    const d = devsRaw[i];
    if (d === null || typeof d !== "object" || Array.isArray(d)) {
      errors.push(`${source}: devices[${i}] must be an object`);
      continue;
    }
    // FX-62: type check like rooms[].id — truthiness alone let {} / [] / 123 / true through
    if (typeof d.id !== "string" || d.id === "") {
      errors.push(`${source}: devices[${i}] 'id' must be a non-empty string`);
      continue;
    }
    if (devices.has(d.id)) errors.push(`${source}: duplicate device id '${d.id}'`);
    devices.set(d.id, d);
    adj.set(d.id, []);

    for (const fld of ["room", "pos", "critical", "probe"]) {
      if (!(fld in d)) errors.push(`${source}: device '${d.id}' missing field '${fld}'`);
    }
    if ("room" in d && typeof d.room !== "string")
      errors.push(`${source}: device '${d.id}' room must be a string`);
    else if (d.room && !rooms.has(d.room))
      errors.push(`${source}: device '${d.id}' references unknown room '${d.room}'`);

    _checkDevicePos(d.id, d.pos, grid, source, errors);

    if (d.probe && typeof d.probe === "object" && !("type" in d.probe))
      errors.push(`${source}: device '${d.id}' probe missing 'type'`);
  }
  return { devices, adj };
}

/**
 * Check device pos is [x, y] integers on a walkable cell.
 * Integers only: booleans and floats are rejected (Number.isInteger(true) === false).
 */
function _checkDevicePos(deviceId, pos, grid, source, errors) {
  if (pos === undefined) return;
  if (!Array.isArray(pos) || pos.length !== 2 ||
      !Number.isInteger(pos[0]) || !Number.isInteger(pos[1])) {
    errors.push(`${source}: device '${deviceId}' pos must be [x, y] integers`);
    return;
  }
  if (grid.length > 0) {
    const [x, y] = pos;
    const walkable = y >= 0 && y < grid.length &&
                     x >= 0 && x < grid[y].length &&
                     grid[y][x] === 0;
    if (!walkable)
      errors.push(`${source}: device '${deviceId}' pos [${x},${y}] is outside map or on a wall`);
  }
}

/** Validate links and push cycle error when found. */
function _validateLinks(linksRaw, devices, adj, source, errors) {
  for (let i = 0; i < linksRaw.length; i++) {
    const lnk = linksRaw[i];
    if (lnk === null || typeof lnk !== "object") {
      errors.push(`${source}: links[${i}] must be an object`);
      continue;
    }
    if (!lnk.from) errors.push(`${source}: links[${i}] missing 'from'`);
    if (!lnk.to)   errors.push(`${source}: links[${i}] missing 'to'`);
    if (lnk.from && !devices.has(lnk.from))
      errors.push(`${source}: link[${i}].from '${lnk.from}' is not a known device id`);
    if (lnk.to && !devices.has(lnk.to))
      errors.push(`${source}: link[${i}].to '${lnk.to}' is not a known device id`);
    if (lnk.from && lnk.to && adj.has(lnk.from)) adj.get(lnk.from).push(lnk.to);
  }

  if (_hasCycle(adj)) {
    errors.push(`${source}: links contain a cycle (not allowed — used for root-cause inference)`);
  }
}

/**
 * Validate top-level doors[] array (§5.3 schema v1 extension).
 * Each entry [x, y, dir] must be [int, int, "h"|"v"], coords inside map,
 * and sit on a boundary where at least one adjacent cell is walkable.
 * "h" = boundary between row (y-1) and row y (top of cell (x,y)).
 * "v" = boundary between col (x-1) and col x (left of cell (x,y)).
 */
function _validateDoors(doorsRaw, grid, source, errors) {
  if (!Array.isArray(doorsRaw)) {
    errors.push(`${source}: 'doors' must be a list`);
    return;
  }
  const mapHeight = grid.length;
  // Use reduce instead of spread to avoid RangeError on maps with many rows (G-A23).
  const mapWidth  = mapHeight > 0 ? grid.reduce((m, r) => r.length > m ? r.length : m, 0) : 0;

  function cellWalkable(cx, cy) {
    if (cy >= 0 && cy < grid.length && cx >= 0 && cx < grid[cy].length) {
      return grid[cy][cx] === 0;
    }
    return false;
  }

  for (let i = 0; i < doorsRaw.length; i++) {
    const door = doorsRaw[i];
    if (!Array.isArray(door) || door.length !== 3) {
      errors.push(`${source}: doors[${i}] must be [x, y, 'h'|'v']`);
      continue;
    }
    const [x, y, d] = door;
    if (!Number.isInteger(x) || !Number.isInteger(y)) {
      errors.push(
        `${source}: doors[${i}] x and y must be integers, got ${typeof x}/${typeof y}`,
      );
      continue;
    }
    if (d !== "h" && d !== "v") {
      errors.push(`${source}: doors[${i}] direction must be 'h' or 'v', got ${JSON.stringify(d)}`);
      continue;
    }
    if (x < 0 || x >= mapWidth || y < 0 || y >= mapHeight) {
      errors.push(
        `${source}: doors[${i}] pos [${x},${y}] outside map ${mapWidth}×${mapHeight}`,
      );
      continue;
    }
    if (d === "h") {
      if (y < 1) {
        errors.push(`${source}: doors[${i}] 'h' door at y=0 has no cell above`);
        continue;
      }
      if (!cellWalkable(x, y) && !cellWalkable(x, y - 1)) {
        errors.push(
          `${source}: doors[${i}] 'h' door at [${x},${y}] has no walkable cell on either side`,
        );
      }
    } else {
      if (x < 1) {
        errors.push(`${source}: doors[${i}] 'v' door at x=0 has no cell to the left`);
        continue;
      }
      if (!cellWalkable(x, y) && !cellWalkable(x - 1, y)) {
        errors.push(
          `${source}: doors[${i}] 'v' door at [${x},${y}] has no walkable cell on either side`,
        );
      }
    }
  }
}

/**
 * Build roomAt lookup table from rooms and grid.
 *
 * FX-63: guards prevent TypeError and infinite-loop on malformed input.
 *
 * Why guards here, not only in _checkRoomRect/_checkRoomCells:
 *   _validateRooms adds every room whose id is a valid string to the Map
 *   BEFORE checking its rect/cells shape, so invalid geometry still reaches
 *   this function.  _checkRoomRect already rejects the bad shapes with
 *   appropriate error messages; we skip silently here — the error is already
 *   in the errors[] array.
 *
 * Clamping rationale: iteration must be bounded by the actual map dimensions,
 *   not by what the floor file declares.  Without clamping, rect:[1,1,1e400,7]
 *   (parsed to Infinity) loops forever, and rect:[0,0,100000000,100000000]
 *   iterates 10^16 times.  After clamping the loop runs at most W×H iterations.
 */
function _buildLookup(rooms, grid) {
  const height = grid.length;
  // Use reduce instead of spread to avoid RangeError on maps with many rows (G-A23).
  const width  = height > 0 ? grid.reduce((m, r) => r.length > m ? r.length : m, 0) : 0;
  const lookup = new Array(height * width).fill("");

  for (const [roomId, room] of rooms) {
    if (room.rect !== undefined && room.rect !== null) {
      // Guard: skip rooms whose rect is not a valid array of 4 finite integers.
      // Non-array values (true, 1, {}) and non-finite values (Infinity, NaN)
      // have already been reported by _checkRoomRect; skip to avoid TypeError
      // or an infinite loop.
      if (!Array.isArray(room.rect) || room.rect.length !== 4 ||
          !room.rect.every((c) => Number.isInteger(c) && Number.isFinite(c))) continue;
      const [x0, y0, x1, y1] = room.rect;
      // Clamp iteration to actual map bounds — defence in depth against any
      // rect that slips past _checkRoomRect (e.g. during fuzz testing or if
      // grid is an empty array).
      const bx0 = Math.max(0, x0), by0 = Math.max(0, y0);
      const bx1 = Math.min(width  - 1, x1), by1 = Math.min(height - 1, y1);
      for (let y = by0; y <= by1; y++) {
        for (let x = bx0; x <= bx1; x++) {
          lookup[y * width + x] = roomId;
        }
      }
    } else if (Array.isArray(room.cells)) {
      for (const cell of room.cells) {
        // Guard: skip non-array or non-integer cell entries.
        // _checkRoomCells already reports these; skip here to avoid TypeError
        // when destructuring a non-iterable item (e.g. null, 1, true, {}).
        if (!Array.isArray(cell) || cell.length < 2 ||
            !Number.isInteger(cell[0]) || !Number.isInteger(cell[1])) continue;
        const [x, y] = cell;
        if (y >= 0 && y < height && x >= 0 && x < width)
          lookup[y * width + x] = roomId;
      }
    }
  }
  return { lookup, height, width };
}

// ---------------------------------------------------------------------------
// Iterative DFS cycle detection
// ---------------------------------------------------------------------------

/**
 * Iterative DFS cycle detection on a directed adjacency Map.
 *
 * Why iterative: recursive DFS blows the JS call stack on large device graphs;
 * iterative keeps the same O(V+E) complexity without that constraint.
 */
function _hasCycle(adj) {
  const WHITE = 0, GRAY = 1, BLACK = 2;
  const color = new Map([...adj.keys()].map((k) => [k, WHITE]));

  for (const [start, state] of color) {
    if (state !== WHITE) continue;
    color.set(start, GRAY);
    // Stack entries: [node, neighbor_index]
    const stack = [[start, 0]];

    while (stack.length > 0) {
      const top = stack[stack.length - 1];
      const [node, idx] = top;
      const neighbors = adj.get(node) || [];

      if (idx >= neighbors.length) {
        stack.pop();
        color.set(node, BLACK);
        continue;
      }
      top[1] += 1;  // advance the neighbor index in-place
      const nb = neighbors[idx];
      if (!color.has(nb)) continue;
      const c = color.get(nb);
      if (c === GRAY) return true;
      if (c === WHITE) {
        color.set(nb, GRAY);
        stack.push([nb, 0]);
      }
    }
  }
  return false;
}
