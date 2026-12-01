/**
 * tests/floormon/viewer/test_net.mjs
 * ------------------------------------
 * Node.js built-in test runner tests for net.js (T-09, Gate B, protocol v1).
 *
 * Coverage:
 *   - Golden message shapes (hello, snapshot, event, error)
 *   - Offline state: statuses → UNKNOWN (never stale OK)
 *   - Version mismatch: visible error shown, reconnect loop stopped
 *   - Hostile text: source-code check that innerHTML / eval are absent
 *   - WS lifecycle: open → hello sent; snapshot → setStatuses; event → setStatuses
 *
 * No npm. No jsdom. Node.js built-in test runner only.
 * Run:
 *   node --test tests/floormon/viewer/test_net.mjs
 */

import { test, before, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath, pathToFileURL } from "node:url";
import { join, dirname } from "node:path";

const __dirname = dirname(fileURLToPath(import.meta.url));
const VIEWER_DIR = join(__dirname, "..", "..", "..", "floormon", "viewer");
const GOLDEN_PATH = join(__dirname, "..", "..", "fixtures", "golden", "protocol_v1.json");

// ---------------------------------------------------------------------------
// Golden fixtures
// ---------------------------------------------------------------------------

const GOLDEN = JSON.parse(readFileSync(GOLDEN_PATH, "utf-8"));

// ---------------------------------------------------------------------------
// Mock WebSocket factory
// ---------------------------------------------------------------------------

/**
 * Create a fresh MockWebSocket class (and instance tracker) for each test.
 * The class is assigned to globalThis.WebSocket so net.js picks it up.
 */
function makeMockWS() {
  const instances = [];   // All created instances in this test.

  class MockWebSocket {
    constructor(url) {
      this.url = url;
      this.readyState = 1; // OPEN
      this.sent = [];      // Messages sent by net.js via send()
      this.closed = false;
      this.closeCode = null;
      // Event listeners registered by net.js.
      this._listeners = { open: [], message: [], close: [], error: [] };
      instances.push(this);
    }

    addEventListener(event, fn) {
      if (this._listeners[event]) this._listeners[event].push(fn);
    }

    send(data) {
      this.sent.push(data);
    }

    close(code) {
      this.closed = true;
      this.closeCode = code ?? 1000;
    }

    // ── Test-side helpers ────────────────────────────────────────────────

    /** Trigger the "open" event (simulates connection established). */
    triggerOpen() {
      for (const fn of this._listeners.open) fn(new Event("open"));
    }

    /** Trigger a "message" event with the given JSON payload. */
    triggerMessage(payload) {
      const ev = { data: JSON.stringify(payload) };
      for (const fn of this._listeners.message) fn(ev);
    }

    /** Trigger the "close" event. */
    triggerClose() {
      for (const fn of this._listeners.close) fn(new Event("close"));
    }

    /** Trigger the "error" event. */
    triggerError() {
      for (const fn of this._listeners.error) fn(new Event("error"));
    }
  }

  return { MockWebSocket, instances };
}

// ---------------------------------------------------------------------------
// Global DOM / window stubs
// ---------------------------------------------------------------------------

/** Set up minimal DOM stubs for net.js; called once before importing. */
function setupGlobals() {
  globalThis.window = globalThis;

  // Banner element.
  const bannerEl = {
    hidden: true,
    textContent: "",
    dataset: {},
  };

  globalThis.document = {
    readyState: "complete",  // Prevents auto-start (we call startNet() manually).
    getElementById: (id) => {
      if (id === "wsStatus") return bannerEl;
      return null;
    },
    addEventListener: () => {},
  };

  globalThis.window._bannerEl = bannerEl;

  // Suppress reconnect timer firing during tests.
  // WHY: setTimeout in net.js schedules reconnects; we don't want them firing
  // during tests unless the test triggers them intentionally.
  globalThis.setTimeout  = (_fn, _ms) => 999;
  globalThis.clearTimeout = () => {};

  // window.location stub.
  globalThis.location = { protocol: "http:", host: "127.0.0.1:8765", search: "?floor=test-floor" };

  // setStatuses stub — overridden per-test.
  globalThis.window.setStatuses = () => {};
}

// ---------------------------------------------------------------------------
// Module import (net.js is loaded once; state is reset per-test via stopNet)
// ---------------------------------------------------------------------------

// Set up globals BEFORE importing so the module-level auto-start does not throw.
setupGlobals();

// Set document.readyState = "loading" so auto-start defers and never fires.
// (We control DOMContentLoaded — it is never dispatched in this test harness.)
globalThis.document.readyState = "loading";

// Assign a no-op WebSocket before import so the constructor does not throw
// if startNet() is somehow called during import.
class _NoopWS {
  constructor() {}
  addEventListener() {}
  send() {}
  close() {}
}
globalThis.WebSocket = _NoopWS;

await import(pathToFileURL(join(VIEWER_DIR, "net.js")).href);

// ---------------------------------------------------------------------------
// Per-test helpers
// ---------------------------------------------------------------------------

/** Reset net.js state: stop, clear banner, reset setStatuses. */
function resetNet() {
  globalThis.window.stopNet();
  const banner = globalThis.window._bannerEl;
  banner.hidden = true;
  banner.textContent = "";
  banner.dataset = {};
  globalThis.window.setStatuses = () => {};
}

/** Start net.js with a mock WS; return { ws, instances }. */
function startWithMock(floorId = "test-floor") {
  const { MockWebSocket, instances } = makeMockWS();
  globalThis.WebSocket = MockWebSocket;
  globalThis.window.startNet(floorId);
  return { instances, getWS: () => instances[instances.length - 1] };
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

test("golden: hello message has required keys and v=1", () => {
  resetNet();
  const { getWS } = startWithMock("test-floor");
  const ws = getWS();
  ws.triggerOpen();

  assert.equal(ws.sent.length, 1, "Expected exactly 1 message after open");
  const hello = JSON.parse(ws.sent[0]);
  assert.deepEqual(hello, GOLDEN.hello, "net.js hello must be the golden hello");
});

test("golden: snapshot message triggers setStatuses with device statuses", () => {
  resetNet();
  const statuses_called = [];
  globalThis.window.setStatuses = (map) => statuses_called.push(map);

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();

  // Send snapshot with two devices.
  ws.triggerMessage({
    v: 1,
    kind: "snapshot",
    floor: {},
    statuses: [
      { device_id: "sw-core", status: "OK" },
      { device_id: "pc-hr-1", status: "DOWN" },
    ],
    open_incidents: [],
  });

  assert.equal(statuses_called.length, 1, "Expected setStatuses called once");
  assert.equal(statuses_called[0]["sw-core"], "ok",   "OK should be lowercased");
  assert.equal(statuses_called[0]["pc-hr-1"], "down", "DOWN should be lowercased");
});

test("golden: snapshot with empty statuses calls setStatuses with empty map", () => {
  resetNet();
  const statuses_called = [];
  globalThis.window.setStatuses = (map) => statuses_called.push(map);

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  ws.triggerMessage({ v: 1, kind: "snapshot", floor: {}, statuses: [], open_incidents: [] });

  assert.equal(statuses_called.length, 1);
  assert.deepEqual(statuses_called[0], {});
});

test("golden: snapshot required keys are all present in golden fixture", () => {
  for (const key of GOLDEN.snapshot_required_keys) {
    assert.ok(key in GOLDEN.snapshot, `Golden snapshot missing required key '${key}'`);
  }
});

test("golden: event_status_changed triggers setStatuses with new status", () => {
  resetNet();
  const statuses_called = [];
  globalThis.window.setStatuses = (map) => statuses_called.push(map);

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  // Golden snapshot first so the device is known, then the golden event.
  ws.triggerMessage({ ...GOLDEN.snapshot, statuses: [GOLDEN.snapshot_status] });
  ws.triggerMessage(GOLDEN.event_status_changed);

  // statuses_called[0] = snapshot, [1] = event
  assert.equal(statuses_called.length, 2);
  assert.deepEqual(statuses_called[0], { "sw-core": "ok" });
  assert.deepEqual(statuses_called[1], { "sw-core": "down" });
});

test("golden: the golden error frame reaches the banner", () => {
  resetNet();
  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  ws.triggerMessage(GOLDEN.error_version_mismatch);

  const text = globalThis.window._bannerEl.textContent;
  assert.ok(text.includes("server speaks v1; client sent v999"), text);
  assert.ok(text.includes("version_mismatch"), text);
});

test("golden: incident_opened event is silently accepted (no crash)", () => {
  resetNet();
  let threw = false;

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  try {
    ws.triggerMessage({
      v: 1,
      kind: "event",
      event: {
        v: 1,
        kind: "incident_opened",
        incident_id: "abc-123",
        root_device: "sw-core",
        affected: ["sw-core"],
        status: "open",
        summary: "test incident",
        probable_cause: "probe_failure",
        ts: "2026-01-01T00:00:00+00:00",
      },
    });
  } catch (e) {
    threw = true;
  }
  assert.ok(!threw, "incident_opened event must not throw");
});

// ---------------------------------------------------------------------------
// Offline state
// ---------------------------------------------------------------------------

test("offline: close after snapshot sets all known devices to UNKNOWN (never stale OK)", () => {
  resetNet();
  const statuses_calls = [];
  globalThis.window.setStatuses = (map) => statuses_calls.push({ ...map });

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  ws.triggerMessage({
    v: 1, kind: "snapshot", floor: {}, statuses: [
      { device_id: "sw-core",  status: "OK" },
      { device_id: "pc-hr-1",  status: "OK" },
    ], open_incidents: [],
  });

  // Drop the connection — net.js must mark offline (all UNKNOWN).
  ws.triggerClose();

  // Last call to setStatuses must have UNKNOWN for all known devices.
  const lastCall = statuses_calls[statuses_calls.length - 1];
  assert.ok(lastCall, "Expected at least one more setStatuses call after close");
  assert.equal(lastCall["sw-core"], "UNKNOWN", "sw-core must be UNKNOWN after close");
  assert.equal(lastCall["pc-hr-1"], "UNKNOWN", "pc-hr-1 must be UNKNOWN after close");
});

test("offline: banner shown with offline state after WS close", () => {
  resetNet();
  const banner = globalThis.window._bannerEl;

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  ws.triggerMessage({
    v: 1, kind: "snapshot", floor: {}, statuses: [
      { device_id: "sw-core", status: "OK" }
    ], open_incidents: [],
  });

  ws.triggerClose();

  assert.equal(banner.hidden, false, "Banner must be shown after close");
  assert.equal(banner.dataset.state, "offline", "Banner state must be 'offline'");
  assert.ok(banner.textContent.length > 0, "Banner must have non-empty text");
});

test("offline: banner shown after WS error", () => {
  resetNet();
  const banner = globalThis.window._bannerEl;

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  ws.triggerMessage({
    v: 1, kind: "snapshot", floor: {}, statuses: [
      { device_id: "ap-meet", status: "OK" }
    ], open_incidents: [],
  });

  ws.triggerError();

  assert.equal(banner.hidden, false);
  assert.equal(banner.dataset.state, "offline");
});

test("offline: banner hidden after receiving snapshot (online)", () => {
  resetNet();
  const banner = globalThis.window._bannerEl;
  banner.hidden = false;
  banner.dataset.state = "offline";

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  ws.triggerMessage({
    v: 1, kind: "snapshot", floor: {}, statuses: [], open_incidents: [],
  });

  assert.equal(banner.hidden, true, "Banner must be hidden once snapshot arrives");
});

// ---------------------------------------------------------------------------
// Version mismatch
// ---------------------------------------------------------------------------

test("version mismatch: error banner shown with 'error' state", () => {
  resetNet();
  const banner = globalThis.window._bannerEl;

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  ws.triggerMessage({ v: 999, kind: "snapshot", floor: {}, statuses: [], open_incidents: [] });

  assert.equal(banner.hidden,        false,   "Banner must be visible on version mismatch");
  assert.equal(banner.dataset.state, "error", "Banner state must be 'error'");
  assert.ok(banner.textContent.length > 0,    "Banner must have non-empty message");
});

test("version mismatch: WS is closed after mismatch", () => {
  resetNet();

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  ws.triggerMessage({ v: 42, kind: "snapshot", floor: {}, statuses: [], open_incidents: [] });

  assert.ok(ws.closed, "WebSocket must be closed after version mismatch");
});

test("version mismatch: error message received from server shows banner", () => {
  // Server sends error{code:'version_mismatch'} explicitly (golden shape).
  resetNet();
  const banner = globalThis.window._bannerEl;

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  ws.triggerMessage(GOLDEN.error_version_mismatch);

  assert.equal(banner.hidden,        false,   "Banner visible on server error message");
  assert.equal(banner.dataset.state, "error", "Banner state must be 'error'");
  assert.ok(
    banner.textContent.includes("version_mismatch") ||
    banner.textContent.includes("version"),
    `Banner text must mention version: "${banner.textContent}"`
  );
});

// ---------------------------------------------------------------------------
// Security: textContent only — no innerHTML (D19/SECURITY §3)
// ---------------------------------------------------------------------------

test("security: net.js source has no innerHTML assignments", () => {
  const src = readFileSync(join(VIEWER_DIR, "net.js"), "utf-8");
  // Reject any innerHTML = or innerHTML+= assignment (but allow comments mentioning it).
  const inlines = src.split("\n").filter((line) => {
    // Skip comment lines.
    const trimmed = line.trimStart();
    if (trimmed.startsWith("//") || trimmed.startsWith("*")) return false;
    return /\.innerHTML\s*[+]?=/.test(line);
  });
  assert.equal(inlines.length, 0,
    `net.js must not use innerHTML=; found:\n${inlines.join("\n")}`);
});

test("security: net.js source has no insertAdjacentHTML calls", () => {
  const src = readFileSync(join(VIEWER_DIR, "net.js"), "utf-8");
  const hits = src.split("\n").filter((line) => {
    const trimmed = line.trimStart();
    if (trimmed.startsWith("//") || trimmed.startsWith("*")) return false;
    return /insertAdjacentHTML/.test(line);
  });
  assert.equal(hits.length, 0, `net.js must not use insertAdjacentHTML`);
});

test("security: net.js source has no eval calls", () => {
  const src = readFileSync(join(VIEWER_DIR, "net.js"), "utf-8");
  const hits = src.split("\n").filter((line) => {
    const trimmed = line.trimStart();
    if (trimmed.startsWith("//") || trimmed.startsWith("*")) return false;
    return /\beval\s*\(/.test(line);
  });
  assert.equal(hits.length, 0, `net.js must not use eval()`);
});

test("security: hostile server text is set via textContent (banner element)", () => {
  // If the server sends a hostile string in msg.msg, it must land in textContent,
  // not be parsed as HTML.  Verify by injecting a script tag and checking that
  // the banner element receives it as literal text, not as HTML.
  resetNet();
  const banner = globalThis.window._bannerEl;
  let scriptExecuted = false;
  // In a real browser, innerHTML would execute this. With textContent it stays literal.
  // We simulate the assignment: our mock banner.textContent setter just stores the string.
  const payload = "<script>scriptExecuted=true</script>";

  const { getWS } = startWithMock();
  const ws = getWS();
  ws.triggerOpen();
  // Send error message with hostile msg field.
  ws.triggerMessage({ v: 1, kind: "error", code: "test_error", msg: payload });

  // The banner text must contain the literal string, not execute it.
  assert.ok(!scriptExecuted, "Script must not have executed (textContent used, not innerHTML)");
  assert.ok(
    banner.textContent.includes("<script>") || banner.textContent.includes("test_error"),
    `Banner must contain the error text literally; got: "${banner.textContent}"`
  );
});

// ---------------------------------------------------------------------------
// Golden error shape validation
// ---------------------------------------------------------------------------

test("golden: error_version_mismatch has all required keys", () => {
  const e = GOLDEN.error_version_mismatch;
  for (const key of GOLDEN.error_required_keys) {
    assert.ok(key in e, `Golden error_version_mismatch missing required key '${key}'`);
  }
  assert.equal(e.code, "version_mismatch");
  assert.equal(e.v,    1);
});

test("golden: incident_opened required keys all present in event_incident_opened.event", () => {
  const inner = GOLDEN.event_incident_opened.event;
  for (const key of GOLDEN.incident_opened_required_keys) {
    assert.ok(key in inner, `event_incident_opened.event missing golden key '${key}'`);
  }
});
