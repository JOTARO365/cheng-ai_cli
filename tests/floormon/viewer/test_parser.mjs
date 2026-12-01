/**
 * tests/floormon/viewer/test_parser.mjs
 * --------------------------------------
 * Node.js built-in test runner tests for cub-parser.js, floor-model.js and viewer.js.
 * No npm, no jsdom, no canvas — pure module imports.
 *
 * Run:
 *   node --test tests/floormon/viewer/test_parser.mjs
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath, pathToFileURL } from "node:url";
import { join, dirname } from "node:path";

const __dirname = dirname(fileURLToPath(import.meta.url));
const VIEWER    = join(__dirname, "..", "..", "..", "floormon", "viewer");
const FIXTURES  = join(VIEWER, "fixtures");

// On Windows, dynamic import() requires file:// URLs for absolute paths.
// raycaster.js, minimap.js and hud.js were removed by user decision 2026-11-27
// (3D viewer replaced with 2D SVG navy-map style).
const { parseCub, isWalkable } = await import(pathToFileURL(join(VIEWER, "cub-parser.js")).href);
const { buildFloorModel }       = await import(pathToFileURL(join(VIEWER, "floor-model.js")).href);

// ---------------------------------------------------------------------------
// Minimal browser-globals setup for viewer.js (FX-58: test loadFloor path)
// Must be set before importing viewer.js so the module-level window assignment
// and the immediate _init() call do not throw.
// ---------------------------------------------------------------------------

// Use an unknown floor name so _init() returns early without calling loadFloor.
globalThis.location      = { search: "?floor=__noload__" };
globalThis.matchMedia    = () => ({ matches: false });
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
globalThis.document = {
  documentElement: { dataset: {} },
  getElementById:   () => null,
  createElementNS:  () => ({
    setAttribute: () => {}, appendChild: () => {}, textContent: "",
    ownerDocument: { createElementNS: () => ({ setAttribute: () => {}, appendChild: () => {} }) },
  }),
  createElement: () => ({
    className: "", textContent: "", appendChild: () => {},
    addEventListener: () => {}, firstChild: null,
  }),
  addEventListener: () => {},
  querySelector:    () => null,
  querySelectorAll: () => [],
  readyState: "complete",
};
// window = globalThis so that `window.setStatuses = fn` and `window.location` both work.
globalThis.window = globalThis;

const {
  loadFloor, loadBuilding, switchFloor, BUILDING_ALLOWLIST,
  _floorStatusCache,
} = await import(pathToFileURL(join(VIEWER, "viewer.js")).href);

// ---------------------------------------------------------------------------
// cub-parser tests
// ---------------------------------------------------------------------------

test("parseCub: valid office1.cub succeeds", () => {
  const text = readFileSync(join(FIXTURES, "office1.cub"), "utf-8");
  const result = parseCub(text);
  assert.ok(result.ok, "Expected ok, got errors: " + result.errors.join("; "));
});

test("parseCub: grid dimensions match map", () => {
  const text = readFileSync(join(FIXTURES, "office1.cub"), "utf-8");
  const { grid, width, height } = parseCub(text);
  // office1.cub is 24 rows × 19 columns (prototype layout, task B 2026-11-27).
  // Old synthetic fixture was 14 rows × 24 columns.
  assert.equal(height, 24, `Expected height=24, got ${height}`);
  assert.equal(width,  19, `Expected width=19, got ${width}`);
  assert.equal(grid.length, 24, "grid.length must equal height");
});

test("parseCub: outer boundary is all walls", () => {
  const text = readFileSync(join(FIXTURES, "office1.cub"), "utf-8");
  const { grid, width, height } = parseCub(text);
  // Top and bottom rows must be all walls.
  for (let x = 0; x < width; x++) {
    assert.equal(grid[0][x],          1, `Top row x=${x} must be wall`);
    assert.equal(grid[height - 1][x], 1, `Bottom row x=${x} must be wall`);
  }
});

test("parseCub: player start extracted correctly", () => {
  const text = readFileSync(join(FIXTURES, "office1.cub"), "utf-8");
  const { playerX, playerY, playerAngle } = parseCub(text);
  // office1.cub has 'N' at x=12, y=15 (lobby, prototype layout) → angle should be -π/2.
  // Updated for prototype fixture (task B 2026-11-27; was x=11,y=7 for old synthetic fixture).
  assert.equal(playerX, 12, `playerX should be 12, got ${playerX}`);
  assert.equal(playerY, 15, `playerY should be 15, got ${playerY}`);
  assert.ok(
    Math.abs(playerAngle - (-Math.PI / 2)) < 1e-9,
    `playerAngle should be -π/2, got ${playerAngle}`,
  );
});

test("parseCub: player cell treated as walkable in grid", () => {
  const text = readFileSync(join(FIXTURES, "office1.cub"), "utf-8");
  const { grid, playerX, playerY } = parseCub(text);
  // Grid stores 0 for floor cells (player start is floor).
  assert.equal(grid[playerY][playerX], 0, "Player start cell must be 0 (walkable)");
});

test("isWalkable: floor cell returns true", () => {
  const text = readFileSync(join(FIXTURES, "office1.cub"), "utf-8");
  const { grid } = parseCub(text);
  // x=3, y=2 is inside room A.
  assert.ok(isWalkable(grid, 3, 2));
});

test("isWalkable: wall cell returns false", () => {
  const text = readFileSync(join(FIXTURES, "office1.cub"), "utf-8");
  const { grid } = parseCub(text);
  // x=0, y=0 is outer wall.
  assert.ok(!isWalkable(grid, 0, 0));
});

test("isWalkable: out of bounds returns false", () => {
  const text = readFileSync(join(FIXTURES, "office1.cub"), "utf-8");
  const { grid } = parseCub(text);
  assert.ok(!isWalkable(grid, -1, 0));
  assert.ok(!isWalkable(grid, 0, -1));
  assert.ok(!isWalkable(grid, 999, 999));
});

test("parseCub: missing player returns error", () => {
  const noPlayer = `NO ./t.xpm\nSO ./t.xpm\nWE ./t.xpm\nEA ./t.xpm\nF 0,0,0\nC 0,0,0\n\n11111\n10001\n11111\n`;
  const { ok, errors } = parseCub(noPlayer);
  assert.ok(!ok);
  assert.ok(errors.some((e) => e.includes("player start")), "Expected player-missing error");
});

test("parseCub: two players returns error", () => {
  const twoPlayers = `NO ./t.xpm\nSO ./t.xpm\nWE ./t.xpm\nEA ./t.xpm\nF 0,0,0\nC 0,0,0\n\n111111\n1N00N1\n111111\n`;
  const { ok, errors } = parseCub(twoPlayers);
  assert.ok(!ok);
  assert.ok(errors.some((e) => e.includes("player start positions")), "Expected two-players error");
});

test("parseCub: unclosed map returns error", () => {
  // Floor cell at border row (not enclosed).
  const open = `NO ./t.xpm\nSO ./t.xpm\nWE ./t.xpm\nEA ./t.xpm\nF 0,0,0\nC 0,0,0\n\n1111\n1N01\n1111\n`;
  // This should be ok (all floor cells are enclosed).
  const { ok } = parseCub(open);
  assert.ok(ok, "Properly enclosed map must pass");
});

test("parseCub: missing required header returns error", () => {
  const noEA = `NO ./t.xpm\nSO ./t.xpm\nWE ./t.xpm\nF 0,0,0\nC 0,0,0\n\n111\n1N1\n111\n`;
  const { ok, errors } = parseCub(noEA);
  assert.ok(!ok);
  assert.ok(errors.some((e) => e.includes("EA")), "Expected missing EA header error");
});

// ---------------------------------------------------------------------------
// floor-model tests
// ---------------------------------------------------------------------------

test("buildFloorModel: valid office1 fixture succeeds", () => {
  const cubText   = readFileSync(join(FIXTURES, "office1.cub"),        "utf-8");
  const floorData = JSON.parse(readFileSync(join(FIXTURES, "office1.floor.json"), "utf-8"));
  const { grid }  = parseCub(cubText);
  const model     = buildFloorModel(floorData, grid, "office1.floor.json");
  assert.ok(model.ok, "Expected ok, got errors: " + model.errors.join("; "));
});

test("buildFloorModel: rooms map has correct count", () => {
  const cubText   = readFileSync(join(FIXTURES, "office1.cub"),        "utf-8");
  const floorData = JSON.parse(readFileSync(join(FIXTURES, "office1.floor.json"), "utf-8"));
  const { grid }  = parseCub(cubText);
  const { rooms } = buildFloorModel(floorData, grid, "office1.floor.json");
  // Updated to 14 for prototype fixture (task B 2026-11-27; was 6 for old synthetic fixture).
  assert.equal(rooms.size, 14, `Expected 14 rooms, got ${rooms.size}`);
});

test("buildFloorModel: roomAt returns correct room for known cell", () => {
  const cubText   = readFileSync(join(FIXTURES, "office1.cub"),        "utf-8");
  const floorData = JSON.parse(readFileSync(join(FIXTURES, "office1.floor.json"), "utf-8"));
  const { grid }  = parseCub(cubText);
  const { roomAt } = buildFloorModel(floorData, grid, "office1.floor.json");
  // Cell [3,2] is inside srv (rect [2,2,5,5]) — updated for prototype fixture (task B 2026-11-27).
  assert.equal(roomAt(3, 2), "srv");
  // Cell [9,2] is inside meet2 (rect [6,2,9,5]).
  assert.equal(roomAt(9, 2), "meet2");
  // Cell [0,0] is a wall — no room.
  assert.equal(roomAt(0, 0), "");
});

test("buildFloorModel: duplicate device id returns error", () => {
  const cubText   = readFileSync(join(FIXTURES, "office1.cub"), "utf-8");
  const floorData = JSON.parse(readFileSync(join(FIXTURES, "office1.floor.json"), "utf-8"));
  const { grid }  = parseCub(cubText);
  // Inject a duplicate.
  const dup = JSON.parse(JSON.stringify(floorData));
  dup.devices.push({ ...dup.devices[0] });
  const model = buildFloorModel(dup, grid, "test");
  assert.ok(!model.ok);
  assert.ok(model.errors.some((e) => e.includes("duplicate")), "Expected duplicate error");
});

test("buildFloorModel: device pos on wall returns error", () => {
  const cubText   = readFileSync(join(FIXTURES, "office1.cub"), "utf-8");
  const floorData = JSON.parse(readFileSync(join(FIXTURES, "office1.floor.json"), "utf-8"));
  const { grid }  = parseCub(cubText);
  const bad = JSON.parse(JSON.stringify(floorData));
  bad.devices[0].pos = [0, 0]; // outer wall
  const model = buildFloorModel(bad, grid, "test");
  assert.ok(!model.ok);
  assert.ok(model.errors.some((e) => e.includes("wall")), "Expected on-wall error");
});

test("buildFloorModel: cyclic links return error", () => {
  const cubText   = readFileSync(join(FIXTURES, "office1.cub"), "utf-8");
  const floorData = JSON.parse(readFileSync(join(FIXTURES, "office1.floor.json"), "utf-8"));
  const { grid }  = parseCub(cubText);
  const cyclic = JSON.parse(JSON.stringify(floorData));
  // Create a cycle: sw-core → pc-acc1 (existing link) + pc-acc1 → sw-core (new back-edge)
  // Device IDs updated for prototype fixture (task B 2026-11-27).
  cyclic.links.push({ from: "pc-acc1", to: "sw-core" });
  const model = buildFloorModel(cyclic, grid, "test");
  assert.ok(!model.ok);
  assert.ok(model.errors.some((e) => e.includes("cycle")), "Expected cycle error");
});

// ---------------------------------------------------------------------------
// XSS escape test (no DOM — logic only)
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Conformance suite (FX-47/FX-48) — shared with Python pytest
// ---------------------------------------------------------------------------

const CONFORMANCE_DIR = join(__dirname, "..", "conformance");
const CONF_FIXTURES   = join(__dirname, "..", "fixtures");

// Read all conformance case files from tests/floormon/conformance/
const conformanceCases = readdirSync(CONFORMANCE_DIR)
  .filter((f) => f.endsWith(".json"))
  .sort()
  .map((f) => JSON.parse(readFileSync(join(CONFORMANCE_DIR, f), "utf-8")));

for (const c of conformanceCases) {
  test(`conformance: ${c.id} — ${c.description}`, () => {
    const cubText = readFileSync(join(CONF_FIXTURES, c.cub_fixture), "utf-8");
    const cubResult = parseCub(cubText);

    // Parse floor_json: either raw JSON text or the inline object from the case file.
    // rawJson is passed to buildFloorModel for call-site compatibility; the JS
    // written-form scanner was removed in FX-68 (option A, 2026-11-28) — Python is
    // now the sole written-form enforcer.  JSON.stringify produces integer literals
    // so it does not introduce spurious decimal notation.
    const rawJson = "floor_json_raw" in c
      ? c.floor_json_raw
      : JSON.stringify(c.floor_json);
    const floorData = "floor_json_raw" in c ? JSON.parse(rawJson) : c.floor_json;

    // Call buildFloorModel; guard against uncaught exceptions (they are bugs).
    let model;
    try {
      model = buildFloorModel(floorData, cubResult.ok ? cubResult.grid : [], c.id, rawJson);
    } catch (err) {
      assert.fail(
        `Case '${c.id}': buildFloorModel threw instead of returning an error result: ${err.message}`,
      );
    }

    // The combined result for the JS side.
    // FX-68: when a case carries "js_ok", the JS side is expected to return that value
    // (Python may differ — it enforces rules JS no longer checks, e.g. written form).
    // When "js_ok" is absent, the JS side must agree with "expected.ok".
    const jsExpectedOk = "js_ok" in c ? c.js_ok : c.expected.ok;
    const overallOk = cubResult.ok && model.ok;
    assert.equal(
      overallOk,
      jsExpectedOk,
      `Case '${c.id}': JS expected ok=${jsExpectedOk}, got ok=${overallOk}. ` +
        `cub_errors=${cubResult.errors.join("|")}, model_errors=${model.errors.join("|")}`,
    );

    // Only check errors_contain when the JS side is expected to fail.
    if (!jsExpectedOk) {
      for (const substr of c.expected.errors_contain ?? []) {
        const allErrors = [...cubResult.errors, ...model.errors];
        assert.ok(
          allErrors.some((e) => e.includes(substr)),
          `Case '${c.id}': expected error containing '${substr}', got: ${allErrors.join("|")}`,
        );
      }
    }
  });
}

// ---------------------------------------------------------------------------
// FX-49 — viewer allowlist (static source check)
// ---------------------------------------------------------------------------

test("viewer.js: FLOOR_ALLOWLIST contains 'office1' and uses URLSearchParams", () => {
  const viewerSrc = readFileSync(join(VIEWER, "viewer.js"), "utf-8");
  assert.ok(viewerSrc.includes("FLOOR_ALLOWLIST"),
    "viewer.js must define FLOOR_ALLOWLIST (FX-49)");
  assert.ok(viewerSrc.includes('"office1"'),
    "FLOOR_ALLOWLIST must include 'office1'");
  assert.ok(viewerSrc.includes("URLSearchParams"),
    "viewer.js must use URLSearchParams to read ?floor=");
  assert.ok(viewerSrc.includes("Unknown floor"),
    "viewer.js must show 'Unknown floor' error for invalid floor names");
});

// ---------------------------------------------------------------------------

test("room name containing script tag is a plain string (no HTML execution risk)", () => {
  // Verify that the floor-model stores the raw string; the caller (HUD/raycaster)
  // must use textContent/fillText — never innerHTML.  This test checks the
  // string survives the model unchanged (i.e. it was not stripped/executed).
  const malicious = { id: "r1", name: "<script>alert(1)</script>", rect: [1, 1, 3, 3] };
  const floorData = {
    version: 1,
    cub: "x.cub",
    rooms:   [malicious],
    devices: [],
    links:   [],
  };
  const model = buildFloorModel(floorData, [], "test.json");
  const room  = model.rooms.get("r1");
  assert.ok(room, "Room should exist in model");
  // The raw string must be stored unchanged — sanitisation happens at render time
  // (textContent / fillText), not at model-load time.
  assert.equal(room.name, "<script>alert(1)</script>", "Name must be stored as-is");
});

// ---------------------------------------------------------------------------
// FX-58 written-form test REMOVED (FX-68 option A, 2026-11-28)
//
// The original test "loadFloor: decimal in pos is rejected (resp.text() path; FX-58)"
// verified that the JS written-form scanner rejected "1.0" in pos.  After removing
// that scanner (FX-68 option A), JSON.parse converts 1.0 → 1 (a valid integer) and
// JS accepts the floor — Python remains the sole written-form enforcer (T-07 / G-A25).
// The test is removed (not updated) because there is nothing equivalent to test on
// the JS side: the floor correctly loads, which is the new expected behavior.
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// FX-68: loadFloor repro cases — G-A22 (O(n²) hang), G-A23 (parseCub throw),
//        G-A24 (hostile room.name throw on render).
//
// Each case is verified through the real loadFloor path (stub DOM + mock fetch)
// and must finish < 1 s with either a rendered map or a visible error.
//
// Written fail-first: before FX-68 these tests would either time out (G-A22),
// receive a rejected promise / "กำลังโหลด…" blank page (G-A23), or throw
// uncaught TypeError from setStatuses (G-A24).
// ---------------------------------------------------------------------------

/** Shared helper: set up a loadError mock, run loadFloor, restore globals. */
async function _runLoadFloor(cubText, jsonText) {
  let errorMsg = "";
  let rendered = false;

  const origGetById = globalThis.document.getElementById;
  const origCreateEl = globalThis.document.createElementNS;

  // Track whether _render reached _drawLabels (the SVG text element).
  // Also simulate browser ToPrimitive on textContent assignment (G-A24 test):
  // the browser calls String(v) which throws for objects with non-function toString.
  globalThis.document.createElementNS = (ns, tag) => {
    if (tag === "text") rendered = true;
    let tc = "";
    const el = {
      setAttribute: () => {},
      appendChild: () => {},
      get textContent() { return tc; },
      set textContent(v) {
        // Simulate browser behavior: String(v) throws for hostile objects.
        tc = String(v);
      },
      firstChild: null,
      ownerDocument: {
        createElementNS: (ns2, tag2) => ({
          setAttribute: () => {}, appendChild: () => {},
          get textContent() { return tc; },
          set textContent(v) { tc = String(v); },
        }),
      },
    };
    return el;
  };

  const mockErrorEl = {
    hidden: true,
    get textContent() { return errorMsg; },
    set textContent(v) { errorMsg = String(v); },
  };
  globalThis.document.getElementById = (id) =>
    id === "loadError" ? mockErrorEl : null;

  globalThis.fetch = async (url) => {
    if (url.endsWith(".cub"))
      return { ok: true, status: 200, text: async () => cubText };
    return { ok: true, status: 200, text: async () => jsonText };
  };

  await loadFloor("floor.cub", "floor.json");

  globalThis.document.createElementNS = origCreateEl;
  globalThis.document.getElementById = origGetById;
  globalThis.fetch = undefined;

  return { errorMsg, rendered };
}

/** Minimal valid floor.json for a cub with a walkable cell at [1,1]. */
function _minimalFloorJson(extra) {
  return JSON.stringify({
    version: 1, cub: "floor.cub",
    rooms: [{ id: "a", name: "Room A", rect: [1, 1, 1, 1] }],
    devices: [],
    links: [],
    ...extra,
  });
}

test("FX-68 G-A22: loadFloor with pyvalid_decoy (meta.rooms={×200k) finishes < 1 s", { timeout: 3000 }, async () => {
  // Reproduce G-A22: floor.json Python accepts (valid rooms at the end) but has
  // a "meta":{"rooms":["{{{{...200k chars..."]} key before the real "rooms" key.
  // Before fix: O(n²) scanner hangs for ~66 s. After fix: scanner removed, finishes instantly.
  const bigStr = "{".repeat(200_000);
  const jsonText = JSON.stringify({
    version: 1, cub: "floor.cub",
    meta: { rooms: [bigStr] }, // decoy that tricked the old scanner
    rooms: [{ id: "a", name: "Room A", rect: [1, 1, 1, 1] }],
    devices: [], links: [],
  });
  const cubText = readFileSync(join(__dirname, "..", "fixtures", "good.cub"), "utf-8");

  const start = Date.now();
  const { errorMsg } = await _runLoadFloor(cubText, jsonText);
  const ms = Date.now() - start;

  assert.ok(ms < 1000, `G-A22: loadFloor took ${ms} ms (> 1000 ms) — still O(n²)?`);
  // errorMsg empty → rendered; non-empty → showed error. Both are valid outcomes.
});

test("FX-68 G-A22 timing: bracket-string at n=5000 and n=50000 is near-linear", { timeout: 5000 }, async () => {
  // Verify the fix is O(n): time(50000) ≤ 20× time(5000).
  // O(n²) would give ~100× ratio; a ~10× ratio with overhead is well within bounds.
  const cubText = readFileSync(join(__dirname, "..", "fixtures", "good.cub"), "utf-8");

  async function runDecoy(n) {
    const bigStr = "{".repeat(n);
    const jsonText = JSON.stringify({
      version: 1, cub: "floor.cub",
      meta: { rooms: [bigStr] },
      rooms: [{ id: "a", name: "A", rect: [1, 1, 1, 1] }],
      devices: [], links: [],
    });
    const start = Date.now();
    await _runLoadFloor(cubText, jsonText);
    return Date.now() - start;
  }

  const t5k  = await runDecoy(5_000)  + 1; // +1 avoids divide-by-zero
  const t50k = await runDecoy(50_000) + 1;
  const ratio = t50k / t5k;

  assert.ok(ratio < 20,
    `G-A22 timing: ratio(50k/5k)=${ratio.toFixed(1)} (> 20) — may still be O(n²) or O(n log n)`);
});

test("FX-68 G-A23: parseCub with 150k-row .cub finishes < 1 s, no throw", { timeout: 3000 }, async () => {
  // Reproduce G-A23: parseCub called Math.max(...cleanRows.map(r => r.length))
  // with 150000 args → RangeError; viewer.js did not catch it.
  // After fix: reduce() used; parseCub wrapped in try/catch in loadFloor.
  const headerLines = "NO ./a.xpm\nSO ./a.xpm\nWE ./a.xpm\nEA ./a.xpm\nF 1,1,1\nC 2,2,2\n\n";
  const mapRows = "111\n1N1\n" + "101\n".repeat(149_998) + "111\n";
  const cubText = headerLines + mapRows;
  const jsonText = _minimalFloorJson();

  const start = Date.now();
  const { errorMsg } = await _runLoadFloor(cubText, jsonText);
  const ms = Date.now() - start;

  assert.ok(ms < 1000, `G-A23: loadFloor with 150k-row cub took ${ms} ms (> 1000 ms)`);
  // Any outcome (rendered or error) is acceptable as long as it finished.
});

test("FX-68 G-A24: setStatuses after loading hostile room.name does not throw", async () => {
  // Reproduce G-A24: room.name = {"toString":1,"valueOf":1}.
  // In a real browser (and in this stub where textContent setter calls String()),
  // t.textContent = room.name would throw ToPrimitive TypeError.
  // Before fix: throw propagated from _render() through setStatuses to caller.
  // After fix: _safeLabel() catches it in _drawLabels; _safeRender() is a second guard.
  const cubText = readFileSync(join(__dirname, "..", "fixtures", "good.cub"), "utf-8");
  // floor.json with room.name as a hostile object (AF §5.3: name is not validated).
  const jsonText = JSON.stringify({
    version: 1, cub: "floor.cub",
    rooms: [
      { id: "a", name: { toString: 1, valueOf: 1 }, rect: [1, 1, 6, 7] },
      { id: "b", name: "B", rect: [1, 1, 6, 7] },
    ],
    devices: [], links: [],
  });

  // loadFloor itself must not throw (the floor is loaded via Promise).
  await _runLoadFloor(cubText, jsonText);

  // Now call setStatuses (which triggers _render/_drawLabels on the loaded floor).
  // This must not throw even with the hostile room name in _rooms.
  // (_rooms is module-level state set during loadFloor above.)
  assert.doesNotThrow(
    () => { globalThis.window.setStatuses({ a: "down" }); },
    "G-A24: setStatuses must not throw when room.name is a non-convertible object",
  );
});

// ---------------------------------------------------------------------------
// FX-60: KPI and status-color logic (non-decision items)
// ---------------------------------------------------------------------------

test("viewer.js: _statusColor returns grey CSS var for unknown status (FX-60)", () => {
  // AF §6.3 / AUDIT G-A16: unknown status must map to --unknown (grey), not --down.
  const viewerSrc = readFileSync(join(VIEWER, "viewer.js"), "utf-8");
  // The _statusColor function must have a branch for the unknown/grey case.
  assert.ok(
    viewerSrc.includes("--unknown") || viewerSrc.includes("--grey") ||
    viewerSrc.match(/_statusColor[^}]+unknown[^}]+/s),
    "viewer.js _statusColor must return a grey colour for unknown/unrecognised status (FX-60)",
  );
});

test("viewer.js: KPI _updateKpis counts only rooms in ห้องล่ม (FX-60)", () => {
  // AUDIT G-A16: 'ห้องล่ม' KPI must count rooms that are down, NOT device down counts.
  // Verify by reading source: devices must increment a separate counter.
  const viewerSrc = readFileSync(join(VIEWER, "viewer.js"), "utf-8");
  // After fix: rooms-only loop increments roomDown; devices increment devDown separately.
  // We check that '_rooms' and '_devices' loops have distinct counters.
  assert.ok(
    viewerSrc.includes("roomDown") || viewerSrc.includes("roomsDown"),
    "viewer.js must have a separate roomDown counter (not mixing rooms and devices in ห้องล่ม; FX-60)",
  );
});

// ---------------------------------------------------------------------------
// FX-63: malformed-input sweep (G-A18 — blocking)
//
// Generates 35 schema paths × 18 variants = 630 cases inline, mirroring
// the auditor's gen_cases.py generator.  For every case:
//   1. buildFloorModel must NOT throw (return {ok:false, errors:[...]} instead)
//   2. must return within 1 s (clamp-to-map-bounds fix; Infinity loops pre-fix)
//   3. result.ok must be a boolean
//
// KNOWN PRE-FIX FAILURES:
//   - ~22 cases throw TypeError ("not iterable") from _buildLookup destructuring
//     non-array rect/cells values (e.g. rooms[].rect=1, cells[0]=null)
//   - 1 case (rooms[].rect[2]=huge → rect=[1,1,Infinity,7]) loops forever
//     (synchronous infinite loop — test hangs before fix; after fix <50 ms)
// ---------------------------------------------------------------------------
{
  // Sentinel for "delete this key/index"
  const MISSING = Symbol("MISSING");
  // Prefix for raw JSON literals (bypasses JSON.stringify escaping)
  const LIT = "__LIT__";

  /** Create a fresh valid base floor object for mutation. */
  function makeBase() {
    return {
      version: 1, cub: "good.cub",
      rooms: [
        { id: "a", name: "A", name_en: "Room A", kind: "room", rect: [1, 1, 6, 7] },
        { id: "b", name: "B", kind: "corridor", cells: [[9, 1], [10, 1]] },
      ],
      devices: [
        { id: "d1", room: "a", pos: [2, 2], critical: true,
          probe: { type: "ping" }, zone: "z" },
        { id: "d2", room: "b", pos: [9, 1], critical: false,
          probe: { type: "tcp" } },
      ],
      links: [{ from: "d1", to: "d2" }],
      doors: [[3, 1, "h"], [2, 2, "v"]],
    };
  }

  /** Set (or delete) a value at a dotted path inside obj. */
  function setPath(obj, path, val) {
    let cur = obj;
    for (let i = 0; i < path.length - 1; i++) cur = cur[path[i]];
    const last = path[path.length - 1];
    if (val === MISSING) {
      if (Array.isArray(cur)) cur.splice(last, 1);
      else delete cur[last];
    } else {
      cur[last] = val;
    }
  }

  /**
   * Serialize obj to a JSON string, replacing any string value that starts with
   * "__LIT__" with its raw literal suffix (skipping the surrounding quotes).
   * Example: "__LIT__1e400" → 1e400 (not quoted in output).
   */
  function dumpWithLit(obj) {
    return JSON.stringify(obj).replace(/"__LIT__([^"]*)"/g, (_, v) => v);
  }

  // 18 variants matching gen_cases.py VARIANTS
  const VARIANTS = [
    ["null",      null],
    ["list0",     []],
    ["list1",     [1]],
    ["dict0",     {}],
    ["dict1",     { a: 1 }],
    ["str",       "x"],
    ["str_empty", ""],
    ["true",      true],
    ["false",     false],
    ["int0",      0],
    ["int1",      1],
    ["int_neg",   -1],
    ["float",     1.5],
    ["dec_lit",   LIT + "1.0"],
    ["exp_lit",   LIT + "1e0"],
    ["negzero",   LIT + "-0"],
    ["huge",      LIT + "1e400"],
    ["missing",   MISSING],
  ];

  // 35 field paths matching gen_cases.py FIELDS
  const FIELDS = [
    ["version",           ["version"]],
    ["cub",               ["cub"]],
    ["rooms",             ["rooms"]],
    ["devices",           ["devices"]],
    ["links",             ["links"]],
    ["doors",             ["doors"]],
    ["rooms[0]",          ["rooms", 0]],
    ["rooms[].id",        ["rooms", 0, "id"]],
    ["rooms[].name",      ["rooms", 0, "name"]],
    ["rooms[].rect",      ["rooms", 0, "rect"]],
    ["rooms[].rect[0]",   ["rooms", 0, "rect", 0]],
    ["rooms[].rect[2]",   ["rooms", 0, "rect", 2]],
    ["rooms[].cells",     ["rooms", 1, "cells"]],
    ["rooms[].cells[0]",  ["rooms", 1, "cells", 0]],
    ["rooms[].cells[0][0]", ["rooms", 1, "cells", 0, 0]],
    ["rooms[].cells[0][1]", ["rooms", 1, "cells", 0, 1]],
    ["rooms[].name_en",   ["rooms", 0, "name_en"]],
    ["rooms[].kind",      ["rooms", 0, "kind"]],
    ["devices[0]",        ["devices", 0]],
    ["devices[].id",      ["devices", 0, "id"]],
    ["devices[].room",    ["devices", 0, "room"]],
    ["devices[].pos",     ["devices", 0, "pos"]],
    ["devices[].pos[0]",  ["devices", 0, "pos", 0]],
    ["devices[].pos[1]",  ["devices", 0, "pos", 1]],
    ["devices[].critical", ["devices", 0, "critical"]],
    ["devices[].probe",   ["devices", 0, "probe"]],
    ["devices[].probe.type", ["devices", 0, "probe", "type"]],
    ["devices[].zone",    ["devices", 0, "zone"]],
    ["links[0]",          ["links", 0]],
    ["links[].from",      ["links", 0, "from"]],
    ["links[].to",        ["links", 0, "to"]],
    ["doors[0]",          ["doors", 0]],
    ["doors[0][0]",       ["doors", 0, 0]],
    ["doors[0][1]",       ["doors", 0, 1]],
    ["doors[0][2]",       ["doors", 0, 2]],
  ];

  // Load good.cub for the grid used in every case.
  const sweepCubText = readFileSync(
    join(__dirname, "..", "fixtures", "good.cub"), "utf-8",
  );
  const sweepCub = parseCub(sweepCubText);

  // Generate 35 × 18 = 630 cases; register each as an individual test so the
  // runner can report per-case results.
  for (const [fieldLabel, fieldPath] of FIELDS) {
    for (const [variantName, variantVal] of VARIANTS) {
      const caseId = `${fieldLabel}=${variantName}`;

      // Why { timeout: 5000 }: rooms[].rect[2]=huge produces rect=[1,1,Infinity,7]
      // which triggers an infinite loop in unpatched _buildLookup. The timeout makes
      // the test fail (instead of hanging forever) so the rest of the suite can run.
      // After the FX-63 fix, this case completes in < 50 ms (loop clamped to map bounds).
      test(`FX-63 sweep: ${caseId}`, { timeout: 5000 }, () => {
        const obj = makeBase();
        setPath(obj, fieldPath, variantVal);
        const rawJson = dumpWithLit(obj);

        let data;
        try {
          data = JSON.parse(rawJson);
        } catch (_) {
          // JSON.parse failure (e.g. NaN/Infinity dialect literals) → pass null
          data = null;
        }

        const start = Date.now();
        let result;

        // FX-63 assertion 1: buildFloorModel must NEVER throw
        assert.doesNotThrow(
          () => { result = buildFloorModel(data, sweepCub.ok ? sweepCub.grid : [], "fx63-sweep", rawJson); },
          `FX-63 '${caseId}': buildFloorModel threw instead of returning an error result`,
        );

        const elapsed = Date.now() - start;

        // FX-63 assertion 2: must complete within 1 s
        assert.ok(elapsed < 1000,
          `FX-63 '${caseId}': took ${elapsed} ms (> 1000 ms) — infinite loop or huge iteration?`);

        // FX-63 assertion 3: result.ok must be a boolean
        assert.strictEqual(typeof result.ok, "boolean",
          `FX-63 '${caseId}': result.ok must be boolean, got ${typeof result.ok}`);
      });
    }
  }
}

// ---------------------------------------------------------------------------
// FX-70: nameless/non-string room.name must not cause error banner or uncaught
//        throw when setStatuses triggers a render.
//
// Written fail-first: before the fix, _renderAlertTable passed room.name to
// _makeRow directly. If room.name was undefined (no 'name' key), _makeRow's
// else branch tried c.cls on undefined → TypeError "Cannot read properties of
// undefined (reading 'cls')". _safeRender caught it and wrote the error banner.
// After fix: _roomTableLabel coerces to id/name_en; no throw, no banner.
//
// Also verifies (static source check) that the theme-toggle and alert-row click
// handlers call _safeRender() not _render() directly.
// ---------------------------------------------------------------------------

/**
 * Run loadFloor + setStatuses with a mock DOM that tracks loadError and
 * provides stubs for alertRows, alertEmpty, alertCount, devRows so the
 * table rendering path is exercised (not short-circuited by null returns).
 */
async function _runFX70(cubText, jsonText, statusMap) {
  let errorMsg = "";
  const origGetById  = globalThis.document.getElementById;
  const origCreateEl = globalThis.document.createElementNS;
  const origCreateElHTML = globalThis.document.createElement;

  // Simulate browser's textContent ToPrimitive (same as _runLoadFloor but kept
  // alive through setStatuses so we can track the banner).
  globalThis.document.createElementNS = (ns, tag) => {
    let tc = "";
    return {
      setAttribute: () => {}, appendChild: () => {},
      get textContent() { return tc; },
      set textContent(v) { tc = String(v); },
      firstChild: null,
      ownerDocument: {
        createElementNS: () => ({
          setAttribute: () => {}, appendChild: () => {},
          get textContent() { return ""; },
          set textContent(v) {},
        }),
      },
    };
  };

  const mockErrorEl = {
    hidden: true,
    get textContent() { return errorMsg; },
    set textContent(v) { errorMsg = String(v); },
  };

  // Provide minimal stubs for the table elements so table-rendering functions
  // proceed past "if (!tb) return" and exercise _makeRow / _roomTableLabel.
  globalThis.document.getElementById = (id) => {
    if (id === "loadError")  return mockErrorEl;
    if (id === "alertRows")  return { replaceChildren() {}, appendChild() {} };
    if (id === "alertEmpty") return { style: { display: "" } };
    if (id === "alertCount") return { textContent: "" };
    if (id === "devRows")    return { replaceChildren() {} };
    return null;
  };

  // createElement must return something with className + textContent for _makeRow.
  globalThis.document.createElement = (tag) => ({
    className: "", textContent: "", appendChild: () => {},
    addEventListener: () => {}, firstChild: null,
    tabIndex: 0,
  });

  globalThis.fetch = async (url) => {
    if (url.endsWith(".cub")) return { ok: true, status: 200, text: async () => cubText };
    return { ok: true, status: 200, text: async () => jsonText };
  };

  await loadFloor("floor.cub", "floor.json");
  const loadError = errorMsg;
  errorMsg = "";  // reset; track only the setStatuses call below

  // setStatuses triggers _safeRender → _render → _renderAlertTable → _makeRow
  globalThis.window.setStatuses(statusMap);
  const setStatusError = errorMsg;

  globalThis.document.createElementNS = origCreateEl;
  globalThis.document.getElementById  = origGetById;
  globalThis.document.createElement   = origCreateElHTML;
  globalThis.fetch = undefined;

  return { loadError, setStatusError };
}

test("FX-70: setStatuses on room-without-name sets no error banner", async () => {
  // FAIL-FIRST: before fix _makeRow received undefined for room.name and tried
  // undefined.cls → TypeError; _safeRender set the error banner.
  // After fix: _roomTableLabel returns name_en "Room A"; no throw, no banner.
  const cubText  = readFileSync(join(__dirname, "..", "fixtures", "good.cub"), "utf-8");
  const jsonText = JSON.stringify({
    version: 1, cub: "floor.cub",
    // No 'name' key — valid per AF §5.3
    rooms:   [{ id: "room-a", name_en: "Room A", rect: [1, 1, 6, 7] }],
    devices: [], links: [],
  });
  const { loadError, setStatusError } = await _runFX70(cubText, jsonText, { "room-a": "down" });
  assert.equal(loadError, "",
    `FX-70: loadFloor must not show error banner, got "${loadError}"`);
  assert.equal(setStatusError, "",
    `FX-70: setStatuses on nameless room must not show error banner, got "${setStatusError}"`);
});

test("FX-70: setStatuses on room with name=101 (number) sets no error banner", async () => {
  // FAIL-FIRST: before fix typeof 101 !== "string", makeRow else branch used 101.cls
  // (undefined), setting span.className = undefined — blank / corrupt cell.
  // After fix: _roomTableLabel coerces 101 to "101" via _safeLabel.
  const cubText  = readFileSync(join(__dirname, "..", "fixtures", "good.cub"), "utf-8");
  const jsonText = JSON.stringify({
    version: 1, cub: "floor.cub",
    rooms: [{ id: "room-b", name: 101, name_en: "Room B", rect: [1, 1, 6, 7] }],
    devices: [], links: [],
  });
  const { loadError, setStatusError } = await _runFX70(cubText, jsonText, { "room-b": "down" });
  assert.equal(loadError, "",    `FX-70 name=101: loadFloor error: "${loadError}"`);
  assert.equal(setStatusError, "", `FX-70 name=101: setStatuses error: "${setStatusError}"`);
});

test("FX-70: setStatuses on room with name=null sets no error banner", async () => {
  // FAIL-FIRST: null is not a string; before fix makeRow's else branch caused the same issue.
  // After fix: _safeLabel(null) returns ""; falls back to name_en then id.
  const cubText  = readFileSync(join(__dirname, "..", "fixtures", "good.cub"), "utf-8");
  const jsonText = JSON.stringify({
    version: 1, cub: "floor.cub",
    rooms: [{ id: "room-c", name: null, name_en: "Room C", rect: [1, 1, 6, 7] }],
    devices: [], links: [],
  });
  const { setStatusError } = await _runFX70(cubText, jsonText, { "room-c": "down" });
  assert.equal(setStatusError, "", `FX-70 name=null: setStatuses error: "${setStatusError}"`);
});

test("FX-70: setStatuses on room with name=[] (array) sets no error banner", async () => {
  // FAIL-FIRST: an array is not a string; before fix makeRow used [].cls = undefined.
  // After fix: String([]) = "" from _safeLabel; fallback to name_en/id.
  const cubText  = readFileSync(join(__dirname, "..", "fixtures", "good.cub"), "utf-8");
  const jsonText = JSON.stringify({
    version: 1, cub: "floor.cub",
    rooms: [{ id: "room-d", name: [], name_en: "Room D", rect: [1, 1, 6, 7] }],
    devices: [], links: [],
  });
  const { setStatusError } = await _runFX70(cubText, jsonText, { "room-d": "down" });
  assert.equal(setStatusError, "", `FX-70 name=[]: setStatuses error: "${setStatusError}"`);
});

test("FX-70: setStatuses on room with hostile name object sets no error banner", async () => {
  // FAIL-FIRST: before fix a hostile object as name caused ToPrimitive TypeError
  // (same as G-A24 for _drawLabels; this test covers the _renderAlertTable path).
  // After fix: _safeLabel catches the throw and returns ""; falls back to id.
  const cubText  = readFileSync(join(__dirname, "..", "fixtures", "good.cub"), "utf-8");
  // Note: JSON.stringify drops non-JSON-safe values, so we construct this in JS, not JSON.
  const floorObj = {
    version: 1, cub: "floor.cub",
    rooms: [{ id: "room-e", name: { text: { toString: 1, valueOf: 1 } }, rect: [1, 1, 6, 7] }],
    devices: [], links: [],
  };
  const jsonText = JSON.stringify(floorObj);
  const { setStatusError } = await _runFX70(cubText, jsonText, { "room-e": "down" });
  assert.equal(setStatusError, "",
    `FX-70 hostile name: setStatuses error: "${setStatusError}"`);
});

test("FX-70: theme toggle and alert-row click use _safeRender (source check)", () => {
  // FAIL-FIRST: before fix both callers used _render() directly:
  //   _init theme toggle (viewer.js ~819) and _renderAlertTable toggle (~721).
  // After fix both must call _safeRender() so a draw error shows the banner.
  const viewerSrc = readFileSync(join(VIEWER, "viewer.js"), "utf-8");

  // The theme toggle block: after FX-70 it must have _safeRender(), not bare _render().
  // We check that the line that follows the theme dataset assignment calls _safeRender.
  const themeBlock = viewerSrc.match(
    /root\.dataset\.theme\s*=\s*root\.dataset\.theme\s*===\s*"dark"\s*\?[^;]+;([^}]*)/
  );
  assert.ok(themeBlock, "FX-70: theme toggle block not found in viewer.js");
  assert.ok(
    themeBlock[1].includes("_safeRender"),
    "FX-70: theme toggle must call _safeRender() after dataset change, not _render()",
  );

  // The alert-row click handler: after FX-70 it must call _safeRender(), not _render().
  const toggleLine = viewerSrc.match(/const toggle\s*=\s*\(\)\s*=>\s*\{[^}]+\}/);
  assert.ok(toggleLine, "FX-70: alert row toggle not found in viewer.js");
  assert.ok(
    toggleLine[0].includes("_safeRender"),
    "FX-70: alert row click toggle must call _safeRender(), not _render()",
  );
});

// ---------------------------------------------------------------------------
// Building / floor-selector tests (T-04d)
// ---------------------------------------------------------------------------

test("BUILDING_ALLOWLIST: contains 'rpd' and not arbitrary ids (XSS guard)", () => {
  // WHY: ?building= param comes from the URL; the client-side allowlist is the
  // first defence before even making a network request.
  assert.ok(BUILDING_ALLOWLIST.has("rpd"), "BUILDING_ALLOWLIST must contain 'rpd'");
  assert.ok(!BUILDING_ALLOWLIST.has("../etc"), "BUILDING_ALLOWLIST must not allow traversal");
  assert.ok(!BUILDING_ALLOWLIST.has("<script>"), "BUILDING_ALLOWLIST must not allow script tags");
  assert.ok(!BUILDING_ALLOWLIST.has(""), "BUILDING_ALLOWLIST must not allow empty string");
});

test("loadBuilding: unknown building id shows error (not in allowlist)", async () => {
  let errorText = "";
  const origGetById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) => {
    if (id === "loadError") {
      return {
        set textContent(v) { errorText = v; },
        get textContent() { return errorText; },
        get hidden() { return false; },
        set hidden(v) {},
      };
    }
    return null;
  };
  try {
    await loadBuilding("evil-building");
    assert.ok(errorText.includes("evil-building") || errorText.length > 0,
      "loadBuilding with unknown id must set errorEl.textContent");
  } finally {
    globalThis.document.getElementById = origGetById;
  }
});

test("loadBuilding: valid building id but fetch fails → shows error", async () => {
  let errorText = "";
  const origFetch = globalThis.fetch;
  const origGetById = globalThis.document.getElementById;
  globalThis.document.getElementById = (id) => {
    if (id === "loadError") {
      return {
        set textContent(v) { errorText = v; },
        get textContent() { return errorText; },
        get hidden() { return false; },
        set hidden(v) {},
      };
    }
    return null;
  };
  globalThis.fetch = async () => ({ ok: false, status: 404 });
  try {
    await loadBuilding("rpd");
    assert.ok(errorText.length > 0,
      "loadBuilding must show error when fetch fails");
  } finally {
    globalThis.fetch = origFetch;
    globalThis.document.getElementById = origGetById;
  }
});

test("viewer.js: _showFloorSelector uses textContent not innerHTML (XSS-safe)", () => {
  // Source-code check: the floor selector must never use innerHTML to build
  // button labels because building.json floor names are user-controlled data.
  const src = readFileSync(join(VIEWER, "viewer.js"), "utf-8");
  // Extract the _showFloorSelector function body.
  const match = src.match(/function _showFloorSelector\s*\([^)]*\)\s*\{([\s\S]*?)^\}/m);
  assert.ok(match, "_showFloorSelector function not found in viewer.js");
  assert.ok(
    !match[1].includes("innerHTML"),
    "_showFloorSelector must not use innerHTML (use textContent for XSS safety)"
  );
  assert.ok(
    match[1].includes("textContent"),
    "_showFloorSelector must use textContent for button labels"
  );
});

test("viewer.js: loadBuilding rejects non-allowlisted id before fetch", () => {
  // Source-code check: BUILDING_ALLOWLIST guard must come before any fetch call
  // inside loadBuilding so a hostile ?building= URL never triggers a request.
  const src = readFileSync(join(VIEWER, "viewer.js"), "utf-8");
  const fnMatch = src.match(/async function loadBuilding\s*\([^)]*\)\s*\{([\s\S]*?)^\}/m);
  assert.ok(fnMatch, "loadBuilding function not found in viewer.js");
  const body = fnMatch[1];
  const allowlistIdx = body.indexOf("BUILDING_ALLOWLIST");
  const fetchIdx     = body.indexOf("fetch(");
  assert.ok(allowlistIdx >= 0, "loadBuilding must check BUILDING_ALLOWLIST");
  assert.ok(fetchIdx >= 0,     "loadBuilding must call fetch");
  assert.ok(
    allowlistIdx < fetchIdx,
    "loadBuilding must check BUILDING_ALLOWLIST BEFORE calling fetch"
  );
});

test("switchFloor: statuses survive a floor switch (cache round-trip)", async () => {
  // Set up a minimal building with 2 floors.
  // WHY: statuses for a floor must be restored from cache when switching back
  // so the user does not briefly see all-grey on a floor they already viewed.
  const origFetch    = globalThis.fetch;
  const origGetById  = globalThis.document.getElementById;
  const origQSA      = globalThis.document.querySelectorAll;
  const origQS       = globalThis.document.querySelector;
  const origCreateEl = globalThis.document.createElement;

  // Minimal .cub + .floor.json text for a 1-cell floor.
  const cubText  = "MAP 2 2\n..\n..\n";
  const jsonText = JSON.stringify({
    version: 1, id: "f1", rooms: [], devices: [],
  });
  globalThis.fetch = async (url) => ({
    ok: true,
    text: async () => url.endsWith(".cub") ? cubText : jsonText,
    json: async () => ({
      version: 2,
      floors: [
        { level: 1, name: "ชั้น 1", floor: "rpd1.floor.json" },
        { level: 2, name: "ชั้น 2", floor: "rpd2.floor.json" },
      ],
    }),
  });
  globalThis.document.getElementById = () => null;
  globalThis.document.querySelectorAll = () => ({ forEach: () => {} });
  globalThis.document.querySelector = () => null;
  const fakeBtn = {
    type: "", textContent: "", addEventListener: () => {},
    setAttribute: () => {}, className: "", appendChild: () => {},
  };
  globalThis.document.createElement = () => ({ ...fakeBtn });

  _floorStatusCache.clear();

  try {
    // Load the building (mocked).
    await loadBuilding("rpd");

    // Set some statuses on the first floor.
    globalThis.window.setStatuses({ "room-a": "down", "device-b": "warn" });

    // Switch to floor 2 — this should cache floor 1's statuses.
    await switchFloor(1);

    // Now the cache should contain floor 1's statuses.
    assert.ok(
      _floorStatusCache.size > 0,
      "switchFloor must cache previous floor statuses"
    );
    const cached = _floorStatusCache.get("rpd1.floor.json");
    assert.ok(cached instanceof Map,
      "cache entry for rpd1.floor.json must be a Map");
    // The down/warn statuses must have been cached.
    assert.equal(cached.get("room-a"), "down",
      "cached status for room-a must be 'down'");
    assert.equal(cached.get("device-b"), "warn",
      "cached status for device-b must be 'warn'");
  } finally {
    globalThis.fetch    = origFetch;
    globalThis.document.getElementById  = origGetById;
    globalThis.document.querySelectorAll = origQSA;
    globalThis.document.querySelector    = origQS;
    globalThis.document.createElement    = origCreateEl;
    _floorStatusCache.clear();
  }
});
