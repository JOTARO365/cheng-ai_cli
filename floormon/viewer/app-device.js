/**
 * app-device.js — the page a QR code opens (T-27): `app.html#d=<device_id>`.  It shows the device, its open work orders, what fixed it before and
 * the notes people left on steps.  The address holds only the id; the data comes from the server after the sign-in and an IT role are checked.
 * The QR image is drawn by the server (an <img> of /api/v1/devices/<id>/qr.svg).  Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const has = (key) => t(key) !== key;
  const ID = /^[A-Za-z0-9_.:-]{1,64}$/;
  let deviceId = "";
  let data = null;
  let note = null;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const fromHash = () => { const m = /^#d=(.+)$/.exec(global.location.hash || ""); return m && ID.test(m[1]) ? m[1] : ""; };

  async function load() {
    note = null; data = null;
    try { data = (await global.apiFetch("/api/v1/devices/" + encodeURIComponent(deviceId) + "/page")).data; }
    catch (err) {
      const code = String(err.code || err.message || "").split(":")[0];
      note = has("dv.err_" + code) ? t("dv.err_" + code) : code;
    }
    draw();
  }

  function draw() {
    const node = doc.getElementById("dvCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg bad", role: "status", textContent: note }));
    if (data) {
      const d = data.device;
      parts.push(el("div", { className: "card job-card" }, el("b", { textContent: d.id }), sub(t("dv.room") + ": " + (d.room || "-") + (d.critical ? " · " + t("dv.critical") : "")),
        el("img", { src: "/api/v1/devices/" + encodeURIComponent(d.id) + "/qr.svg", alt: t("dv.qr_alt"), width: 160, height: 160 }), sub(t("dv.qr_note"))));
      parts.push(el("div", { className: "card job-card" }, el("b", { textContent: t("dv.orders") }),
        ...(data.orders.length ? data.orders.map((o) => sub(o.wo_id + " · " + o.status + " · " + o.summary)) : [sub(t("dv.none"))])));
      parts.push(el("div", { className: "card job-card" }, el("b", { textContent: t("dv.history") }),
        ...(data.cases.length ? data.cases.map((c) => sub(c.title + " — " + c.resolution + (c.status === "reviewed" ? "" : " (" + t("dv.not_reviewed") + ")"))) : [sub(t("dv.none"))]),
        ...(data.guides.length ? [el("b", { textContent: t("dv.guides") }), ...data.guides.map((g) => sub("#" + g.id + " " + g.title))] : [])));
      parts.push(el("div", { className: "card job-card" }, el("b", { textContent: t("dv.feedback") }),
        ...(data.feedback.length ? data.feedback.map((f) => sub(f.step_id + " · " + f.verdict + " · " + f.note)) : [sub(t("dv.none"))])));
    }
    node.replaceChildren(...parts);
  }

  function open() {
    deviceId = fromHash();
    if (!deviceId) return false;
    if (typeof global.showView === "function") global.showView("v-dvp");
    return true;
  }
  function show() {
    const id = fromHash() || deviceId;
    if (!id) return;
    deviceId = id;
    const badge = doc.getElementById("mockBadge");
    if (badge) badge.hidden = true;
    load();
  }

  global.addEventListener("hashchange", () => { if (open()) show(); });
  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
  global.deviceViews = { show, open };
  global.addEventListener("load", () => { if (open()) show(); });
})(window);
