/**
 * app-addresses.js — which hardware answers at each device's address: problems
 * (shared address, changed hardware, moved device) on the devices page and beside
 * the map, and IT's decision to accept new hardware.
 *
 * Security (D19): textContent / DOM APIs only.  The server checks every change.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const TIMEOUT_MS = 60000;
  const REFRESH_MS = 60000;

  let data = null;
  let note = null;           // {text(), bad}
  let busy = "";             // "check" or "find" while one runs
  let sure = "";             // device whose acceptance waits for a second click
  let timer = 0;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });

  function problem(err) {
    const code = String(err.code || err.message || "");
    for (const key of ["addr.err_" + code, "work.err_" + code]) {
      if (t(key) !== key) return t(key);
    }
    return code;
  }

  const LOOK = { shared: "down", changed: "warn", other_device: "warn", moved: "warn" };

  function sentence(device) {
    const f = device.finding;
    const parts = [t("addr.k_" + f.kind + "_about")];
    if (f.expected) parts.push(t("addr.was") + " " + f.expected);
    if (f.kind === "moved") parts.push(t("addr.now_at") + " " + f.found_ip);
    else parts.push(t("addr.heard") + " " + f.found);
    if (f.owner_name) parts.push(t("addr.belongs") + " " + f.owner_name);
    return parts.join(" · ");
  }

  async function run(kind, path, body) {
    if (busy) return;
    busy = kind;
    note = null;
    draw();
    try {
      const reply = await global.apiPost("/api/v1/addresses" + path, body || {}, { timeoutMs: TIMEOUT_MS });
      data = reply.data;
      if (kind !== "accept") {
        const count = reply.data.new;
        note = { text: () => (count ? t("addr.found_new") + " " + count : t("addr.nothing_new")), bad: false };
      }
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = "";
    draw();
  }

  function card(device) {
    const f = device.finding;
    const box = el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, pill(t("addr.k_" + f.kind), LOOK[f.kind] || "warn"),
        el("b", { textContent: device.name }), sub([device.ip, device.room, device.floor].filter(Boolean).join(" · "))),
      el("div", { textContent: sentence(device) }),
      sub(t("addr.todo_" + f.kind)));
    if (f.kind !== "moved" && data.can_accept) {
      const key = device.device_id;
      box.append(el("div", { className: "mon-actions" },
        button(t(sure === key ? "addr.accept_sure" : "addr.accept"), () => {
          if (sure !== key) { sure = key; draw(); return; }
          sure = "";
          run("accept", "/" + encodeURIComponent(key) + "/accept", { mac: f.found });
        })));
    }
    return box;
  }

  function table(rows) {
    const body = el("tbody", {}, ...rows.map((d) => el("tr", {},
      el("td", { textContent: d.name }), el("td", { className: "mono", textContent: d.ip || "-" }),
      el("td", { className: "mono", textContent: d.mac || "-" }),
      el("td", {}, d.finding ? pill(t("addr.k_" + d.finding.kind), LOOK[d.finding.kind] || "warn")
        : sub(t("addr.s_" + d.state))))));
    const head = el("tr", {}, ...["table.device", null, "addr.mac", "table.status"]
      .map((key) => el("th", { textContent: key ? t(key) : "IP" })));
    return el("div", { className: "card" }, el("div", { className: "tscroll" },
      el("table", {}, el("thead", {}, head), body)));
  }

  function drawDevices() {
    const node = $("devAddresses");
    if (!node) return;
    const check = button(t(busy === "check" ? "addr.working" : "addr.check"), () => run("check", "/check"));
    const find = button(t(busy === "find" ? "addr.working" : "addr.find"), () => run("find", "/find"));
    check.disabled = find.disabled = Boolean(busy);
    const parts = [el("div", { className: "mon-actions" }, el("b", { textContent: t("addr.title") }), check, find),
      sub(t("addr.limits"))];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) {
      parts.push(...data.devices.filter((d) => d.finding).map(card));
      parts.push(data.devices.length ? table(data.devices) : sub(t("addr.none")));
    }
    node.replaceChildren(...parts);
  }

  function drawMap() {
    const node = $("mapAddresses");
    if (!node) return;
    const bad = data ? data.devices.filter((d) => d.finding) : [];
    if (!bad.length) { node.replaceChildren(); return; }
    node.replaceChildren(el("div", { className: "card job-card" },
      el("b", { textContent: t("addr.attention") + " (" + bad.length + ")" }),
      ...bad.map((d) => el("div", { className: "prn-line" },
        el("div", { textContent: d.name + " · " + d.ip }),
        el("div", { className: "mon-actions" }, pill(t("addr.k_" + d.finding.kind), LOOK[d.finding.kind] || "warn"))))));
  }

  function draw() {
    drawDevices();
    drawMap();
  }

  async function load() {
    try {
      ({ data } = await global.apiFetch("/api/v1/addresses"));
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  function devices() {
    note = null;
    sure = "";
    load();
  }

  function map() {
    const view = $("v-map");
    if (!view) return;
    global.clearInterval(timer);
    timer = global.setInterval(() => {
      if (view.hidden) global.clearInterval(timer);
      else load();
    }, REFRESH_MS);
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.addressViews = { devices, map };
})(window);
