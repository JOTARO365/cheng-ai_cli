/**
 * app-ip.js — "IP overview": what the last scan of the local network saw, beside
 * the floor plans.  It only shows; IT can say which machines are static or DHCP.
 *
 * Security (D19): textContent / DOM APIs only.  The server checks every change.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const TIMEOUT_MS = 60000;
  const FILTERS = ["all", "unregistered", "dup", "unknown"];
  const LOOK = { registered: "ok", unregistered: "warn", dup: "down", changed: "warn", moved: "warn" };

  let data = null;
  let note = null;           // {text(), bad}
  let busy = false;
  let filter = "all";
  let picked = 0;
  let drafted = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const cell = (text, look) => el("td", { textContent: text, className: look || "" });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });
  const typeName = (kind) => (kind ? t("floor.type_" + kind) : "—");
  const nameOf = (row) => row.name || t("ip.no_name");

  function problem(err) {
    const code = String(err.code || err.message || "");
    return t("ip.err_" + code) !== "ip.err_" + code ? t("ip.err_" + code) : code;
  }

  async function send(path, body) {
    if (busy) return;
    busy = true;
    note = null;
    draw();
    try {
      ({ data } = await global.apiPost("/api/v1/ip" + path, body, { timeoutMs: TIMEOUT_MS }));
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  async function load() {
    try {
      ({ data } = await global.apiFetch("/api/v1/ip"));
      note = null;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  const at = (host) => data.rows.filter((r) => r.host === host);

  function head() {
    const scan = button(t(busy ? "ip.scanning" : "ip.scan"), () => send("/scan", {}));
    scan.disabled = busy;
    const when = data && data.scanned_at ? t("ip.scanned") + " " + new Date(data.scanned_at).toLocaleString() : t("ip.never");
    const parts = [el("div", { className: "mon-actions" },
      el("b", { textContent: data && data.network ? data.network : "" }), scan, sub(when)),
      el("div", { className: "card job-card" }, el("b", { textContent: t(data && data.has_plan ? "ip.view_only_planned" : "ip.view_only") }), sub(t("ip.limits")))];
    if (data && data.truncated) parts.push(sub(t("ip.truncated")));
    if (data && data.plan_changed) parts.push(el("div", { className: "fe-msg bad", role: "status", textContent: t("ip.plan_changed") }));
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    return parts;
  }

  function stats() {
    return el("div", { className: "ip-stats" }, ...["used", "free", "unregistered", "dup", "unknown"].map((key) =>
      el("div", { className: "card" }, el("b", { textContent: String(data.counts[key]) }), sub(t("ip.n_" + key)))));
  }

  const who = (r) => nameOf(r) + (r.mac ? " (" + r.mac + ")" : "") + (r.silent ? " " + t("ip.silent") : "");

  function mapCard() {
    const cells = [];
    for (let n = 0; n < data.size; n++) {
      const here = at(n);
      const box = el("button", { type: "button", className: "ip-cell", textContent: String(n) });
      if (n === 0 || n === data.size - 1) box.disabled = true;
      else if (here.length) box.classList.add(here.some((r) => r.state === "dup") ? "dup" : here[0].state === "registered" ? "reg" : "unreg");
      if (here.length && here.every((r) => r.silent)) box.classList.add("quiet");
      if (picked && n === picked) box.classList.add("on");
      const label = n + " · " + (here.length ? here.map(who).join(" + ") : t("ip.free"));
      box.title = label;
      box.setAttribute("aria-label", label);
      box.onclick = () => { picked = n; draw(); };
      cells.push(box);
    }
    const key = el("div", { className: "mon-actions sub" }, ...[["reg", "ip.s_registered"], ["unreg", "ip.k_look"], ["dup", "ip.s_dup"], ["", "ip.free"]]
      .map(([look, name]) => el("span", {}, el("i", { className: "ip-key " + look }), " " + t(name))));
    const said = !picked ? t("ip.pick") : picked + " · " + (at(picked).length ? at(picked).map(who).join(" + ") : t("ip.free"));
    return el("div", { className: "card job-card" }, el("b", { textContent: t("ip.map") }), key,
      el("div", { className: "ip-grid" }, ...cells), el("div", { className: "sub", role: "status", textContent: said }));
  }

  function modeBox(row) {
    const box = el("select", {}, ...["", "static", "dhcp"].map((m) => el("option", { value: m, textContent: t("ip.m_" + (m || "unknown")) })));
    box.value = row.mode;
    box.disabled = busy || !row.mac;                      // what a person says is kept by machine
    box.setAttribute("aria-label", t("ip.how") + " " + row.ip);
    box.onchange = () => send("/mode", { mac: row.mac, mode: box.value });
    return box;
  }

  function status(row) {
    const parts = [el("span", { className: "pill " + LOOK[row.state], textContent: t("ip.s_" + row.state) })];
    if (row.state === "moved") parts.push(sub(t("ip.plan_says") + " " + row.planned_ip));
    if (row.silent) parts.push(sub(t("ip.silent")));
    if (row.also.length) parts.push(sub(row.also.join(", ")));
    return el("td", {}, ...parts);
  }

  function listCard() {
    const shown = data.rows.filter((r) => filter === "all" || (filter === "unknown" ? Boolean(r.mac) && !r.mode : r.state === filter));
    const chips = el("div", { className: "mon-actions", role: "group" }, ...FILTERS.map((f) => {
      const chip = button(t("ip.f_" + f), () => { filter = f; draw(); }, filter === f ? "primary" : "");
      chip.setAttribute("aria-pressed", String(filter === f));
      return chip;
    }));
    const titles = ["IP", t("ip.name"), t("ip.type"), t("ip.room"), "MAC", t("table.status"), t("ip.how"), ""];
    const body = el("tbody", {}, ...shown.map((r) => el("tr", { className: r.host === picked ? "on" : "" },
      cell(r.ip, "mono"), cell(nameOf(r) + (r.self ? " (" + t("floor.found_self") + ")" : r.gateway ? " (" + t("floor.found_router") + ")" : "")),
      cell(typeName(r.kind)), cell(r.room || "—"),
      el("td", { className: "mono" }, el("div", { textContent: r.mac || "—" }), ...(r.random ? [sub(t("ip.random"))] : [])),
      status(r), el("td", {}, modeBox(r)),
      el("td", {}, ...(r.state === "unregistered" ? [button(t("ip.register"), () => global.showView("v-flr"))] : [])))));
    const parts = [el("b", { textContent: t("ip.list") }), chips, el("div", { className: "tscroll" },
      el("table", {}, el("thead", {}, el("tr", {}, ...titles.map((x) => el("th", { textContent: x })))), body))];
    if (!shown.length) parts.push(sub(t("ip.none")));
    return el("div", { className: "card job-card" }, ...parts);
  }

  function draftCard() {
    const parts = [el("b", { textContent: t("ip.draft") }), sub(t("ip.draft_note")),
      el("div", { className: "mon-actions" }, button(t("ip.draft_make"), () => { drafted = true; draw(); }, "primary"),
        button(t("ip.open_plan"), () => global.showView("v-ipplan")))];
    if (drafted && !data.draft.length) parts.push(sub(t("ip.draft_small")));
    if (drafted && data.draft.length) {
      const titles = [t("ip.type"), t("ip.range"), t("ip.how_given"), t("ip.inside")];
      parts.push(el("div", { className: "tscroll" }, el("table", {},
        el("thead", {}, el("tr", {}, ...titles.map((x) => el("th", { textContent: x })))),
        el("tbody", {}, ...data.draft.map((b) => el("tr", {}, cell(t("ip.b_" + b.key)), cell(b.from + " – " + b.to, "mono"), cell(t("ip.g_" + b.mode)),
          cell(b.inside + " / " + b.total + (b.outside.length ? " · " + t("ip.outside") + " " + b.outside.join(", ") : ""))))))),
        sub(t("ip.draft_next")));
    }
    return el("div", { className: "card job-card" }, ...parts);
  }

  function draw() {
    const node = $("ipCards");
    if (!node) return;
    const parts = head();
    if (data && data.scanned_at) parts.push(stats(), mapCard(), listCard(), draftCard());
    node.replaceChildren(...parts);
  }

  function show() {
    note = null;
    draw();
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.ipViews = { show };
})(window);
