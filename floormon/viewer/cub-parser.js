/**
 * cub-parser.js — parse and validate .cub map files in the browser.
 *
 * Mirrors the Python validator rules in floormon/floors/validator.py so both
 * sides reject the same malformed maps.  Pure text processing — no DOM, no
 * network.  Safe to call with untrusted map text.
 *
 * @module cub-parser
 */

"use strict";

/** Required texture-path header keys in every .cub file. */
const REQUIRED_HEADERS = new Set(["NO", "SO", "WE", "EA"]);
/** Required color headers. */
const COLOR_HEADERS = new Set(["F", "C"]);
/** Valid characters inside the map grid. */
const PLAYER_CHARS = new Set(["N", "S", "E", "W"]);
// Angle offsets for player start direction (radians, 0 = east)
const PLAYER_ANGLES = { N: -Math.PI / 2, S: Math.PI / 2, E: 0, W: Math.PI };

/**
 * Parse a raw .cub string.
 *
 * @param {string} text  Raw .cub file content.
 * @returns {{ headers: Object<string,string>, mapRows: string[], errors: string[] }}
 */
function _parseCubText(text) {
  const headers = {};
  const mapRows = [];
  const errors = [];
  let inMap = false;

  const lines = text.split(/\r?\n/);

  for (let i = 0; i < lines.length; i++) {
    const lineno = i + 1;
    const raw = lines[i];

    if (inMap) {
      mapRows.push(raw);
      continue;
    }

    const stripped = raw.trim();

    if (stripped === "") {
      // Blank line after at least one header → start of map block.
      if (Object.keys(headers).length > 0) {
        inMap = true;
      }
      continue;
    }

    // Header line: first token is the key.
    const spaceIdx = stripped.search(/\s/);
    const key = spaceIdx === -1 ? stripped : stripped.slice(0, spaceIdx);
    const value = spaceIdx === -1 ? "" : stripped.slice(spaceIdx + 1).trim();

    if (REQUIRED_HEADERS.has(key) || COLOR_HEADERS.has(key)) {
      if (key in headers) {
        errors.push(`line ${lineno}: duplicate header '${key}'`);
      } else {
        headers[key] = value;
      }
    } else if (/^[01NSEW ]+$/.test(stripped)) {
      // Map row before blank separator — accept gracefully.
      inMap = true;
      mapRows.push(raw);
    } else {
      errors.push(`line ${lineno}: unrecognised header or bad map character '${stripped.slice(0, 20)}'`);
    }
  }

  return { headers, mapRows, errors };
}

/** Validate color-header values (r,g,b each 0-255). */
function _validateColorHeader(key, value) {
  const errors = [];
  const m = /^\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*$/.exec(value);
  if (!m) {
    errors.push(`.cub header '${key}': invalid color '${value}' (expected r,g,b)`);
    return errors;
  }
  for (let i = 1; i <= 3; i++) {
    if (parseInt(m[i], 10) > 255) {
      errors.push(`.cub header '${key}': component ${i - 1} value ${m[i]} exceeds 255`);
    }
  }
  return errors;
}

/** Validate headers: required keys present, colors valid. */
function _validateHeaders(headers) {
  const errors = [];
  for (const key of REQUIRED_HEADERS) {
    if (!(key in headers)) errors.push(`.cub missing required header '${key}'`);
  }
  for (const key of COLOR_HEADERS) {
    if (!(key in headers)) {
      errors.push(`.cub missing required header '${key}'`);
    } else {
      errors.push(..._validateColorHeader(key, headers[key]));
    }
  }
  return errors;
}

/** Strip trailing blank rows from map rows. */
function _stripBlankRows(rows) {
  let end = rows.length;
  while (end > 0 && rows[end - 1].trim() === "") end--;
  return rows.slice(0, end);
}

/** Validate map content: valid chars, exactly 1 player, map enclosed. */
function _validateMapContent(rows) {
  const errors = [];
  if (rows.length === 0) {
    errors.push(".cub map is empty");
    return { errors, playerX: 0, playerY: 0, playerAngle: 0 };
  }

  const players = [];
  for (let y = 0; y < rows.length; y++) {
    for (let x = 0; x < rows[y].length; x++) {
      const ch = rows[y][x];
      // Valid characters: 0, 1, space, N, S, E, W
      if (ch !== "0" && ch !== "1" && ch !== " " && !PLAYER_CHARS.has(ch)) {
        errors.push(`.cub map (${x},${y}): invalid character '${ch}'`);
      }
      if (PLAYER_CHARS.has(ch)) {
        players.push({ x, y, ch });
      }
    }
  }

  if (players.length === 0) {
    errors.push(".cub map has no player start position (N/S/E/W)");
  } else if (players.length > 1) {
    errors.push(`.cub map has ${players.length} player start positions; must be exactly 1`);
  }

  // Enclosed-map check: every walkable cell (0 or player) must have all
  // 4 neighbours reachable (not boundary or space).
  const h = rows.length;
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < rows[y].length; x++) {
      const ch = rows[y][x];
      if (ch !== "0" && !PLAYER_CHARS.has(ch)) continue;
      for (const [dx, dy] of [[0, -1], [0, 1], [-1, 0], [1, 0]]) {
        const nx = x + dx, ny = y + dy;
        if (ny < 0 || ny >= h) {
          errors.push(`.cub map (${x},${y}): floor cell adjacent to map boundary (not enclosed)`);
          break;
        }
        const row = rows[ny];
        if (nx < 0 || nx >= row.length) {
          errors.push(`.cub map (${x},${y}): floor cell adjacent to map boundary (not enclosed)`);
          break;
        }
        if (row[nx] === " ") {
          errors.push(`.cub map (${x},${y}): floor cell adjacent to space (not enclosed)`);
          break;
        }
      }
    }
  }

  const p = players[0] || { x: 0, y: 0, ch: "N" };
  const playerAngle = PLAYER_ANGLES[p.ch] ?? 0;
  return { errors, playerX: p.x, playerY: p.y, playerAngle };
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/**
 * Parse and validate a .cub file text.
 *
 * @param {string} text  Raw .cub content.
 * @returns {{
 *   ok: boolean,
 *   errors: string[],
 *   grid: Uint8Array[],      one Uint8Array per row; 1=wall, 0=floor
 *   width: number,
 *   height: number,
 *   playerX: number,
 *   playerY: number,
 *   playerAngle: number,     radians
 *   headers: Object<string,string>
 * }}
 *
 * Why return a Uint8Array grid: downstream raycaster reads millions of cells
 * per frame; a typed array is significantly faster than string indexing.
 */
export function parseCub(text) {
  const { headers, mapRows, errors: parseErrors } = _parseCubText(text);
  const errors = [...parseErrors, ..._validateHeaders(headers)];

  const cleanRows = _stripBlankRows(mapRows);
  const { errors: mapErrors, playerX, playerY, playerAngle } = _validateMapContent(cleanRows);
  errors.push(...mapErrors);

  // Build typed grid even when there are errors (parser is best-effort).
  // Use reduce instead of spread to avoid RangeError on maps with many rows (G-A23).
  const height = cleanRows.length;
  const width = height > 0 ? cleanRows.reduce((m, r) => r.length > m ? r.length : m, 0) : 0;
  const grid = [];
  for (let y = 0; y < height; y++) {
    const row = new Uint8Array(width);
    for (let x = 0; x < width; x++) {
      const ch = cleanRows[y][x];
      // Treat space and out-of-row as wall to keep outer boundary intact.
      row[x] = ch === undefined || ch === " " || ch === "1" ? 1 : 0;
    }
    grid.push(row);
  }

  return { ok: errors.length === 0, errors, grid, width, height, playerX, playerY, playerAngle, headers };
}

/**
 * Return true when grid cell (x, y) is walkable (floor or player start).
 *
 * @param {Uint8Array[]} grid
 * @param {number} x
 * @param {number} y
 */
export function isWalkable(grid, x, y) {
  const iy = Math.floor(y), ix = Math.floor(x);
  if (iy < 0 || iy >= grid.length) return false;
  if (ix < 0 || ix >= grid[iy].length) return false;
  return grid[iy][ix] === 0;
}
