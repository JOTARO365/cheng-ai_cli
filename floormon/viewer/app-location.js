/**
 * app-location.js — "devices that moved": machines that came back without notice and need a room, places people reported by
 * scanning the code at a wall socket (waiting for IT to confirm), places IT announced, and the scans of the last hours.
 *
 * Only an IT administrator announces or confirms.  The page shows device ids and rooms only, never a person.  A place that
 * somebody reported or IT announced is labelled until it is confirmed.  Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const has = (key) => t(key) !== key;
  const EVERY_MS = 15000;

  let data = null;
  let note = null;
  let busy = false;
  let timer = null;
  let me = "";

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const when = (iso) => (iso ? new Date(iso).toLocaleString(global.getLang ? global.getLang() : undefined, { dateStyle: "short", timeStyle: "short" }) : "-");

  function problem(err) {
    const code = String(err.code || err.message || "").split(":")[0];
    return has("loc.err_" + code) ? t("loc.err_" + code) : code;
  }

  async function load(quiet) {
    if (busy) return;
    busy = true;
    if (!quiet) { note = null; draw(); }
    try {
      data = (await global.apiFetch("/api/v1/locations")).data;
      if (quiet) note = null;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  async function confirm(deviceId, room) {
    busy = true;
    try {
      await global.apiFetch("/api/v1/locations/" + encodeURIComponent(deviceId) + "/confirm", { method: "POST", body: JSON.stringify(room ? { room } : {}) });
      note = { text: () => t("loc.done"), bad: false };
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    await load(true);
  }

  function ask(deviceId) {
    const input = el("input", { type: "text", maxLength: 64, placeholder: t("loc.room_placeholder") });
    return el("span", {}, input, el("button", { className: "btn primary", type: "button", disabled: busy, textContent: t("loc.choose_room"), onclick: () => { if (input.value.trim()) confirm(deviceId, input.value.trim()); } }));
  }

  const isAdmin = () => me === "it_admin";

  function unlocatedCard() {
    const rows = data.unlocated.map((f) => el("div", { className: "row" }, el("div", { className: "grow" },
      el("div", { className: "mon-actions" }, pill(t("loc.state_found_unlocated"), "warn"), el("b", { textContent: f.device_id }), el("span", { textContent: when(f.since) })),
      sub(t("loc.unlocated_hint")), isAdmin() ? ask(f.device_id) : "")));
    return el("div", { className: "card job-card" }, el("b", { textContent: t("loc.unlocated") }), rows.length ? el("div", { className: "list" }, ...rows) : sub(t("loc.none_unlocated")));
  }

  function toConfirmCard() {
    const rows = data.to_confirm.map((r) => el("div", { className: "row" }, el("div", { className: "grow" },
      el("div", { className: "mon-actions" }, pill(t("loc.source_" + r.source), "info"), el("b", { textContent: r.device_id }), el("span", { textContent: r.location_id }),
        has("loc.sure_" + r.confidence) ? el("span", { textContent: t("loc.sure_" + r.confidence) }) : "",
        isAdmin() ? el("button", { className: "btn primary", type: "button", disabled: busy, textContent: t("loc.confirm"), onclick: () => confirm(r.device_id, "") }) : ""),
      sub(r.expires_ts ? t("loc.until") + " " + when(r.expires_ts) : t("loc.waits_for_it")))));
    return el("div", { className: "card job-card" }, el("b", { textContent: t("loc.to_confirm") }), rows.length ? el("div", { className: "list" }, ...rows) : sub(t("loc.none_to_confirm")));
  }

  function scansCard() {
    const rows = data.scans.map((s) => sub(when(s.at) + " · " + s.outlet + " → " + s.room + " · " + (has("loc.scan_" + s.result) ? t("loc.scan_" + s.result) : s.result)));
    return el("div", { className: "card job-card" }, el("b", { textContent: t("loc.scans") }), rows.length ? el("div", { className: "list" }, ...rows) : sub(t("loc.none_scans")),
      sub(t("loc.window") + " " + data.window_sec + " " + t("loc.seconds")), sub(t("loc.limits")));
  }

  function draw() {
    const node = $("locCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) parts.push(unlocatedCard(), toConfirmCard(), scansCard());
    node.replaceChildren(...parts);
  }

  function tick() {
    const view = $("v-loc");
    if (!view || view.hidden) { clearInterval(timer); timer = null; return; }
    load(true);
  }

  async function show() {
    if (!$("locCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    try { me = ((await global.apiFetch("/api/v1/auth/me")).data || {}).role || ""; } catch (err) { me = ""; }
    load(false);
    if (!timer) timer = setInterval(tick, EVERY_MS);
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
  global.locationViews = { show };
})(window);
