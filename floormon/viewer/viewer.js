/**
 * viewer.js — CHENG Floor Monitor 2D SVG Viewer.
 *
 * Loads a floor via allowlist (fetch .cub + .floor.json), builds room/device
 * model, renders a navy-map style SVG floor plan, and exposes two public APIs:
 *   window.setStatuses(map)     — roomId/deviceId → "ok"|"warn"|"down"|"lost"
 *   window.setDeviceTypes(map)  — deviceId → type string (fed by fm_device)
 *
 * Security checklist (SECURITY §3 / D19):
 *   - No innerHTML, no insertAdjacentHTML, no document.write, no eval.
 *   - All untrusted strings (room names, device IDs) via textContent only.
 *   - Theme colours from CSS variables only (never from map data).
 *   - Device type for icon comes from viewer-side lookup + setDeviceTypes feed
 *     (not from floor.json — kind lives in fm_device per A-67/A-93).
 *
 * FX-49 — floor selection via allowlist:
 *   The ?floor=X query param is looked up in FLOOR_ALLOWLIST only.
 *   Arbitrary paths are never used as URLs.
 *
 * @module viewer
 */

"use strict";

import { parseCub }       from "./cub-parser.js";
import { buildFloorModel } from "./floor-model.js";
import { wallEdges, routeThroughWalls } from "./link-route.js";

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const NS   = "http://www.w3.org/2000/svg";
const CELL = 32; // pixels per grid cell on the SVG canvas

// Navy-map plan colors — ALWAYS fixed regardless of UI light/dark theme.
// Hard-coded here (not CSS variables) so they are guaranteed correct even when
// CSS is not yet applied or CSS custom-property resolution differs by context.
const P_GROUND = "#07080b";                 // map background (near-black)
const P_GRID   = "rgba(255,255,255,.10)";   // subtle grid line on ground
const P_FLOOR  = "rgba(14,31,143,.78)";     // navy room floor fill — translucent so grid shows through (matches prototype)
const P_FGRID  = "rgba(255,255,255,.08)";   // subtle grid line inside room
const P_WALL   = "#ffffff";                 // room wall outline — always white
const P_LABEL  = "#ffffff";                 // room name text colour
const P_LBGND  = "#07080b";                // text stroke colour (legibility halo)

// ---------------------------------------------------------------------------
// Floor allowlist (FX-49)
// ---------------------------------------------------------------------------

/**
 * Map of safe floor names to their .cub and .floor.json paths.
 * Paths relative to index.html. Only these names are accepted via ?floor=.
 */
const FLOOR_ALLOWLIST = {
  "office1": {
    cub:  "../floors/office1.cub",
    json: "../floors/office1.floor.json",
  },
  // R.P.D. demo building (synthetic; room names from the user's map reference)
  "rpd1": { cub: "../floors/rpd/rpd1.cub", json: "../floors/rpd/rpd1.floor.json" },
  "rpd2": { cub: "../floors/rpd/rpd2.cub", json: "../floors/rpd/rpd2.floor.json" },
  "rpd3": { cub: "../floors/rpd/rpd3.cub", json: "../floors/rpd/rpd3.floor.json" },
};

/** Ids the server gives to floors the user created. */
const USER_FLOOR_ID = /^u-[0-9a-f]{8}$/;

// ---------------------------------------------------------------------------
// Device icon paths (24×24 viewBox, line-art)
// ---------------------------------------------------------------------------

const ICONS = {
  switch:  [
    "M3 8h18a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V9a1 1 0 0 1 1-1Z",
    "M6 12h.01M10 12h.01M14 12h.01M18 12h.01",
  ],
  server:  [
    "M4 3h16a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Z",
    "M4 14h16a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-5a1 1 0 0 1 1-1Z",
    "M7 6.5h.01M7 17.5h.01",
  ],
  ap:      [
    "M4.5 11a11 11 0 0 1 15 0",
    "M8 14.5a6 6 0 0 1 8 0",
    "M12 18h.01",
  ],
  pc:      [
    "M4 4h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Z",
    "M8 20h8M12 16v4",
  ],
  printer: [
    "M6 9V3h12v6",
    "M6 17H4a1 1 0 0 1-1-1v-6a1 1 0 0 1 1-1h16a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1h-2",
    "M7 14h10v7H7z",
  ],
  camera:  [
    "M3 7h12a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1Z",
    "m16 11 6-3v8l-6-3",
  ],
  router:  [
    "M3 13h18a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1v-5a1 1 0 0 1 1-1Z",
    "M6 16.5h.01M10 16.5h.01M17 13V8M13.5 6a5 5 0 0 1 7 0",
  ],
  laptop:  [
    "M5 5h14a1 1 0 0 1 1 1v10H4V6a1 1 0 0 1 1-1Z",
    "M2 19h20",
  ],
  tablet:  [
    "M6 2h12a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1Z",
    "M12 18.5h.01",
  ],
  phone:   [
    "M8 2h8a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1Z",
    "M11 18.5h2",
  ],
};

/** English display names for the icon legend. */
const TYPE_EN = {
  switch: "Switch", server: "Server", ap: "Access Point",
  pc: "PC", printer: "Printer", camera: "Camera",
  router: "Router", laptop: "Laptop", tablet: "Tablet", phone: "Phone",
};

/** Listed in the legend only when a device on the floor has that type. */
const EXTRA_TYPES = new Set(["router", "laptop", "tablet", "phone"]);

// ---------------------------------------------------------------------------
// Module state (singleton — one viewer per page)
// ---------------------------------------------------------------------------

/** @type {Map<string, object>} roomId → room object */
let _rooms = new Map();
/** @type {Map<string, object>} deviceId → device object */
let _devices = new Map();
/** @type {Array<[number, number, string]>} doors from floor.json doors[] (schema v1 extension) */
let _doors = [];
let _freeWalls = [];   // [x0, y0, x1, y1] lines drawn by the user, in grid corners
let _links = [];       // {from, to} device ids: connections recorded on the floor
let _addresses = new Map();   // deviceId → IPv4, own floors only (for assumed connections)
let _linkShow = "all";        // which lines to draw: "off" | "all" | "problem"
const _routes = new Map();    // routed lines of the floor on screen, by end points
/** @type {Map<string, string>} id → "ok"|"warn"|"down"|"lost" */
const _statuses = new Map();
/** @type {Map<string, string>} deviceId → type (fed by setDeviceTypes) */
const _deviceTypes = new Map();
/** Currently selected alert id (click-to-highlight on map) */
let _selected = "";

// ---------------------------------------------------------------------------
// Building / multi-floor state
// ---------------------------------------------------------------------------

/** Parsed building.json data (null when viewing a single floor). */
let _building = null;
/** Floor entries from building.json.floors (array of {level, name, floor}). */
let _buildingFloors = [];
/** Index into _buildingFloors of the currently displayed floor. */
let _currentFloorIdx = 0;
/**
 * Per-floor status cache so switching floors is instant.
 * Map<floorId → Map<id, status>>
 * WHY memory not re-fetch: statuses update continuously; re-fetching would
 * briefly show stale state.  The WS stream keeps each floor's cache fresh.
 */
const _floorStatusCache = new Map();

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/**
 * Update room/device statuses from an external source.
 * After storing device statuses, derive each room's status as the worst
 * status of its critical devices (Architecture §5.1).
 * @param {Object<string,string>} map  id → "ok"|"warn"|"down"|"lost"
 */
function setStatuses(map) {
  for (const [id, s] of Object.entries(map)) _statuses.set(id, s);
  _updateRoomStatuses();
  _safeRender(); // G-A24: use error-bounded render so draw errors show banner, not blank page
}

/**
 * Derive room statuses from critical devices (Architecture §5.1).
 * Room status = worst status of its critical devices.
 * Rank: down=lost=4 > warn=2 > unknown=1 > ok=0
 * Rooms with no critical devices keep their current status.
 */
function _updateRoomStatuses() {
  // WHY 4 for lost: a lost device (probe unreachable) is as severe as down.
  const RANK = { down: 4, lost: 4, warn: 2, unknown: 1, ok: 0 };
  const roomRank = new Map(); // roomId → worst rank seen so far
  for (const [, dev] of _devices) {
    if (!dev.critical || !dev.room) continue;
    const s = _statuses.get(dev.id) ?? "unknown";
    const r = RANK[s] ?? 1;
    const cur = roomRank.get(dev.room);
    if (cur === undefined || r > cur) roomRank.set(dev.room, r);
  }
  for (const [roomId, rank] of roomRank) {
    let s;
    if      (rank >= 4) s = "down";
    else if (rank === 2) s = "warn";
    else if (rank === 1) s = "unknown";
    else                 s = "ok";
    _statuses.set(roomId, s);
  }
}

/**
 * Set device type for icon display (fed by fm_device snapshot, not floor.json).
 * Device type (kind) lives in fm_device per A-67/A-93 — not in floor.json v1.
 * @param {Object<string,string>} map  deviceId → type string
 */
function setDeviceTypes(map) {
  for (const [id, t] of Object.entries(map)) _deviceTypes.set(id, t);
  _safeRender(); // G-A24: use error-bounded render
}

/**
 * Zones (T-14): id -> "trusted" | "untrusted".  A device whose zone is untrusted, or names a zone that is not
 * listed, gets a dashed outer ring (shape as well as colour).  Without zones nothing is drawn.
 * @param {Object<string,string>} map
 */
const _zones = new Map();
function setZones(map) {
  _zones.clear();
  for (const [id, trust] of Object.entries(map || {})) _zones.set(id, trust === "trusted" ? "trusted" : "untrusted");
  _safeRender();
}

function _zoneOf(dev) {
  if (_zones.size === 0 || !dev.zone) return "";
  return _zones.get(dev.zone) === "trusted" ? "trusted" : "untrusted";
}

// Expose globally for WebSocket / external callers.
window.setStatuses   = setStatuses;
window.setZones      = setZones;

/**
 * Device Audit (T-33): deviceId -> "info"|"low"|"medium"|"high", the worst finding of the last run.  A device with a
 * low, medium or high finding gets a small square flag with a "!" at its corner (a shape as well as a colour).
 */
const _auditFlags = new Map();
function setAuditFlags(map) {
  _auditFlags.clear();
  for (const [id, level] of Object.entries(map || {})) _auditFlags.set(id, level);
  _safeRender();
}
window.setAuditFlags = setAuditFlags;
window.setDeviceTypes = setDeviceTypes;
window.ownMap = {
  active: () => _ownMode,
  refresh: () => refreshOwnFloors(),
};

// ---------------------------------------------------------------------------
// Floor loading
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Language helpers (T-09d)
// ---------------------------------------------------------------------------

/**
 * Translate a key through i18n.js.  The English fallback is used when i18n.js
 * is absent (Node tests) or the key is missing.  Untrusted text is always
 * concatenated by the caller, never passed through t() vars.
 */
function _tr(key, fallback) {
  const t = typeof window !== "undefined" ? window.t : undefined;
  if (typeof t !== "function") return fallback;
  const val = t(key);
  return val === key ? fallback : val;
}

function _isEnglish() {
  return typeof window !== "undefined" && typeof window.getLang === "function"
    && window.getLang() === "en";
}

/**
 * Write script-owned text into an element.  Drops data-i18n so a later language
 * switch cannot overwrite it with the static placeholder text.
 */
function _setDynamicText(el, text) {
  if (!el) return;
  if (typeof el.removeAttribute === "function") el.removeAttribute("data-i18n");
  el.textContent = text; // textContent — safe
}

/** Floor name in the current language (name_en / name from building.json). */
function _floorName(entry, idx) {
  const preferred = _isEnglish() ? _safeLabel(entry.name_en) : "";
  return preferred || _safeLabel(entry.name)
    || `${_tr("viewer.floor_word", "Floor")} ${entry.level || idx + 1}`;
}

/**
 * Load floor from given URLs and start the viewer.
 * Wraps buildFloorModel in try/catch (FX-47: guards against unexpected TypeError).
 */
async function loadFloor(cubUrl, jsonUrl) {
  const errorEl = document.getElementById("loadError");
  function showError(msg) {
    if (!errorEl) return;
    errorEl.textContent = _tr("viewer.err_prefix", "Error: ") + msg; // textContent — safe
    errorEl.hidden = false;
  }

  let cubText, rawJsonText, floorData;
  try {
    const [cubResp, jsonResp] = await Promise.all([fetch(cubUrl), fetch(jsonUrl)]);
    if (!cubResp.ok)  throw new Error(`${_tr("viewer.not_found", "Not found:")} ${cubUrl} (${cubResp.status})`);
    if (!jsonResp.ok) throw new Error(`${_tr("viewer.not_found", "Not found:")} ${jsonUrl} (${jsonResp.status})`);
    cubText     = await cubResp.text();
    // FX-58: read raw text first so buildFloorModel can enforce integer written form
    // (JSON.parse converts 1.0→1; without the raw string the written form is gone).
    rawJsonText = await jsonResp.text();
    floorData   = JSON.parse(rawJsonText);
  } catch (err) {
    showError(err.message);
    return;
  }

  // G-A23: parseCub can throw RangeError on maps with ~125k+ rows (Math.max spread).
  // Wrap in try/catch so loadFloor always shows an error rather than leaving the page
  // stuck at the loading text with an uncaught promise rejection.
  let cubResult;
  try {
    cubResult = parseCub(cubText);
  } catch (err) {
    showError(_tr("viewer.bad_cub", "Invalid .cub map: ") + err.message);
    return;
  }
  if (!cubResult.ok) {
    showError(_tr("viewer.bad_cub", "Invalid .cub map: ") + cubResult.errors.join("; "));
    return;
  }

  let model;
  try {
    model = buildFloorModel(floorData, cubResult.grid, jsonUrl, rawJsonText);
  } catch (err) {
    showError(_tr("viewer.bad_floor_json", "Invalid floor.json: ") + err.message);
    return;
  }

  if (!model.ok) {
    showError(_tr("viewer.bad_floor_json", "Invalid floor.json: ") + model.errors.join("; "));
    return;
  }

  _rooms   = model.rooms;
  _devices = model.devices;
  _doors   = Array.isArray(floorData.doors) ? floorData.doors : [];
  _freeWalls = (Array.isArray(floorData.walls) ? floorData.walls : []).filter(
    (w) => Array.isArray(w) && w.length === 4 && w.every(Number.isInteger));
  _links = (Array.isArray(floorData.links) ? floorData.links : []).filter(
    (l) => l && _devices.has(l.from) && _devices.has(l.to));
  _addresses = new Map();
  _routes.clear();

  // Default all to "unknown" (grey) until the server delivers statuses (FX-75).
  // WHY "unknown" not "ok": before the WS snapshot arrives every device has an
  // uncertain state.  Showing green before we know would be a stale-OK lie.
  for (const id of _rooms.keys())   { if (!_statuses.has(id)) _statuses.set(id, "unknown"); }
  for (const id of _devices.keys()) { if (!_statuses.has(id)) _statuses.set(id, "unknown"); }
  // WHY recompute here: the WS snapshot may have arrived before this floor
  // loaded, when no devices were known — rooms must still reflect it (§5.1).
  _updateRoomStatuses();

  // Update floor label.
  const labelEl = document.getElementById("floorLabel");
  _setDynamicText(labelEl, jsonUrl.split("/").pop());

  if (errorEl) errorEl.hidden = true;
  // G-A24: wrap icon-legend build and render in the error boundary.
  // A room.name that cannot be coerced to a string throws during textContent
  // assignment in _drawLabels; _safeRender catches it and shows the banner.
  try {
    _buildIconLegend();
  } catch (err) {
    showError(_tr("viewer.legend_error", "Could not draw the legend: ") + err.message);
    return;
  }
  _safeRender(errorEl);
}

// ---------------------------------------------------------------------------
// Building / floor-selector support (T-04d)
// ---------------------------------------------------------------------------

/**
 * Load a user-created floor and show its name and device types.
 * floorId must already match USER_FLOOR_ID.
 */
async function loadUserFloor(floorId) {
  const base = `/api/v1/floorplans/${floorId}`;
  await loadFloor(`${base}/floor.cub`, `${base}/floor.json`);
  try {
    const resp = await fetch(base);
    if (!resp.ok) return;   // the floor loader already reports the problem
    const plan = (await resp.json()).data.plan;
    _addresses = new Map(plan.devices.filter((d) => d.ip).map((d) => [d.id, d.ip]));
    setDeviceTypes(Object.fromEntries(plan.devices.map((d) => [d.id, d.type])));
    _buildIconLegend();
    const code = document.querySelector(".title .code");
    if (code) code.textContent = "FM-MAP";
    _setDynamicText(document.querySelector(".title h1"), plan.name);
    _setDynamicText(document.getElementById("floorLabel"), plan.name);
  } catch (_err) {
    // Name and icons are extras; the floor itself is already drawn.
  }
}

/** Hard-coded client-side building allowlist (mirrors server BUILDING_ALLOWLIST). */
const BUILDING_ALLOWLIST = new Set(["rpd"]);

/**
 * Load a building by ID.  Fetches building.json from the server
 * (allowlisted endpoint), builds the floor selector, then loads floor 0.
 *
 * WHY allowlist on client + server: defence-in-depth; server is authoritative.
 */
async function loadBuilding(buildingId) {
  const errorEl = document.getElementById("loadError");
  function showErr(msg) {
    if (!errorEl) return;
    errorEl.textContent = _tr("viewer.err_prefix", "Error: ") + msg;
    errorEl.hidden = false;
  }

  // Client-side allowlist guard.  Reject early so XSS via ?building= URL param
  // cannot fetch arbitrary paths even before the server responds.
  if (!BUILDING_ALLOWLIST.has(buildingId)) {
    showErr(_tr("viewer.unknown_building_prefix", "Unknown building: ") + buildingId); // textContent — safe
    return;
  }

  let buildingData;
  try {
    const url = `../floors/${buildingId}/building.json`;
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(`building.json (${resp.status})`);
    buildingData = await resp.json();
  } catch (err) {
    showErr(err.message);
    return;
  }

  if (!Array.isArray(buildingData.floors) || buildingData.floors.length === 0) {
    showErr(_tr("viewer.no_floors", "building.json lists no floors"));
    return;
  }

  _building = buildingData;
  _buildingFloors = buildingData.floors;
  _currentFloorIdx = 0;
  _floorStatusCache.clear();

  _showFloorSelector(_buildingFloors);
  await switchFloor(0);
}

// ---------------------------------------------------------------------------
// The user's own floors: what is really on the network (the app's map page)
// ---------------------------------------------------------------------------

const OWN_PICK_KEY = "vissanic-own-floor";
let _ownMode = false;         // true on the app's map unless a sample floor was asked for
let _ownPlans = [];           // [{id, name}]
let _ownId = "";
let _ownQueue = Promise.resolve();   // one load at a time, in the order asked

/** Re-read the list of saved floors and draw the chosen one. */
function refreshOwnFloors(wanted = "") {
  _ownQueue = _ownQueue.then(() => _refreshOwn(wanted)).catch(() => _ownNotice("map.own_failed"));
  return _ownQueue;
}

async function _refreshOwn(wanted) {
  const resp = await fetch("/api/v1/floorplans", { cache: "no-store" });
  if (!resp.ok) {
    _clearPlan();
    _ownNotice(resp.status === 403 ? "map.own_forbidden" : "map.own_failed");
    return;
  }
  _ownPlans = (await resp.json()).data.plans
    .filter((p) => !p.broken && USER_FLOOR_ID.test(p.id));
  if (!_ownPlans.length) {
    _clearPlan();
    _ownNotice("map.own_none");
    return;
  }
  let stored = "";
  try { stored = localStorage.getItem(OWN_PICK_KEY) || ""; } catch (_e) { /* storage blocked */ }
  const pick = [wanted, _ownId, stored].find((id) => _ownPlans.some((p) => p.id === id));
  await _openOwnFloor(pick || _ownPlans[0].id);
}

async function _openOwnFloor(floorId) {
  // Room ids repeat between floors: the old rooms' colours must not carry over.
  for (const id of _rooms.keys()) _statuses.delete(id);
  _ownId = floorId;
  try { localStorage.setItem(OWN_PICK_KEY, floorId); } catch (_e) { /* storage blocked */ }
  _ownNotice("");
  _showOwnSelector();
  await loadUserFloor(floorId);
  // Ask for the current statuses now instead of waiting for the next poll.
  document.dispatchEvent(new Event("vissanic:floorloaded"));
}

/** Floor buttons, only when there is more than one floor. */
function _showOwnSelector() {
  const existing = document.getElementById("floorSeg");
  if (existing) existing.remove();
  const topbar = document.querySelector(".topbar");
  if (!topbar || _ownPlans.length < 2) return;
  const seg = document.createElement("div");
  seg.id = "floorSeg";
  seg.className = "seg";
  seg.setAttribute("role", "group");
  seg.setAttribute("aria-label", _tr("viewer.select_floor", "Select floor"));
  for (const plan of _ownPlans) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.setAttribute("aria-pressed", String(plan.id === _ownId));
    btn.textContent = _safeLabel(plan.name); // textContent — safe
    btn.addEventListener("click", () => {
      _ownQueue = _ownQueue.then(() => _openOwnFloor(plan.id))
        .catch(() => _ownNotice("map.own_failed"));
    });
    seg.appendChild(btn);
  }
  topbar.appendChild(seg);
}

/** Remove the drawn floor (none saved, or the list cannot be read). */
function _clearPlan() {
  _ownId = "";
  _rooms = new Map();
  _devices = new Map();
  _doors = [];
  _freeWalls = [];
  _links = [];
  _addresses = new Map();
  _routes.clear();
  for (const id of ["floorSeg"]) {
    const el = document.getElementById(id);
    if (el) el.remove();
  }
  for (const id of ["plan", "alertRows", "devRows", "iconLegend"]) {
    const el = document.getElementById(id);
    if (el) el.replaceChildren();
  }
  for (const id of ["kpiDown", "kpiLost", "kpiWarn", "kpiOk", "summary", "alertCount"]) {
    const el = document.getElementById(id);
    if (el) el.textContent = id === "alertCount" ? "" : "-";
  }
  const title = document.querySelector(".title h1");
  if (title) _setKeyText(title, "view.map_title");
  _setDynamicText(document.getElementById("floorLabel"), "-");
  const empty = document.getElementById("alertEmpty");
  if (empty) empty.style.display = "none";
  const error = document.getElementById("loadError");
  if (error) error.hidden = true;
}

/** Text that follows the language switch. */
function _setKeyText(el, key) {
  el.setAttribute("data-i18n", key);
  el.textContent = _tr(key, key); // textContent — safe
}

/** The notice above the map; "" hides it. */
function _ownNotice(key) {
  const box = document.getElementById("ownNote");
  if (!box) return;
  box.hidden = !key;
  if (key) _setKeyText(document.getElementById("ownNoteText"), key);
  const add = document.getElementById("ownNoteAdd");
  if (add) add.hidden = key !== "map.own_none";
}

/**
 * Save current statuses for the current floor, then load a different floor.
 * idx is an index into _buildingFloors.
 */
async function switchFloor(idx) {
  if (!_buildingFloors.length) return;
  idx = Math.max(0, Math.min(idx, _buildingFloors.length - 1));

  // Save current statuses to cache (keyed by floor filename, not index).
  const prevFloor = _buildingFloors[_currentFloorIdx];
  if (prevFloor) {
    const snap = new Map(_statuses);
    _floorStatusCache.set(prevFloor.floor, snap);
  }

  _currentFloorIdx = idx;
  const floorEntry = _buildingFloors[idx];
  if (!floorEntry) return;

  // Build the floor's cub/json URLs relative to the building directory.
  // building.json lives at ../floors/{building_id}/building.json;
  // its .floor entries are like "rpd1.floor.json" (basename only).
  // We derive the building directory from the floor entry filename.
  const buildingId = Array.from(BUILDING_ALLOWLIST).find(id =>
    _buildingFloors.some(f => f.floor && f.floor.startsWith(id))
  ) || "";
  const base = `../floors/${buildingId || "rpd"}/`;
  const floorFile = floorEntry.floor; // e.g. "rpd1.floor.json"
  const cubFile   = floorFile.replace(/\.floor\.json$/, ".cub");
  const cubUrl  = base + cubFile;
  const jsonUrl = base + floorFile;

  // Clear statuses for the new floor, then restore from cache if available.
  // WHY clear first: stale statuses from the previous floor would show for
  // rooms/devices that share IDs across floors.
  _statuses.clear();
  const cached = _floorStatusCache.get(floorEntry.floor);
  if (cached) {
    for (const [id, s] of cached) _statuses.set(id, s);
  }

  _showFloorTitle(floorEntry, idx);

  // Update segmented control active state.
  const segBtns = document.querySelectorAll("#floorSeg button");
  segBtns.forEach((btn, i) => btn.setAttribute("aria-pressed", String(i === idx)));

  await loadFloor(cubUrl, jsonUrl);
  // loadFloor puts the file name in #floorLabel; show the floor's own name again.
  _showFloorTitle(floorEntry, idx);
}

/** Title + breadcrumb for the current floor, in the current language. */
function _showFloorTitle(floorEntry, idx) {
  const name = _floorName(floorEntry, idx);
  _setDynamicText(document.querySelector(".title h1"), name);
  _setDynamicText(document.getElementById("floorLabel"), name);
  _setDynamicText(document.getElementById("crumbFloor"), name);
}

/**
 * Build the floor-selector segmented control and insert it in the topbar.
 * Uses textContent for all untrusted building/floor names (XSS-safe).
 */
function _showFloorSelector(floors) {
  // Remove any existing selector.
  const existing = document.getElementById("floorSeg");
  if (existing) existing.remove();

  const seg = document.createElement("div");
  seg.id = "floorSeg";
  seg.className = "seg";
  seg.setAttribute("role", "group");
  seg.setAttribute("aria-label", _tr("viewer.select_floor", "Select floor"));

  floors.forEach((fl, i) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.setAttribute("aria-pressed", i === _currentFloorIdx ? "true" : "false");
    // Label: use name from building.json (level number fallback); textContent — XSS-safe.
    btn.textContent = _floorName(fl, i);
    btn.addEventListener("click", () => switchFloor(i));
    seg.appendChild(btn);
  });

  // Insert before the theme button (last child of topbar).
  const topbar = document.querySelector(".topbar");
  if (topbar) {
    const themeBtn = document.getElementById("btnTheme");
    themeBtn ? topbar.insertBefore(seg, themeBtn) : topbar.appendChild(seg);
  }
}

// ---------------------------------------------------------------------------
// SVG helpers
// ---------------------------------------------------------------------------

/**
 * Safely convert an untrusted value to a string for use in textContent.
 *
 * G-A24 (FX-68): AF §5.3 accepts any value for room.name (not validated).
 * Assigning a plain object with non-function toString/valueOf to textContent
 * triggers ToPrimitive which throws TypeError.  String() on such an object
 * also throws for the same reason.  This helper catches that case and returns
 * the empty string rather than propagating the error up to _render().
 *
 * Why not check typeof first: an object with working toString IS valid input;
 * we want it coerced to a string.  The try/catch is cheaper than a full type
 * check and covers all edge cases including Symbols and exotic Proxies.
 */
function _safeLabel(val) {
  if (val === null || val === undefined) return "";
  if (typeof val === "string")  return val;
  if (typeof val === "number" || typeof val === "boolean") return String(val);
  try { return String(val); } catch (_) { return ""; }
}

/**
 * Best available display label for a room in table/alert cells.
 *
 * FX-70: table cells must show a string regardless of room.name type.
 * Fallback order: name (if string-coercible) → name_en (if string-coercible) → id.
 * Uses _safeLabel so hostile objects (toString/valueOf non-functions) return "".
 * Always returns a non-empty string when the room has an id.
 */
function _roomTableLabel(room) {
  if (!room) return "-";
  const first  = _isEnglish() ? room.name_en : room.name;
  const second = _isEnglish() ? room.name    : room.name_en;
  return _safeLabel(first) || _safeLabel(second) || _safeLabel(room.id) || "-";
}

/** Read a CSS custom property from :root (never reads user data). */
function _css(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

/** Create and append an SVG element with given attributes. */
function _el(tag, attrs, parent) {
  const e = parent
    ? parent.ownerDocument.createElementNS(NS, tag)
    : document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v));
  if (parent) parent.appendChild(e);
  return e;
}

/** Compute pixel bounding box for a room (rect or cells). */
function _roomBounds(room) {
  if (room.rect) {
    const [x0, y0, x1, y1] = room.rect;
    return { x: x0 * CELL, y: y0 * CELL, w: (x1 - x0 + 1) * CELL, h: (y1 - y0 + 1) * CELL };
  }
  if (Array.isArray(room.cells) && room.cells.length > 0) {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const [cx, cy] of room.cells) {
      x0 = Math.min(x0, cx); y0 = Math.min(y0, cy);
      x1 = Math.max(x1, cx); y1 = Math.max(y1, cy);
    }
    return { x: x0 * CELL, y: y0 * CELL, w: (x1 - x0 + 1) * CELL, h: (y1 - y0 + 1) * CELL };
  }
  return null;
}

/** CSS colour for a status string. */
function _statusColor(s) {
  if (s === "ok")                  return _css("--ok");
  if (s === "warn")                return _css("--warn");
  if (s === "down" || s === "lost") return _css("--down");
  return _css("--unknown");  // grey for unrecognized / unknown status (FX-60)
}

/**
 * Infer device type for icon display.
 * Priority: setDeviceTypes feed → ID prefix heuristic → probe.type heuristic → "pc".
 * This is viewer-side only; floor.json v1 has no `kind` field (A-67/A-93).
 */
function _deviceType(deviceId, probe) {
  if (_deviceTypes.has(deviceId)) return _deviceTypes.get(deviceId);
  const id = deviceId.toLowerCase();
  if (id.startsWith("sw-")      || id.startsWith("switch-"))  return "switch";
  if (id.startsWith("srv-")     || id.startsWith("server-"))  return "server";
  if (id.startsWith("ap-"))                                    return "ap";
  if (id.startsWith("pc-"))                                    return "pc";
  if (id.startsWith("printer-") || id.startsWith("prn-"))     return "printer";
  if (id.startsWith("cam-")     || id.startsWith("camera-"))  return "camera";
  if (probe && probe.type === "snmp") return "switch";
  return "pc"; // generic fallback
}

/** Append line-art icon paths into a parent SVG element. */
function _iconPaths(parent, type, stroke, strokeWidth) {
  const paths = ICONS[type] || ICONS.pc;
  for (const d of paths) {
    _el("path", {
      d, fill: "none", stroke, "stroke-width": strokeWidth,
      "stroke-linecap": "round", "stroke-linejoin": "round",
    }, parent);
  }
}

// ---------------------------------------------------------------------------
// SVG floor drawing
// ---------------------------------------------------------------------------

/** Draw black ground + grid pattern into SVG defs and background rects. */
function _drawBackground(svg, maxX, maxY) {
  const defs = _el("defs", {}, svg);
  // Ground grid pattern (subtle lines on black)
  const gp = _el("pattern", { id: "fmgrid", width: CELL, height: CELL,
                               patternUnits: "userSpaceOnUse" }, defs);
  _el("path", { d: `M${CELL} 0H0V${CELL}`, fill: "none",
                stroke: P_GRID, "stroke-width": 1 }, gp);
  // Room floor pattern (navy fill + faint grid)
  const fp = _el("pattern", { id: "fmfloor", width: CELL, height: CELL,
                               patternUnits: "userSpaceOnUse" }, defs);
  _el("rect", { width: CELL, height: CELL, fill: P_FLOOR }, fp);
  _el("path", { d: `M${CELL} 0H0V${CELL}`, fill: "none",
                stroke: P_FGRID, "stroke-width": 0.5 }, fp);
  // Ground: solid black then grid overlay
  _el("rect", { x: -1000, y: -1000, width: maxX + 2000, height: maxY + 2000,
                fill: P_GROUND }, svg);
  _el("rect", { x: -1000, y: -1000, width: maxX + 2000, height: maxY + 2000,
                fill: "url(#fmgrid)" }, svg);
}

/** Draw navy room floors + status overlays. */
// Floor fills by kind (§5.3 schema v1 extension).
// outdoor/stairs use a lighter translucent fill to distinguish from interior rooms.
const P_FLOOR_OUTDOOR  = "rgba(14,31,143,.40)"; // lighter navy for terraces/outdoor
const P_FLOOR_STAIRS   = "rgba(60,80,160,.55)"; // brighter tint for stairs

function _roomFill(room) {
  const kind = room.kind || "room";
  if (kind === "outdoor")  return P_FLOOR_OUTDOOR;
  if (kind === "stairs")   return P_FLOOR_STAIRS;
  if (kind === "corridor") return "url(#fmfloor)"; // same as default
  return "url(#fmfloor)";
}

const P_STAIR = "#22c55e"; // green steps, as in the approved prototype

/** Green tread lines + direction arrow inside a stairs room (prototype style). */
function _drawStairSteps(svg, b) {
  for (let x = b.x + 8; x < b.x + b.w - 4; x += 10)
    _el("line", { x1: x, y1: b.y + 6, x2: x, y2: b.y + b.h - 6,
                  stroke: P_STAIR, "stroke-width": 2 }, svg);
}

/**
 * Build a lookup map: "cx,cy" → roomId for all cells rooms.
 * Used by _drawWalls to find which room (if any) owns each neighbouring cell.
 */
function _buildCellMap() {
  const map = new Map(); // "x,y" → roomId
  for (const [id, room] of _rooms) {
    if (!Array.isArray(room.cells)) continue;
    for (const [cx, cy] of room.cells) map.set(`${cx},${cy}`, id);
  }
  return map;
}

/**
 * Draw floor fill for a cells-shaped room as individual CELL×CELL rects.
 * WHY individual rects: the room may be L-shaped, corridor, or any polygon;
 * a bounding-box rect would fill space belonging to other rooms.
 */
function _drawCellsFill(svg, room, fill) {
  for (const [cx, cy] of room.cells) {
    _el("rect", { x: cx * CELL, y: cy * CELL, width: CELL, height: CELL, fill }, svg);
    if (room.kind === "stairs") {
      const b = { x: cx * CELL, y: cy * CELL, w: CELL, h: CELL };
      _drawStairSteps(svg, b);
    }
  }
}

/**
 * Draw status overlay for a cells-shaped room as individual CELL×CELL rects.
 * Each cell gets its own overlay so only room cells are tinted.
 */
function _drawCellsOverlay(svg, room, color, blink) {
  for (const [cx, cy] of room.cells) {
    const ov = _el("rect", {
      x: cx * CELL + 1, y: cy * CELL + 1,
      width: CELL - 2, height: CELL - 2,
      fill: color, "fill-opacity": 0.45,
    }, svg);
    if (blink) ov.setAttribute("class", "blink");
  }
}

/**
 * Draw walls for cells-shaped rooms as SVG path segments.
 * A wall segment is drawn on every edge between:
 *   - two cells that belong to DIFFERENT rooms, OR
 *   - a room cell and an empty (outside) cell.
 * WHY edge-based: the prototype shows walls only on room boundaries,
 * not inside a room.  Bounding-box outlines would draw walls through corridors
 * and L-shaped rooms.
 */
function _drawCellsWalls(svg, cellMap) {
  const segs = [];
  const DX = [0, 1, 0, -1]; // N E S W
  const DY = [-1, 0, 1, 0];
  // Edge offsets for each of the 4 directions (ax,ay → bx,by in pixel space).
  // The wall sits on the shared edge between (cx,cy) and its neighbour.
  // Direction 0 (N): top edge of cell
  // Direction 1 (E): right edge of cell
  // Direction 2 (S): bottom edge of cell
  // Direction 3 (W): left edge of cell
  const edgeStart = [
    // N: top-left → top-right
    (cx, cy) => [cx * CELL, cy * CELL, (cx + 1) * CELL, cy * CELL],
    // E: top-right → bottom-right
    (cx, cy) => [(cx + 1) * CELL, cy * CELL, (cx + 1) * CELL, (cy + 1) * CELL],
    // S: bottom-left → bottom-right
    (cx, cy) => [cx * CELL, (cy + 1) * CELL, (cx + 1) * CELL, (cy + 1) * CELL],
    // W: top-left → bottom-left
    (cx, cy) => [cx * CELL, cy * CELL, cx * CELL, (cy + 1) * CELL],
  ];

  for (const [id, room] of _rooms) {
    if (!Array.isArray(room.cells)) continue;
    for (const [cx, cy] of room.cells) {
      for (let d = 0; d < 4; d++) {
        const nx = cx + DX[d];
        const ny = cy + DY[d];
        const neighbourRoom = cellMap.get(`${nx},${ny}`);
        // Draw wall when neighbour is outside or belongs to a different room.
        if (neighbourRoom === undefined || neighbourRoom !== id) {
          const [ax, ay, bx, by] = edgeStart[d](cx, cy);
          segs.push(`M${ax} ${ay}L${bx} ${by}`);
        }
      }
    }
  }
  if (segs.length > 0) {
    _el("path", {
      d: segs.join(""), fill: "none", stroke: P_WALL,
      "stroke-width": 3, "stroke-linecap": "square",
    }, svg);
  }
}

function _drawRooms(svg) {
  const cellMap = _buildCellMap();
  for (const [id, room] of _rooms) {
    const fill = _roomFill(room);
    if (Array.isArray(room.cells) && room.cells.length > 0) {
      _drawCellsFill(svg, room, fill);
    } else {
      const b = _roomBounds(room);
      if (!b) continue;
      // outdoor/stairs get a plain color fill; "room"/"corridor" use the repeating grid pattern.
      _el("rect", { x: b.x, y: b.y, width: b.w, height: b.h, fill }, svg);
      if (room.kind === "stairs") _drawStairSteps(svg, b);
    }
  }
  for (const [id, room] of _rooms) {
    const s = _statuses.get(id) || "unknown";
    if (s === "ok" || s === "unknown") continue;
    if (Array.isArray(room.cells) && room.cells.length > 0) {
      _drawCellsOverlay(svg, room, _statusColor(s), s === "down");
    } else {
      const b = _roomBounds(room);
      if (!b) continue;
      const overlay = _el("rect", { x: b.x + 1, y: b.y + 1,
                                     width: b.w - 2, height: b.h - 2,
                                     fill: _statusColor(s), "fill-opacity": 0.45 }, svg);
      if (s === "down") overlay.setAttribute("class", "blink");
    }
  }
}

/** Draw white wall outlines around each room.
 *
 * Rooms with a `cells` array are drawn with edge-based walls (walls only
 * on boundaries between different rooms or outside).  Rooms with a `rect`
 * get the classic bounding-box outline.
 */
function _drawWalls(svg) {
  const cellMap = _buildCellMap();
  // Cells-based walls (all rooms at once — one SVG path).
  _drawCellsWalls(svg, cellMap);
  if (_freeWalls.length) {
    const d = _freeWalls.map(([x0, y0, x1, y1]) =>
      `M${x0 * CELL} ${y0 * CELL}L${x1 * CELL} ${y1 * CELL}`).join("");
    // Same width as the room outlines, so a wall never sticks out past them.
    _el("path", { d, fill: "none", stroke: P_WALL, "stroke-width": 3,
                  "stroke-linecap": "square", class: "free-wall" }, svg);
  }
  // Rect-based walls (rooms that use the old rect format).
  for (const [, room] of _rooms) {
    if (Array.isArray(room.cells)) continue; // already handled above
    const b = _roomBounds(room);
    if (!b) continue;
    // Stroked rect matches the prototype wall-drawing approach.
    // P_WALL = "#ffffff" is always hardcoded, never from a CSS variable.
    _el("rect", { x: b.x, y: b.y, width: b.w, height: b.h,
                  fill: "none", stroke: P_WALL, "stroke-width": 3 }, svg);
  }
}

/**
 * Compute label anchor {lx, ly} for a room.
 * For cells-based rooms: use the widest row's y and horizontal centre so the
 * label avoids L-shaped corridor tops where device icons may sit (e.g., East
 * Hallway "eh" whose bbox top y=15 overlaps ap-press at pos=[34,15]).
 * For rect rooms: bounding-box centre-x, top y (unchanged behaviour).
 * Exported for unit testing.
 */
function _labelAnchor(room) {
  if (Array.isArray(room.cells) && room.cells.length > 0) {
    // Build per-row stats: count, minX, maxX.
    const rows = new Map(); // y → { count, minX, maxX }
    for (const [cx, cy] of room.cells) {
      const e = rows.get(cy);
      if (!e) rows.set(cy, { count: 1, minX: cx, maxX: cx });
      else { e.count++; e.minX = Math.min(e.minX, cx); e.maxX = Math.max(e.maxX, cx); }
    }
    // Pick widest row (most cells).  On a tie take the lower y (top-most row).
    let bestY = null, best = null;
    for (const [y, e] of rows) {
      if (!best || e.count > best.count || (e.count === best.count && y < bestY)) {
        bestY = y; best = e;
      }
    }
    const lx = (best.minX + best.maxX + 1) / 2 * CELL;
    // Vertically centre if the widest "row" is only one cell tall (tinyH).
    const ly = best.count <= 1 ? bestY * CELL + CELL / 2 + 4 : bestY * CELL + 14;
    return { lx, ly };
  }
  // Rect-based or fallback: bounding-box top.
  const b = _roomBounds(room);
  if (!b) return null;
  const tinyH = b.h <= CELL;
  return {
    lx: b.x + b.w / 2,
    ly: tinyH ? b.y + b.h / 2 + 4 : b.y + 14,
  };
}

/** Draw room name labels on the floor plan.
 *  Labels sit in the top band of each room (top 20 px) so device badges
 *  placed below them do not collide. */
/**
 * How much to enlarge names and markers: 1 up to 42 cells across (the shipped
 * floors), larger for fine grids such as traced pictures, which are shrunk more
 * to fit the screen.
 */
function _markerScale() {
  let x0 = Infinity, x1 = -Infinity;
  for (const [, room] of _rooms) {
    const b = _roomBounds(room);
    if (!b) continue;
    x0 = Math.min(x0, b.x);
    x1 = Math.max(x1, b.x + b.w);
  }
  return Number.isFinite(x0) ? Math.max(1, (x1 - x0) / CELL / 42) : 1;
}

function _drawLabels(svg) {
  const k = _markerScale();
  for (const [, room] of _rooms) {
    const b = _roomBounds(room);
    if (!b) continue;
    const size = b.w < 3 * CELL ? 10 : 12;
    const anc  = _labelAnchor(room);
    if (!anc) continue;
    const t = _el("text", {
      x: anc.lx,
      y: anc.ly + (k - 1) * 10,
      "text-anchor": "middle",
      fill: P_LABEL,
      "font-size": size * k,
      "font-weight": 700,
      "paint-order": "stroke",
      stroke: P_LBGND,
      "stroke-width": 3 * k,
      "font-family": "Inter, Noto Sans Thai, Segoe UI, sans-serif",
    }, svg);
    // T-09d: current language first, then the other name, then room.id (FX-70).
    t.textContent = _roomTableLabel(room);
  }
}

/**
 * Draw door markers as yellow rectangles on the floor plan.
 * "h" door at [x,y]: horizontal opening on the top edge of floor cell (x,y)
 *   → drawn as a small yellow bar straddling that horizontal wall line.
 * "v" door at [x,y]: vertical opening on the left edge of floor cell (x,y)
 *   → drawn as a small yellow bar straddling that vertical wall line.
 * Color is always #f5c518 (yellow) — plan color, never from CSS theme variables.
 */
const P_DOOR = "#f5c518"; // yellow door marker — always fixed, not theme-dependent
const DOOR_LONG  = CELL * 0.6; // length of the door bar along the wall
const DOOR_SHORT = 4;           // thickness of the door bar across the wall

function _drawDoors(svg) {
  if (!_doors.length) return;
  for (const door of _doors) {
    if (!Array.isArray(door) || door.length !== 3) continue;
    const [fx, fy, dir] = door;
    // Convert floor cell coords to SVG pixel coords
    const cellX = fx * CELL;
    const cellY = fy * CELL;
    let rx, ry, rw, rh;
    if (dir === "h") {
      // Top edge of cell (fx,fy): horizontal wall at y = fy * CELL
      rx = cellX + CELL / 2 - DOOR_LONG / 2;
      ry = cellY - DOOR_SHORT / 2;
      rw = DOOR_LONG;
      rh = DOOR_SHORT;
    } else {
      // Left edge of cell (fx,fy): vertical wall at x = fx * CELL
      rx = cellX - DOOR_SHORT / 2;
      ry = cellY + CELL / 2 - DOOR_LONG / 2;
      rw = DOOR_SHORT;
      rh = DOOR_LONG;
    }
    _el("rect", { x: rx, y: ry, width: rw, height: rh,
                  fill: P_DOOR, rx: 1, ry: 1 }, svg);
  }
}

/** Draw device badges with status colour, icon, and ID label.
 *  Badge placement: if the device cell falls in the room title band (top 22 px),
 *  nudge the drawn badge down for rendering only — data is unchanged.
 *  Label placement: 10.5 px white text with navy halo, to the right of the badge.
 *  Labels that would overlap the room title band or a previously placed label are
 *  suppressed; they remain accessible via the <title> tooltip and the device table. */
/** Centre of a device marker: its grid cell, moved below the room's title if needed. */
function _markerCentre(dev, k) {
  const cx = dev.pos[0] * CELL + CELL / 2;
  let cy = dev.pos[1] * CELL + CELL / 2;
  const box = dev.room ? _roomBounds(_rooms.get(dev.room)) : null;
  const clear = box ? box.y + (22 + 10) * k : 0;   // title band + marker radius
  if (box && cy < clear) cy = clear + 2;           // 2 px breathing room
  return [cx, cy];
}

/**
 * Connections to draw.  Recorded ones come from the floor.  On the user's own
 * floor a device with an address and no recorded connection is shown as reached
 * through the floor's only router when both share a /24: an assumption, drawn
 * dashed, never saved and never used to explain an outage.
 * @returns {Array<{from: string, to: string, assumed: boolean}>}
 */
function _connections() {
  const lines = _links.map((l) => ({ from: l.from, to: l.to, assumed: false }));
  if (!_ownMode) return lines;
  const routers = Array.from(_devices.keys())
    .filter((id) => _deviceTypes.get(id) === "router" && _addresses.has(id));
  if (routers.length !== 1) return lines;
  const router = routers[0];
  const net = (id) => String(_addresses.get(id) || "").split(".").slice(0, 3).join(".");
  const recorded = new Set(_links.flatMap((l) => [l.from, l.to]));
  for (const id of _devices.keys()) {
    if (id === router || recorded.has(id) || !_addresses.has(id)) continue;
    if (net(id) === net(router)) lines.push({ from: router, to: id, assumed: true });
  }
  return lines;
}

/** A line is as bad as the worse of its two ends. */
function _lineStatus(a, b) {
  const both = [_statuses.get(a) || "unknown", _statuses.get(b) || "unknown"];
  return ["down", "lost", "warn", "unknown"].find((s) => both.includes(s)) || "ok";
}

const LINK_RANK = { ok: 0, unknown: 1, warn: 2, lost: 3, down: 3 };

/** The floor's size in cells, from its rooms and free walls. */
function _floorCells() {
  let width = 0, height = 0;
  for (const [, room] of _rooms) {
    const b = _roomBounds(room);
    if (b) { width = Math.max(width, (b.x + b.w) / CELL); height = Math.max(height, (b.y + b.h) / CELL); }
  }
  for (const [x0, y0, x1, y1] of _freeWalls) {
    width = Math.max(width, x0, x1);
    height = Math.max(height, y0, y1);
  }
  return { width: Math.ceil(width), height: Math.ceil(height) };
}

function _drawLinks(svg) {
  const k = _markerScale();
  const known = _connections()
    .map((l) => ({ ...l, status: _lineStatus(l.from, l.to) }))
    .filter((l) => {
      const a = _devices.get(l.from);
      const b = _devices.get(l.to);
      return a && b && a.pos && b.pos && a.pos.length === 2 && b.pos.length === 2;
    });
  const shown = _linkShow === "off" ? []
    : _linkShow === "problem" ? known.filter((l) => ["warn", "down", "lost"].includes(l.status))
    : known;
  const size = _floorCells();
  let walls = null;
  // The worst lines are drawn last, so they stay on top where lines share a wall.
  const ordered = shown.map((line, i) => ({ line, i }))
    .sort((p, q) => LINK_RANK[p.line.status] - LINK_RANK[q.line.status]);
  for (const { line, i } of ordered) {
    const from = _markerCentre(_devices.get(line.from), k);
    const to = _markerCentre(_devices.get(line.to), k);
    const key = `${from}|${to}`;
    let route = _routes.get(key);
    if (!route) {
      if (!walls) walls = wallEdges(_rooms.values(), _freeWalls);
      route = routeThroughWalls(walls, [from[0] / CELL, from[1] / CELL], [to[0] / CELL, to[1] / CELL], size);
      _routes.set(key, route);
    }
    // Lines sharing a wall run side by side instead of hiding one another.
    const shift = ((i % 5) - 2) * 2.4 * k;
    const points = route.map(([x, y]) => `${x * CELL + shift},${y * CELL + shift}`).join(" ");
    const width = (line.assumed ? 1.6 : 2.2) * k;
    const common = { points, fill: "none", "stroke-linejoin": "round", "stroke-linecap": "round" };
    _el("polyline", { ...common, stroke: "#ffffff", "stroke-width": width + 1.8 * k,
                      class: "link-casing" }, svg);
    const el = _el("polyline", {
      ...common, stroke: _statusColor(line.status), "stroke-width": width,
      "stroke-dasharray": line.assumed ? `${5 * k} ${4 * k}` : "none",
      class: "link " + line.status + (line.assumed ? " assumed" : ""),
    }, svg);
    const tip = document.createElementNS(NS, "title");
    tip.textContent = `${line.from} → ${line.to}`
      + (line.assumed ? " (" + _tr("map.key_assumed", "assumed") + ")" : ""); // textContent — safe
    el.appendChild(tip);
  }
  _showLinkKeys(known, shown);
}

/** The key shows only the kinds of line on screen, and says why there are none. */
function _showLinkKeys(known, shown) {
  for (const [id, assumed] of [["keyLink", false], ["keyAssumed", true]]) {
    const key = document.getElementById(id);
    if (key) key.hidden = !shown.some((l) => l.assumed === assumed);
  }
  const none = document.getElementById("linkNone");
  if (!none) return;
  none.hidden = _linkShow === "off" || shown.length > 0;
  if (!none.hidden) _setKeyText(none, known.length ? "map.links_no_problem" : "map.links_none");
}

/** The filter above the map.  Pages without it (the classic viewer) show every line. */
function _wireLinkFilter() {
  const buttons = typeof document.querySelectorAll === "function"
    ? Array.from(document.querySelectorAll("#linkFilter [data-links]")) : [];
  if (!buttons.length) return;
  const choices = buttons.map((b) => b.getAttribute("data-links"));
  let stored = "";
  try { stored = localStorage.getItem("vissanic-map-links") || ""; } catch (_e) { /* storage blocked */ }
  const pick = (value) => {
    _linkShow = value;
    buttons.forEach((b) => b.setAttribute("aria-pressed", String(b.getAttribute("data-links") === value)));
  };
  pick(choices.includes(stored) ? stored : "off");      // hidden until asked for
  buttons.forEach((button) => button.addEventListener("click", () => {
    pick(button.getAttribute("data-links"));
    try { localStorage.setItem("vissanic-map-links", _linkShow); } catch (_e) { /* storage blocked */ }
    if (_rooms.size) _safeRender();
  }));
}

function _drawDevices(svg) {
  const BADGE_R    = 10;   // badge circle radius (px in SVG units)
  const k = _markerScale();
  const TITLE_BAND = 22 * k;   // top N px of each room reserved for the room title
  const CHAR_W     = 5.4 * k;  // estimated px per character at 10.5 px font size
  const LABEL_H    = 14 * k;   // approximate label bounding-box height

  /** Placed label bounding boxes for inter-label collision detection. */
  const placed = []; // [{x1, y1, x2, y2}]

  function overlaps(ax1, ay1, ax2, ay2) {
    return placed.some(b => ax1 < b.x2 && ax2 > b.x1 && ay1 < b.y2 && ay2 > b.y1);
  }

  for (const [id, dev] of _devices) {
    if (!dev.pos || dev.pos.length !== 2) continue;

    // Draw position only — data unchanged.
    const [cx, cy] = _markerCentre(dev, k);

    const s    = _statuses.get(id) || "ok";
    const lost = s === "lost";

    // Highlight ring for selected alert.
    if (_selected === id) {
      _el("circle", { cx, cy, r: 16 * k, fill: "none",
                      stroke: P_WALL, "stroke-width": 2, "stroke-dasharray": "4 3" }, svg);
    }

    // data-device + tabindex: app-mac.js shows IP/MAC for the marker pointed at or focused.
    const g = _el("g", { role: "button", tabindex: "0", "data-device": id, "aria-label": id + " " + s }, svg);
    if (s === "down" || lost) g.setAttribute("class", "blink");
    // Enlarge the whole marker around its own centre on fine grids.
    if (k > 1) g.setAttribute("transform", `translate(${cx * (1 - k)} ${cy * (1 - k)}) scale(${k})`);

    // Tooltip (browser native, also covers suppressed labels) — textContent only.
    const tip = document.createElementNS(NS, "title");
    tip.textContent = id + (s !== "ok" ? " — " + s : ""); // textContent — safe
    g.appendChild(tip);

    // Untrusted zone: a dashed ring around the badge (T-14).
    if (_zoneOf(dev) === "untrusted") {
      _el("circle", { cx, cy, r: BADGE_R + 4, fill: "none", stroke: "#f59e0b", "stroke-width": 2.5, "stroke-dasharray": "3 2" }, g);
      tip.textContent += " — " + (dev.zone || "");
    }

    // Badge circle.
    _el("circle", { cx, cy, r: BADGE_R,
                    fill: _statusColor(s), stroke: "#ffffff", "stroke-width": 1.5,
                    "stroke-dasharray": lost ? "3 2" : "none" }, g);

    // A finding from the last Device Audit: a square flag at the lower right corner (T-33).
    const flag = _auditFlags.get(id);
    if (flag && flag !== "info") {
      _el("rect", { x: cx + 4, y: cy + 4, width: 10, height: 10, rx: 2, fill: flag === "high" ? "#dc2626" : flag === "medium" ? "#f59e0b" : "#64748b",
                    stroke: "#ffffff", "stroke-width": 1 }, g);
      const bang = _el("text", { x: cx + 9, y: cy + 12.5, "text-anchor": "middle", "font-size": 8, "font-weight": 800, fill: "#ffffff" }, g);
      bang.textContent = "!"; // textContent — safe
      tip.textContent += " — audit: " + flag;
    }

    // Line-art icon, scaled to fit inside the badge.
    const ig = _el("g", {
      transform: `translate(${cx - 6} ${cy - 6}) scale(${12 / 24})`,
    }, g);
    _iconPaths(ig, _deviceType(id, dev.probe), "#ffffff", 2);

    // "?" tag for lost/missing devices.
    if (lost) {
      _el("circle", { cx: cx + 8, cy: cy - 8, r: 5, fill: "#ffffff" }, g);
      const q = _el("text", {
        x: cx + 8, y: cy - 5,
        "text-anchor": "middle", "font-size": 8, "font-weight": 800,
        fill: "#dc2626",
      }, g);
      q.textContent = "?"; // textContent — safe
    }

    // --- Device ID label ---
    // Label sits to the right of the badge at the same vertical centre.
    const lx = cx + (BADGE_R + 3) * k;   // left edge of label on the plan
    const ly = cy + 4;                    // baseline (≈ vertical centre of text)
    const lw = id.length * CHAR_W + 2;   // estimated label width (+2 margin)
    const lx2 = lx + lw;
    const ly1 = cy - LABEL_H / 2;
    const ly2 = cy + LABEL_H / 2;

    // Suppress the label if it would overlap the room's title band.
    let suppressLabel = false;
    if (dev.room) {
      const rb = _roomBounds(_rooms.get(dev.room));
      if (rb) {
        const titleBandY2 = rb.y + TITLE_BAND;
        const inTitleBandX = lx < rb.x + rb.w && lx2 > rb.x;
        if (inTitleBandX && ly1 < titleBandY2) suppressLabel = true;
      }
    }

    // Suppress if it overlaps a previously placed label.
    if (!suppressLabel && overlaps(lx, ly1, lx2, ly2)) suppressLabel = true;

    if (!suppressLabel) {
      // Record this label's box before drawing.
      placed.push({ x1: lx, y1: ly1, x2: lx2, y2: ly2 });
      const lbl = _el("text", {
        x: cx + BADGE_R + 3, y: ly,      // inside the (possibly scaled) marker group
        "text-anchor": "start",
        fill: "#ffffff",
        "font-size": 10.5,
        "font-weight": 500,
        "paint-order": "stroke",
        stroke: P_LBGND,
        "stroke-width": 2.5,
        "font-family": "Inter, Noto Sans Thai, Segoe UI, sans-serif",
      }, g);
      lbl.textContent = id; // textContent — safe, never innerHTML
    }
  }
}

/** Fit viewBox tightly around rooms with a small margin. */
function _fitViewBox(svg) {
  // WHY: use the real min corner — rooms may start at row/col 0 (e.g. a terrace), not at CELL
  const PAD = 24;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const [, room] of _rooms) {
    const b = _roomBounds(room);
    if (!b) continue;
    x0 = Math.min(x0, b.x); y0 = Math.min(y0, b.y);
    x1 = Math.max(x1, b.x + b.w); y1 = Math.max(y1, b.y + b.h);
  }
  if (!Number.isFinite(x0)) return;
  for (const [ax, ay, bx, by] of _freeWalls) {      // walls may stand outside rooms
    x0 = Math.min(x0, ax * CELL, bx * CELL); y0 = Math.min(y0, ay * CELL, by * CELL);
    x1 = Math.max(x1, ax * CELL, bx * CELL); y1 = Math.max(y1, ay * CELL, by * CELL);
  }
  svg.setAttribute("viewBox", `${x0 - PAD} ${y0 - PAD} ${x1 - x0 + 2 * PAD} ${y1 - y0 + 2 * PAD}`);
}

/** Clear and redraw the full floor plan SVG. */
function _drawPlan() {
  const svg = document.getElementById("plan");
  if (!svg) return;
  while (svg.firstChild) svg.removeChild(svg.firstChild);
  if (_rooms.size === 0) return;
  let maxX = 0, maxY = 0;
  for (const [, room] of _rooms) {
    const b = _roomBounds(room);
    if (b) { maxX = Math.max(maxX, b.x + b.w); maxY = Math.max(maxY, b.y + b.h); }
  }
  _drawBackground(svg, maxX, maxY);
  _drawRooms(svg);
  _drawWalls(svg);
  _drawDoors(svg);   // door markers above walls, below labels and badges
  _drawLinks(svg);   // under labels and badges
  _drawLabels(svg);
  _drawDevices(svg);
  _fitViewBox(svg);
}

// ---------------------------------------------------------------------------
// Icon legend (HTML, no innerHTML, DOM APIs only)
// ---------------------------------------------------------------------------

/** Build the "Device icons" legend overlay using DOM APIs. */
function _buildIconLegend() {
  const box = document.getElementById("iconLegend");
  if (!box) return;
  while (box.firstChild) box.removeChild(box.firstChild);

  const title = document.createElement("div");
  title.className = "t";
  title.textContent = "Device icons"; // textContent — safe
  box.appendChild(title);

  const present = new Set(_deviceTypes.values());
  for (const [type, label] of Object.entries(TYPE_EN)) {
    if (EXTRA_TYPES.has(type) && !present.has(type)) continue;
    const item = document.createElement("span");
    const sv = document.createElementNS(NS, "svg");
    sv.setAttribute("viewBox", "0 0 24 24");
    const c = document.createElementNS(NS, "circle");
    c.setAttribute("cx", 12); c.setAttribute("cy", 12); c.setAttribute("r", 12);
    c.setAttribute("fill", "#3b4cc0"); sv.appendChild(c);
    const ig = document.createElementNS(NS, "g");
    ig.setAttribute("transform", "translate(5 5) scale(0.5833)");
    sv.appendChild(ig);
    _iconPaths(ig, type, "#ffffff", 2.4);
    const t = document.createElement("span");
    t.textContent = label; // textContent — safe
    item.appendChild(sv); item.appendChild(t); box.appendChild(item);
  }
}

// ---------------------------------------------------------------------------
// Alert and device tables
// ---------------------------------------------------------------------------

/** Translated label for a status string. */
function _statusLabel(s) {
  // WHY "unknown" is translated too: a raw code in a Thai UI looks like a bug (FX-75).
  const fallback = { ok: "OK", warn: "Warning", down: "Down", lost: "Lost", unknown: "Unknown" };
  return Object.hasOwn(fallback, s) ? _tr("viewer.st_" + s, fallback[s]) : s;
}

/**
 * Build a table row using DOM createElement only (no innerHTML).
 * @param {Array<string|{text:string,cls:string}>} cells
 */
/**
 * Build a table row using DOM createElement only (no innerHTML).
 * @param {Array<string|{text:string,cls:string}>} cells
 *
 * FX-70: cells from our code are either:
 *   - a plain string (user-visible label, coerced through _safeLabel)
 *   - {text, cls} object — a status badge whose cls comes from our own code
 * The check "c !== null && typeof c === 'object' && 'cls' in c" ensures only
 * objects we construct with an explicit cls field get span treatment; any other
 * value (undefined, number, hostile object) is safely coerced to a string.
 * This makes it impossible for user data to inject a fake status span.
 */
function _makeRow(cells, rowClass) {
  const tr = document.createElement("tr");
  if (rowClass) tr.className = rowClass;
  for (const c of cells) {
    const td = document.createElement("td");
    if (c !== null && typeof c === "object" && "cls" in c) {
      // Status badge: cls is always from our own code, never user data.
      const span = document.createElement("span");
      span.className = c.cls;
      span.textContent = _safeLabel(c.text); // textContent — safe
      td.appendChild(span);
    } else {
      td.textContent = _safeLabel(c); // textContent — safe; coerces any type
    }
    tr.appendChild(td);
  }
  return tr;
}

/** Re-render alert table, sorted by severity (down > lost > warn). */
function _renderAlertTable() {
  const tb       = document.getElementById("alertRows");
  const emptyEl  = document.getElementById("alertEmpty");
  const countEl  = document.getElementById("alertCount");
  if (!tb) return;

  const alerts = [];
  // WHY rank has no "unknown" entry: unknown = offline/unread, not a real incident.
  // Offline greying + the WS banner already communicate the situation (coordinator note FX-75).
  // Flooding the alert table with 28+ "unknown" rows would hide real down/warn events.
  const rank = { down: 0, lost: 1, warn: 2 };
  for (const [id, room] of _rooms) {
    const s = _statuses.get(id) || "unknown";
    // FX-70: use _roomTableLabel so name:undefined/number/object falls back to name_en or id.
    // Skip ok and unknown — alert table is for real actionable statuses only.
    if (!(s in rank)) continue;
    alerts.push({ id, name: _roomTableLabel(room), room: "-", status: s });
  }
  for (const [id, dev] of _devices) {
    const s = _statuses.get(id) || "unknown";
    // Skip ok and unknown — unknown is shown via grey map + offline banner, not table rows.
    if (!(s in rank)) continue;
    // FX-70: use _roomTableLabel so non-string room.name shows as id/name_en instead of "".
    const rm = _rooms.has(dev.room)
      ? _roomTableLabel(_rooms.get(dev.room))
      : (dev.room || "-");
    alerts.push({ id, name: dev.id, room: rm, status: s });
  }
  alerts.sort((a, b) => (rank[a.status] ?? 3) - (rank[b.status] ?? 3));

  tb.replaceChildren();
  for (const a of alerts) {
    const sel = _selected === a.id;
    const tr = _makeRow(
      [a.name, a.room, { text: _statusLabel(a.status), cls: "st " + a.status }, "-"],
      "alert" + (sel ? " sel" : ""),
    );
    tr.tabIndex = 0;
    // FX-70: use _safeRender so a draw error shows the banner, not an uncaught throw.
    const toggle = () => { _selected = _selected === a.id ? "" : a.id; _safeRender(); };
    tr.addEventListener("click", toggle);
    tr.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); }
    });
    tb.appendChild(tr);
  }
  if (emptyEl) {
    // With no floor of one's own there is nothing to be quiet about.
    const nothing = _ownMode && !_devices.size;
    emptyEl.style.display = alerts.length || nothing ? "none" : "block";
    if (_ownMode && _devices.size) {
      // Never claim all is well while some device has not answered.
      const unsure = Array.from(_devices.keys())
        .some((id) => (_statuses.get(id) || "unknown") === "unknown");
      emptyEl.hidden = false;
      _setKeyText(emptyEl, unsure ? "map.own_some_unknown" : "map.own_quiet");
    }
  }
  if (countEl) countEl.textContent = _ownMode && !_devices.size ? "" : String(alerts.length); // textContent — safe
}

/** Re-render full device list. */
function _renderDeviceTable() {
  const dv = document.getElementById("devRows");
  if (!dv) return;
  dv.replaceChildren();
  for (const [id, dev] of _devices) {
    const s  = _statuses.get(id) || "ok";
    // FX-70: use _roomTableLabel so non-string room.name shows as id/name_en.
    const rm = _rooms.has(dev.room)
      ? _roomTableLabel(_rooms.get(dev.room))
      : (dev.room || "-");
    dv.appendChild(_makeRow([dev.id, rm, { text: _statusLabel(s), cls: "st " + s }]));
  }
}

/** Update KPI counters and summary chip. */
function _updateKpis() {
  // FX-60: the "rooms down" KPI (kpiDown) counts rooms in "down" state only.
  // Device down is a separate device-side unavailability, counted with devDown.
  // FX-75: "unknown" is not counted as ok (kpiOk should be 0 when offline).
  let roomDown = 0, devDown = 0, lost = 0, warn = 0, ok = 0;
  for (const [id] of _rooms) {
    const s = _statuses.get(id) || "unknown";
    if (s === "down")      roomDown++;
    else if (s === "warn") warn++;
  }
  for (const [id] of _devices) {
    const s = _statuses.get(id) || "unknown";
    if      (s === "lost") lost++;
    else if (s === "down") devDown++;
    else if (s === "warn") warn++;
    else if (s === "ok")   ok++;
    // "unknown" is intentionally not counted as ok (FX-75)
  }
  const set = (id, v) => {
    const el = document.getElementById(id);
    // textContent — safe.  "-" when there is no floor: zero would read as "all counted".
    if (el) el.textContent = _ownMode && !_devices.size ? "-" : String(v);
  };
  set("kpiDown", roomDown); set("kpiLost", lost + devDown); set("kpiWarn", warn); set("kpiOk", ok);

  const bad   = roomDown + lost + devDown;
  const sumEl = document.getElementById("summary");
  if (sumEl) {
    if (typeof sumEl.removeAttribute === "function") sumEl.removeAttribute("data-i18n");
    // WHY check ok > 0: when all statuses are "unknown" (offline or pre-snapshot)
    // bad=0 and ok=0 — show "—" rather than a misleading "all OK" (FX-75).
    if (bad > 0) {
      sumEl.textContent = `${_tr("viewer.sum_bad_prefix", "Down/lost:")} ${bad} `
        + _tr("viewer.sum_bad_suffix", "item(s)"); // textContent — safe
      sumEl.className   = "chip bad";
    } else if (ok > 0) {
      sumEl.textContent = _tr("viewer.sum_all_ok", "All OK"); // textContent — safe
      sumEl.className   = "chip";
    } else {
      sumEl.textContent = "—"; // unknown / no data yet — textContent safe
      sumEl.className   = "chip";
    }
  }
}

/** Full render: plan + tables + KPIs. */
function _render() {
  _drawPlan();
  _renderAlertTable();
  _renderDeviceTable();
  _updateKpis();
}

/**
 * Error-bounded render: show the error banner if _render() or _buildIconLegend()
 * throws instead of leaving the page blank.
 *
 * G-A24 (FX-68): _render calls _drawLabels which uses textContent on room.name.
 * AF §5.3 permits room.name to be any value.  An object whose toString/valueOf
 * are non-functions causes ToPrimitive to throw when setting textContent.
 * _safeLabel() guards the specific assignment, but _safeRender() is a second
 * layer for any other unexpected draw error so callers never need their own catch.
 */
function _safeRender(errorEl) {
  try {
    _render();
  } catch (err) {
    const el = errorEl || document.getElementById("loadError");
    if (el) {
      el.textContent = _tr("viewer.draw_error", "Could not draw the floor plan: ") + err.message;
      el.hidden = false;
    }
  }
}

// ---------------------------------------------------------------------------
// Bootstrap
// ---------------------------------------------------------------------------

/** Wire up UI controls and load the initial floor. */
function _init() {
  _wireLinkFilter();
  // Theme toggle.
  const btnTheme = document.getElementById("btnTheme");
  if (btnTheme) {
    btnTheme.addEventListener("click", () => {
      const root = document.documentElement;
      root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
      _safeRender(); // FX-70: use error boundary so a draw error shows banner, not uncaught throw.
    });
  }

  // Apply theme: URL ?theme= overrides system preference (useful for testing).
  const themeParam = new URLSearchParams(window.location.search).get("theme");
  if (themeParam === "light" || themeParam === "dark") {
    document.documentElement.dataset.theme = themeParam;
  } else if (matchMedia("(prefers-color-scheme: dark)").matches) {
    document.documentElement.dataset.theme = "dark";
  } else {
    document.documentElement.dataset.theme = "light";
  }

  // T-04d: read optional ?building= query param (takes precedence over ?floor=).
  const params       = new URLSearchParams(window.location.search);
  const buildingName = params.get("building");
  const floorName    = params.get("floor");

  // The app's map shows the user's own floors.  Sample floors only on request.
  const planEl = document.getElementById("plan");
  if (planEl && planEl.dataset && planEl.dataset.live) {
    const own = floorName !== null && USER_FLOOR_ID.test(floorName);
    if (buildingName === null && (floorName === null || own)) {
      _ownMode = true;
      const add = document.getElementById("ownNoteAdd");
      if (add) add.addEventListener("click", () => window.showView && window.showView("v-flr"));
      refreshOwnFloors(floorName || "");
      return;
    }
    const sample = document.getElementById("sampleNote");
    if (sample) sample.hidden = false;
  }

  if (buildingName !== null) {
    // Building mode: load building.json + show floor selector.
    loadBuilding(buildingName);
  } else if (floorName !== null && USER_FLOOR_ID.test(floorName)) {
    // A floor the user created: the strict id pattern is the allowlist.
    loadUserFloor(floorName);
  } else if (floorName !== null) {
    // FX-49: single-floor mode — look up in allowlist.
    const entry = FLOOR_ALLOWLIST[floorName];
    if (!entry) {
      const errorEl = document.getElementById("loadError");
      if (errorEl) {
        // textContent — safe, never innerHTML
        errorEl.textContent = _tr("viewer.unknown_floor_prefix", "Unknown floor: ") + floorName;
        errorEl.hidden = false;
      }
      return;
    }
    loadFloor(entry.cub, entry.json);
  } else {
    // No ?floor= or ?building= → load default fixture (backward compatible with existing tests).
    loadFloor("fixtures/office1.cub", "fixtures/office1.floor.json");
  }
}

/** Redraw every script-written label after the user switches language. */
function _onLangChange() {
  if (_buildingFloors.length) {
    _showFloorSelector(_buildingFloors);
    const entry = _buildingFloors[_currentFloorIdx];
    if (entry) _showFloorTitle(entry, _currentFloorIdx);
  }
  if (_rooms.size) _safeRender();
}
if (typeof document.addEventListener === "function") {
  document.addEventListener("vissanic:langchange", _onLangChange);
}

// Run after DOM is ready.
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", _init);
} else {
  _init();
}

// Export for Node tests that import viewer.js as a module.
export {
  setStatuses, setDeviceTypes, loadFloor, _statuses, _deviceTypes,
  _devices, _rooms,
  _labelAnchor,
  loadBuilding, switchFloor, BUILDING_ALLOWLIST,
  _buildingFloors, _floorStatusCache,
};
