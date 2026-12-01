/**
 * net.js — WebSocket client for CHENG Floor Monitor (T-09, protocol v1, AF §5.5).
 *
 * Protocol:
 *   C→S: hello{v:1, floor_id}
 *   S→C: snapshot{floor, statuses, open_incidents}  (immediately after hello)
 *   S→C: event{event: <AF §5.4 payload>}
 *   S→C: error{code, msg}  (version mismatch → disconnect)
 *
 * Offline behaviour (AF §5.5, Gate B):
 *   On disconnect / close / error, all device/room statuses are set to UNKNOWN
 *   (grey) via setStatuses().  The offline banner is shown.  OK statuses are
 *   NEVER left showing while the connection is down (never stale OK).
 *
 * Version mismatch: visible error shown in the status banner; connection does
 * not hang or silently retry.
 *
 * Security (D19/SECURITY §3):
 *   All text written to the DOM uses textContent only — no innerHTML, no eval.
 *
 * No chat panel: chat.js / chat panel waits for the UI theme choice.
 *
 * @module net
 */

"use strict";

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const PROTOCOL_VERSION = 1;

/** How long to wait before reconnect after a clean close (ms). */
const RECONNECT_DELAY_MS = 3000;

/** How long to wait before reconnect after an error (ms). */
const RECONNECT_ERROR_DELAY_MS = 5000;

// ---------------------------------------------------------------------------
// Module state
// ---------------------------------------------------------------------------

/** Active WebSocket, or null when offline. */
let _ws = null;

/** floor_id from the URL ?floor= param — set by _init(). */
let _floorId = "";

/** True when the module has been started (connect loop active). */
let _started = false;

/** Reconnect timer handle. */
let _reconnectTimer = null;

/** Set of device_ids seen so far (populated from snapshots and events). */
const _knownDeviceIds = new Set();

/**
 * All device and room ids from the loaded floor (populated from snapshot.floor).
 * WHY separate from _knownDeviceIds: _knownDeviceIds only grows as statuses
 * arrive.  When the snapshot has statuses:[] (no changes yet) _knownDeviceIds
 * is empty, so _markOffline would grey nothing.  _allFloorIds tracks every id
 * declared in the floor so offline greying covers ALL devices immediately (FX-75).
 */
const _allFloorIds = new Set();

// ---------------------------------------------------------------------------
// Status banner helpers
// ---------------------------------------------------------------------------

/**
 * Show a status message in the WS status banner element.
 * Uses textContent to prevent XSS.
 * @param {string} text
 * @param {"online"|"offline"|"error"} state
 */
function _showBanner(text, state) {
  const el = document.getElementById("wsStatus");
  if (!el) return;
  el.textContent = text;        // textContent — never innerHTML (D19/SECURITY §3)
  el.dataset.state = state;
  el.hidden = false;
}

function _hideBanner() {
  const el = document.getElementById("wsStatus");
  if (!el) return;
  el.hidden = true;
  el.dataset.state = "";
}

// Re-translate the offline banner when the user switches language (T-09d).
if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("vissanic:langchange", () => {
    const el = document.getElementById("wsStatus");
    if (el && !el.hidden && el.dataset.state === "offline" && typeof window.t === "function") {
      el.textContent = window.t("net.offline");
    }
  });
}

// ---------------------------------------------------------------------------
// Offline state
// ---------------------------------------------------------------------------

/**
 * Mark all known device/room statuses as UNKNOWN (grey) and show the offline
 * banner.  Called whenever the connection drops — ensures no stale OK is shown.
 *
 * WHY use _allFloorIds not _knownDeviceIds (FX-75): _knownDeviceIds is only
 * populated from statuses that have arrived.  When snapshot.statuses was empty
 * (all devices still at their default) _knownDeviceIds is empty and nothing
 * would be greyed.  _allFloorIds is populated from snapshot.floor on connect
 * and covers every id declared in the floor, so offline greying is complete.
 */
function _markOffline() {
  const unknownMap = {};
  // Merge both sets: floor ids (complete) + any extra ids seen in events.
  for (const id of _allFloorIds)    { unknownMap[id] = "UNKNOWN"; }
  for (const id of _knownDeviceIds) { unknownMap[id] = "UNKNOWN"; }
  if (typeof window.setStatuses === "function" && Object.keys(unknownMap).length > 0) {
    window.setStatuses(unknownMap);
  }
  // net.js is an ES module; window.t may not be ready yet — guard with typeof.
  const _netT = (typeof window !== "undefined" && typeof window.t === "function") ? window.t : null;
  _showBanner(_netT ? _netT("net.offline") : "No server connection — reconnecting…", "offline");
}

// ---------------------------------------------------------------------------
// Snapshot handling
// ---------------------------------------------------------------------------

/**
 * Apply a snapshot message: extract device statuses and call setStatuses().
 * Also populates _allFloorIds from snapshot.floor so offline greying is complete.
 * @param {object} msg  snapshot message (v, kind, floor, statuses, open_incidents)
 */
function _applySnapshot(msg) {
  // Populate _allFloorIds from floor declaration (FX-75).
  // WHY here: the floor data is authoritative; we can't wait for statuses to arrive
  // because an idle floor has no status events yet.
  const floor = msg.floor;
  if (floor && typeof floor === "object") {
    if (Array.isArray(floor.devices)) {
      for (const dev of floor.devices) {
        if (typeof dev.id === "string") _allFloorIds.add(dev.id);
      }
    }
    if (Array.isArray(floor.rooms)) {
      for (const room of floor.rooms) {
        if (typeof room.id === "string") _allFloorIds.add(room.id);
      }
    }
  }

  const statuses = msg.statuses;
  if (!Array.isArray(statuses)) return;

  const statusMap = {};
  for (const entry of statuses) {
    if (typeof entry.device_id === "string" && typeof entry.status === "string") {
      statusMap[entry.device_id] = entry.status.toLowerCase();
      _knownDeviceIds.add(entry.device_id);
    }
  }
  if (typeof window.setStatuses === "function") {
    window.setStatuses(statusMap);
  }
}

// ---------------------------------------------------------------------------
// Event handling
// ---------------------------------------------------------------------------

/**
 * Apply a single bus event from the server.
 * @param {object} evt  AF §5.4 event payload
 */
function _applyEvent(evt) {
  if (!evt || typeof evt.kind !== "string") return;

  if (evt.kind === "status_changed") {
    const id = evt.device_id;
    const st = evt.new;
    if (typeof id === "string" && typeof st === "string") {
      _knownDeviceIds.add(id);
      if (typeof window.setStatuses === "function") {
        window.setStatuses({ [id]: st.toLowerCase() });
      }
    }
  }
  // Other event kinds (incident_opened, incident_closed, …) are silently
  // accepted for forward-compatibility; UI for incidents is a Gate B+ concern.
}

// ---------------------------------------------------------------------------
// WebSocket connect / message loop
// ---------------------------------------------------------------------------

/**
 * Build the WS URL from window.location (same host, /ws path).
 * Falls back to ws://127.0.0.1:8765/ws in test environments where location
 * may not be set.
 * @returns {string}
 */
function _wsUrl() {
  try {
    const loc = window.location;
    const scheme = loc.protocol === "https:" ? "wss" : "ws";
    return `${scheme}://${loc.host}/ws`;
  } catch (_) {
    return "ws://127.0.0.1:8765/ws";
  }
}

/**
 * Open a new WebSocket and handle its lifecycle.
 * On close / error, schedules a reconnect and calls _markOffline().
 */
function _connect() {
  _cancelReconnect();

  const url = _wsUrl();
  let ws;
  try {
    ws = new WebSocket(url);
  } catch (err) {
    // WebSocket constructor can throw if the URL scheme is bad.
    const _t2 = (typeof window !== "undefined" && typeof window.t === "function") ? window.t : null;
    _showBanner(_t2 ? _t2("net.ws_url_error", { url }) : ("WS URL error — " + url), "error");
    _scheduleReconnect(RECONNECT_ERROR_DELAY_MS);
    return;
  }
  _ws = ws;

  ws.addEventListener("open", function () {
    // Send hello immediately on open (AF §5.5).
    const hello = JSON.stringify({ v: PROTOCOL_VERSION, kind: "hello", floor_id: _floorId });
    ws.send(hello);
  });

  ws.addEventListener("message", function (ev) {
    let msg;
    try {
      msg = JSON.parse(ev.data);
    } catch (_) {
      return; // Malformed frame — ignore.
    }

    if (typeof msg !== "object" || msg === null) return;

    // Protocol version check: ANY message with wrong v → visible error.
    if (typeof msg.v === "number" && msg.v !== PROTOCOL_VERSION) {
      const _t3 = (typeof window !== "undefined" && typeof window.t === "function") ? window.t : null;
      _showBanner(
        _t3 ? _t3("net.version_mismatch", { sv: msg.v, cv: PROTOCOL_VERSION })
            : ("Protocol version mismatch — server: v" + msg.v + " client: v" + PROTOCOL_VERSION),
        "error",
      );
      ws.close();
      return;
    }

    const kind = msg.kind;

    if (kind === "snapshot") {
      _hideBanner();
      _applySnapshot(msg);
      return;
    }

    if (kind === "event") {
      _applyEvent(msg.event);
      return;
    }

    if (kind === "error") {
      const code = typeof msg.code === "string" ? msg.code : "error";
      const text = typeof msg.msg === "string" ? msg.msg : "";
      // Show error using textContent only (D19/SECURITY §3).
      const _t4 = (typeof window !== "undefined" && typeof window.t === "function") ? window.t : null;
      _showBanner(_t4 ? _t4("net.server_error", { code, text }) : ("Server error [" + code + "]: " + text), "error");
      // Server will close the connection after an error; we do not force-close
      // again here but do not retry on version_mismatch.
      if (code === "version_mismatch") {
        _cancelReconnect(); // Stop reconnect loop — mismatch won't self-heal.
      }
      return;
    }

    // ping / unknown kinds — silently ignore.
  });

  ws.addEventListener("close", function () {
    if (_ws === ws) {
      _ws = null;
      _markOffline();
      _scheduleReconnect(RECONNECT_DELAY_MS);
    }
  });

  ws.addEventListener("error", function () {
    if (_ws === ws) {
      _ws = null;
      _markOffline();
      _scheduleReconnect(RECONNECT_ERROR_DELAY_MS);
    }
  });
}

function _scheduleReconnect(delayMs) {
  _cancelReconnect();
  _reconnectTimer = setTimeout(_connect, delayMs);
}

function _cancelReconnect() {
  if (_reconnectTimer !== null) {
    clearTimeout(_reconnectTimer);
    _reconnectTimer = null;
  }
}

// ---------------------------------------------------------------------------
// Module initialisation
// ---------------------------------------------------------------------------

/**
 * Start the WebSocket client.
 * Reads floor_id from window.location.search (?floor=<id>).
 * No-op if already started.
 * Called automatically on DOMContentLoaded; can also be called by tests.
 *
 * @param {string} [floorIdOverride]  Override floor_id (for unit tests).
 */
function startNet(floorIdOverride) {
  if (_started) return;
  _started = true;

  // Resolve floor_id.
  if (typeof floorIdOverride === "string" && floorIdOverride) {
    _floorId = floorIdOverride;
  } else {
    try {
      const params = new URLSearchParams(window.location.search);
      _floorId = params.get("floor") || "";
    } catch (_) {
      _floorId = "";
    }
  }

  _connect();
}

/**
 * Stop the WebSocket client and cancel reconnect.
 * Used in tests to tear down the connection cleanly.
 */
function stopNet() {
  _cancelReconnect();
  _started = false;
  if (_ws) {
    _ws.close();
    _ws = null;
  }
}

// Expose for viewer.js and tests.
window.startNet = startNet;
window.stopNet  = stopNet;

// ---------------------------------------------------------------------------
// Auto-start on page load
// ---------------------------------------------------------------------------

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", function () { startNet(); });
} else {
  startNet();
}
