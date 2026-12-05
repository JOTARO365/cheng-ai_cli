/**
 * app-zones.js — network zones: which zone this browser is in, the zones as set up, what the two zone detectors
 * found, and the access requests waiting for a person.  It also gives the floor plan the zone of each zone name
 * so that devices in an untrusted zone get a dashed ring.
 *
 * Read-only: approving an access request is done on the approvals page, never here.  A zone feature that has not
 * passed its environment test says so and is not shown as working.  Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const has = (key) => t(key) !== key;
  const EVERY_MS = 30000;

  let data = null;
  let note = null;
  let busy = false;
  let timer = null;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const trustPill = (trust) => pill(t("zn.trust_" + trust), trust === "trusted" ? "ok" : "warn");

  function problem(err) {
    const code = String(err.code || err.message || "").split(":")[0];
    return has("zn.err_" + code) ? t("zn.err_" + code) : code;
  }

  async function fetchZones() {
    return (await global.apiFetch("/api/v1/zones")).data;
  }

  function feedMap(found) {
    if (typeof global.setZones !== "function" || !found) return;
    const map = {};
    if (found.enabled) for (const z of found.zones) map[z.id] = z.trust;       // no rings while the feature is off
    global.setZones(map);
  }

  async function load(quiet) {
    if (busy) return;
    busy = true;
    if (!quiet) { note = null; draw(); }
    try {
      data = await fetchZones();
      feedMap(data);
      if (quiet) note = null;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  function statusCard() {
    const me = data.me;
    const box = el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, el("b", { textContent: t("zn.you") }), el("span", { textContent: me.zone }), trustPill(me.trusted ? "trusted" : "untrusted"),
        el("span", { className: "code", textContent: me.address || "-" })),
      el("div", { className: "mon-actions" }, el("b", { textContent: t("zn.feature") }),
        pill(data.enabled ? t("zn.on") : t("zn.off"), data.enabled ? "ok" : "warn")));
    if (!data.enabled) box.append(sub(t("zn.off_why")));
    box.append(sub(t("zn.limits")));
    return box;
  }

  function zonesCard() {
    const rows = data.zones.map((z) => el("div", { className: "row" }, el("div", { className: "grow" },
      el("div", { className: "mon-actions" }, el("b", { textContent: z.id }), trustPill(z.trust)),
      sub(z.cidrs.join(", ") || "-"),
      sub([z.vlan ? "VLAN " + z.vlan : "", z.ssid ? "SSID " + z.ssid : ""].filter(Boolean).join(" · ")))));
    return el("div", { className: "card job-card" }, el("b", { textContent: t("zn.zones") }),
      rows.length ? el("div", { className: "list" }, ...rows) : sub(t("zn.no_zones")));
  }

  function findingsCard() {
    const rows = data.findings.map((f) => el("div", { className: "row" }, el("div", { className: "grow" },
      el("div", { className: "mon-actions" }, pill(has("zn.kind_" + f.kind) ? t("zn.kind_" + f.kind) : f.kind, "down"), el("b", { textContent: f.subject }),
        f.count > 1 ? el("span", { textContent: "×" + f.count }) : ""),
      sub(f.summary))));
    return el("div", { className: "card job-card" }, el("b", { textContent: t("zn.findings") }),
      rows.length ? el("div", { className: "list" }, ...rows) : sub(t("zn.no_findings")));
  }

  function requestsCard() {
    const rows = data.requests.map((c) => el("div", { className: "row" }, el("div", { className: "grow" },
      el("div", { className: "mon-actions" }, pill(has("zn.status_" + c.status) ? t("zn.status_" + c.status) : c.status, c.status === "open" ? "warn" : "info"),
        pill(c.risk, "info"), el("span", { textContent: c.asked_by })),
      sub(c.sentence))));
    const open = el("button", { className: "btn", type: "button", textContent: t("zn.open_approvals"), onclick: () => {
      const tab = doc.querySelector('.feat[data-view="v-appr"]');
      if (tab) tab.click();
    } });
    return el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, el("b", { textContent: t("zn.requests") }), data.pending ? pill(String(data.pending), "warn") : "", open),
      rows.length ? el("div", { className: "list" }, ...rows) : sub(t("zn.no_requests")), sub(t("zn.requests_note")));
  }

  function draw() {
    const node = $("znCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) parts.push(statusCard(), requestsCard(), findingsCard(), zonesCard());
    node.replaceChildren(...parts);
  }

  function tick() {
    const view = $("v-zn");
    if (!view || view.hidden) { clearInterval(timer); timer = null; return; }
    load(true);
  }

  function show() {
    if (!$("znCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    load(false);
    if (!timer) timer = setInterval(tick, EVERY_MS);
  }

  // The plan wants the zones as soon as a floor is shown, whichever page is open.
  if (doc.addEventListener) {
    doc.addEventListener("vissanic:langchange", draw);
    doc.addEventListener("vissanic:floorloaded", () => { fetchZones().then(feedMap).catch(() => {}); });
  }
  global.zoneViews = { show };
})(window);
