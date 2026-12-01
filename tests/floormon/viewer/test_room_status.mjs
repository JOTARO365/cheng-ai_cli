/**
 * tests/floormon/viewer/test_room_status.mjs
 * -------------------------------------------
 * Tests for Architecture §5.1: room status = worst status of critical devices.
 *
 * Bug reproduced by this file (fix in viewer.js setStatuses):
 *   setStatuses({"sw-core": "down"}) where sw-core is critical in room "supply"
 *   must set _statuses.get("supply") = "down".  Before the fix it stays "unknown".
 *
 * Run:
 *   node --test tests/floormon/viewer/test_room_status.mjs
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath, pathToFileURL } from "node:url";
import { join, dirname } from "node:path";

const __dirname = dirname(fileURLToPath(import.meta.url));
const VIEWER_DIR = join(__dirname, "..", "..", "..", "floormon", "viewer");

// ---------------------------------------------------------------------------
// Minimal DOM stubs — viewer.js uses DOM only inside function bodies guarded
// by null-checks (SVG, getElementById).  Setting readyState="loading" defers
// _init() so no DOM operation runs at module load time.
// ---------------------------------------------------------------------------

function setupGlobals() {
  globalThis.window = globalThis;
  globalThis.document = {
    readyState: "loading",   // WHY: prevents _init() running at import time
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

// Import viewer.js AFTER stubs are in place.
const { setStatuses, _statuses, _devices } =
  await import(pathToFileURL(join(VIEWER_DIR, "viewer.js")).href);

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/** Clear shared state between tests. */
function resetState() {
  _statuses.clear();
  _devices.clear();
}

function addDevice(id, roomId, critical) {
  _devices.set(id, { id, room: roomId, critical: !!critical });
}

// ---------------------------------------------------------------------------
// Tests — FAIL before fix, PASS after
// ---------------------------------------------------------------------------

test("§5.1: critical device down → room status becomes 'down'", () => {
  resetState();
  addDevice("sw-core", "supply", true);
  _statuses.set("supply", "unknown");   // initial state set by loadFloor

  setStatuses({ "sw-core": "down" });

  assert.equal(
    _statuses.get("supply"),
    "down",
    "room status must be 'down' when critical device is down (§5.1)"
  );
});

test("§5.1: critical device warn → room status becomes 'warn'", () => {
  resetState();
  addDevice("ap-east", "hall", true);
  _statuses.set("hall", "unknown");

  setStatuses({ "ap-east": "warn" });

  assert.equal(_statuses.get("hall"), "warn");
});

test("§5.1: non-critical device down does NOT change room status", () => {
  resetState();
  addDevice("pc-lobby", "lobby", false);
  _statuses.set("lobby", "unknown");

  setStatuses({ "pc-lobby": "down" });

  // non-critical device — room stays at its prior status
  assert.equal(
    _statuses.get("lobby"),
    "unknown",
    "non-critical device must not drive room status"
  );
});

test("§5.1: worst of two critical devices wins (down > warn)", () => {
  resetState();
  addDevice("sw-a", "server-room", true);
  addDevice("ap-b", "server-room", true);
  _statuses.set("server-room", "unknown");

  setStatuses({ "sw-a": "warn", "ap-b": "down" });

  assert.equal(_statuses.get("server-room"), "down");
});

test("§5.1: all critical devices ok → room becomes ok", () => {
  resetState();
  addDevice("sw-core", "supply", true);
  _statuses.set("supply", "down");   // was down, should clear to ok

  setStatuses({ "sw-core": "ok" });

  assert.equal(_statuses.get("supply"), "ok");
});

test("§5.1: lost device treated as down for room status", () => {
  resetState();
  addDevice("cam-1", "lobby", true);
  _statuses.set("lobby", "unknown");

  setStatuses({ "cam-1": "lost" });

  assert.equal(_statuses.get("lobby"), "down");
});

// ---------------------------------------------------------------------------
// Regression (2026-11-29, seen live on rpd1): the WS snapshot can arrive BEFORE
// loadFloor() finishes.  setStatuses() then runs with no devices known, and
// loadFloor() only defaulted rooms to "unknown" — so the room never turned
// "down" and the KPI "ห้องล่ม" stayed 0 while sw-core was down.
// ---------------------------------------------------------------------------

import { readFileSync } from "node:fs";
// WHY namespace, not destructuring: loadFloor() REASSIGNS _rooms/_devices, and a
// destructured copy from await import() would keep pointing at the old Map.
const viewerNs = await import(pathToFileURL(join(VIEWER_DIR, "viewer.js")).href);

test("§5.1: snapshot before loadFloor → room still derived from critical device", async () => {
  resetState();
  const FLOORS = join(__dirname, "..", "..", "..", "floormon", "floors", "rpd");
  const files = {
    "rpd1.cub": readFileSync(join(FLOORS, "rpd1.cub"), "utf8"),
    "rpd1.floor.json": readFileSync(join(FLOORS, "rpd1.floor.json"), "utf8"),
  };
  globalThis.fetch = async (url) => {
    const name = String(url).split("/").pop();
    return { ok: name in files, status: name in files ? 200 : 404, text: async () => files[name] };
  };
  const errBox = { hidden: true, textContent: "" };
  document.getElementById = (id) => (id === "loadError" ? errBox : null);
  setStatuses({ "sw-core": "down" });          // snapshot first (no floor loaded yet)
  await viewerNs.loadFloor("x/rpd1.cub", "x/rpd1.floor.json");
  assert.ok(viewerNs._rooms.size > 0, "floor must have loaded: " + errBox.textContent);
  assert.equal(_statuses.get("srv"), "down",
    "Supply Room (srv) holds critical sw-core=down → room must be 'down' after load");
});
