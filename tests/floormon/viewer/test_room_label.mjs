/**
 * tests/floormon/viewer/test_room_label.mjs
 * ------------------------------------------
 * Tests for _labelAnchor() — room label placement for cells-based rooms.
 *
 * Bug reproduced by this file (fix in viewer.js _drawLabels):
 *   L-shaped corridor rooms (e.g., East Hallway / "eh") had their label
 *   placed at bounding-box top (y_min of all cells), which overlapped
 *   device icons at the same y. Fix: use the widest row's y instead.
 *
 * Run:
 *   node --test tests/floormon/viewer/test_room_label.mjs
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath, pathToFileURL } from "node:url";
import { join, dirname } from "node:path";

const __dirname = dirname(fileURLToPath(import.meta.url));
const VIEWER_DIR = join(__dirname, "..", "..", "..", "floormon", "viewer");

const CELL = 32; // must match viewer.js

// ---------------------------------------------------------------------------
// Minimal DOM stubs (same pattern as test_net.mjs / test_room_status.mjs)
// ---------------------------------------------------------------------------

function setupGlobals() {
  globalThis.window = globalThis;
  globalThis.document = {
    readyState: "loading",
    getElementById: () => null,
    addEventListener: () => {},
    documentElement: { dataset: {} },
    createElementNS: () => ({ setAttribute: () => {}, appendChild: () => {} }),
    createElement: () => ({ setAttribute: () => {}, appendChild: () => {} }),
  };
  globalThis.location = { search: "" };
  globalThis.fetch = async () => ({ ok: false, text: async () => "" });
  globalThis.matchMedia = () => ({ matches: false });
  globalThis.URLSearchParams = class {
    constructor(s) { this._s = s || ""; }
    get() { return null; }
  };
  globalThis.setTimeout  = () => 0;
  globalThis.clearTimeout = () => {};
}

setupGlobals();

const { _labelAnchor } =
  await import(pathToFileURL(join(VIEWER_DIR, "viewer.js")).href);

// ---------------------------------------------------------------------------
// Test fixtures
// ---------------------------------------------------------------------------

// East Hallway ("eh") — L-shaped corridor.
// Narrow vertical part at top (y=15,16, 3 cells wide x=28..30);
// wide horizontal part (y=17,18, 12 cells wide x=28..39).
function makeEastHallwayCells() {
  const cells = [];
  // narrow vertical strip (top)
  for (let y = 15; y <= 16; y++)
    for (let x = 28; x <= 30; x++) cells.push([x, y]);
  // wide horizontal corridor
  for (let y = 17; y <= 18; y++)
    for (let x = 28; x <= 39; x++) cells.push([x, y]);
  // mid section
  for (let y = 19; y <= 22; y++)
    for (let x = 28; x <= 32; x++) cells.push([x, y]);
  return cells;
}

// ---------------------------------------------------------------------------
// Tests — FAIL before fix, PASS after
// ---------------------------------------------------------------------------

test("_labelAnchor: cells room uses widest-row y, not bounding-box top y", () => {
  const room = { id: "eh", cells: makeEastHallwayCells() };
  const anchor = _labelAnchor(room);
  assert.ok(anchor, "_labelAnchor must return a value for cells room");

  const bbox_top_ly = 15 * CELL + 14;   // old (wrong) position
  const widest_row_ly = 17 * CELL + 14; // expected new position (widest row y=17)

  assert.notEqual(
    anchor.ly,
    bbox_top_ly,
    `label must NOT sit at bounding-box top y=${15}*CELL+14 (overlaps device at y=15)`
  );
  assert.equal(
    anchor.ly,
    widest_row_ly,
    `label must sit at widest-row top y=${17}*CELL+14`
  );
});

test("_labelAnchor: cells room uses widest-row horizontal center for x", () => {
  const room = { id: "eh", cells: makeEastHallwayCells() };
  const anchor = _labelAnchor(room);

  // Widest row spans x=28..39 (12 cells).
  // Center = (28 + 39 + 1) / 2 * CELL = (28 + 40) / 2 * CELL = 34 * CELL
  const expected_lx = (28 + 40) / 2 * CELL; // = 34 * CELL = 1088
  assert.equal(anchor.lx, expected_lx,
    "label x must be at horizontal center of widest row");
});

test("_labelAnchor: rect room stays at bounding-box top (unchanged)", () => {
  // rect format: [x0, y0, x1, y1]
  const room = { id: "office", rect: [5, 3, 12, 8] };
  const anchor = _labelAnchor(room);
  assert.ok(anchor, "_labelAnchor must return a value for rect room");

  const expected_lx = (5 + 12 + 1) / 2 * CELL; // = 9 * CELL
  const expected_ly = 3 * CELL + 14;
  assert.equal(anchor.lx, expected_lx);
  assert.equal(anchor.ly, expected_ly);
});

test("_labelAnchor: single-cell room vertically centres label", () => {
  const room = { id: "tiny", cells: [[3, 5]] };
  const anchor = _labelAnchor(room);
  // tinyH: single row — centre label vertically
  const expected_ly = 5 * CELL + CELL / 2 + 4;
  assert.equal(anchor.ly, expected_ly,
    "single-cell room label must be vertically centred");
});
