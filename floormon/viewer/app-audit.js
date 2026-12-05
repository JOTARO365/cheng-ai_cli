/**
 * app-audit.js — Device Audit: what the last look at the network found, the asset list it builds, the differences with
 * the run before, and a button that makes a repair ticket from one finding.  The owner or an IT administrator can start
 * a run.  It also marks devices on the floor plan that have a finding.
 *
 * A run only reads and never tries a password.  A kind of device is a guess and is shown with how sure it is.
 * Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const has = (key) => t(key) !== key;
  const LOOK = { high: "down", medium: "warn", low: "info", info: "info" };
  const STARTERS = ["it_admin", "owner", "admin"];
  const EVERY_MS = 5000;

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
    return has("au.err_" + code) ? t("au.err_" + code) : code;
  }

  function flags(last) {
    if (typeof global.setAuditFlags !== "function") return;
    const out = {};
    const rank = ["info", "low", "medium", "high"];
    for (const f of (last ? last.findings : [])) {
      if (!f.device_id) continue;
      if (!out[f.device_id] || rank.indexOf(f.level) > rank.indexOf(out[f.device_id])) out[f.device_id] = f.level;
    }
    global.setAuditFlags(out);
  }

  async function load(quiet) {
    if (busy) return;
    busy = true;
    if (!quiet) { note = null; draw(); }
    try {
      data = (await global.apiFetch("/api/v1/audit")).data;
      flags(data.last);
      if (quiet) note = null;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  async function post(path, body) {
    busy = true;
    note = null;
    draw();
    try {
      const res = await global.apiFetch(path, { method: "POST", body: JSON.stringify(body || {}) });
      busy = false;
      return res;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
      busy = false;
      draw();
      return null;
    }
  }

  async function start() {
    if (await post("/api/v1/audit/run")) { await load(true); }
  }

  async function ticket(index) {
    const res = await post("/api/v1/audit/ticket", { index });
    if (res) { note = { text: () => t("au.ticket_made") + " #" + res.data.ticket_id, bad: false }; await load(true); }
  }

  // ── cards ────────────────────────────────────────────────────────────────

  function scopeCard() {
    const s = data.scope;
    const head = el("div", { className: "mon-actions" }, el("b", { textContent: t("au.scope") }),
      pill(s.ok ? t("au.scope_ok") : t("au.scope_missing"), s.ok ? "ok" : "warn"));
    const box = el("div", { className: "card job-card" }, head);
    if (s.ok) {
      box.append(sub(s.networks.join(", ")), sub(t("au.approved_by") + " " + s.approved_by + " · " + s.approved_on));
    } else {
      box.append(sub(has("au.scope_" + s.error) ? t("au.scope_" + s.error) : s.error), sub(t("au.scope_howto")));
    }
    if (STARTERS.includes(me)) {
      head.append(el("button", { className: "btn primary", type: "button", disabled: busy || data.running || !s.ok, textContent: data.running ? t("au.running") : t("au.run"), onclick: start }));
    }
    if (data.error) box.append(el("div", { className: "fe-msg bad", textContent: has("au.err_" + data.error) ? t("au.err_" + data.error) : data.error }));
    box.append(sub(t("au.limits")));
    return box;
  }

  function summaryCard() {
    const last = data.last;
    if (!last) return el("div", { className: "card job-card" }, sub(t("au.no_run")));
    const d = last.diff;
    return el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, el("b", { textContent: t("au.last_run") }), el("span", { textContent: when(last.at) }),
        pill(t("au.level_" + last.worst), LOOK[last.worst] || "info")),
      sub(t("au.hosts") + " " + last.hosts_seen + " · " + t("au.findings") + " " + last.findings.length),
      sub(t("au.new") + " " + d.new.length + " · " + t("au.gone") + " " + d.gone.length + " · " + t("au.changed") + " " + d.changed.length),
      sub(last.limits.map((k) => (has("au.limit_" + k) ? t("au.limit_" + k) : "")).filter(Boolean).join(" · ")));
  }

  function findingRow(f, index) {
    const code = has("au.code_" + f.code) ? t("au.code_" + f.code) : f.code;
    const detail = Object.entries(f.evidence).map(([k, v]) => k + ": " + (Array.isArray(v) ? v.join(",") : v)).join(" · ");
    const head = el("div", { className: "mon-actions" }, pill(t("au.level_" + f.level), LOOK[f.level] || "info"), el("b", { textContent: code }),
      el("span", { textContent: f.subject }), f.device_id ? el("span", { className: "code", textContent: f.device_id }) : "");
    head.append(el("button", { className: "btn", type: "button", disabled: busy, textContent: t("au.make_ticket"), onclick: () => ticket(index) }));
    return el("div", { className: "row" }, el("div", { className: "grow" }, head, sub(detail)));
  }

  function findingsCard() {
    const last = data.last;
    const rows = last ? last.findings.map(findingRow) : [];
    return el("div", { className: "card job-card" }, el("b", { textContent: t("au.findings") }),
      rows.length ? el("div", { className: "list" }, ...rows) : sub(t("au.no_findings")));
  }

  function assetsCard() {
    const rows = data.assets.map((a) => el("div", { className: "row" }, el("div", { className: "grow" },
      el("div", { className: "mon-actions" }, el("b", { textContent: a.ip }), el("span", { className: "code", textContent: a.mac }),
        a.device_id ? el("span", { textContent: a.device_id }) : pill(t("au.not_registered"), "warn"), a.zone ? pill(a.zone, "info") : ""),
      sub((a.vendor || t("au.vendor_unknown")) + " · " + t("au.kind_guess") + ": " + (has("au.kind_" + a.kind) ? t("au.kind_" + a.kind) : a.kind) + " (" + t("au.sure_" + a.confidence) + ")"),
      sub(t("au.ports") + " " + (a.ports.join(", ") || "-") + " · " + t("au.first_seen") + " " + when(a.first_seen) + " · " + t("au.last_seen") + " " + when(a.last_seen)))));
    return el("div", { className: "card job-card" }, el("b", { textContent: t("au.assets") }),
      rows.length ? el("div", { className: "list" }, ...rows) : sub(t("au.no_assets")));
  }

  function draw() {
    const node = $("auCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) parts.push(scopeCard(), summaryCard(), findingsCard(), assetsCard());
    node.replaceChildren(...parts);
  }

  function tick() {
    const view = $("v-au");
    if (!view || view.hidden) { clearInterval(timer); timer = null; return; }
    load(true);
  }

  async function show() {
    if (!$("auCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    try { me = ((await global.apiFetch("/api/v1/auth/me")).data || {}).role || ""; } catch (err) { me = ""; }
    load(false);
    if (!timer) timer = setInterval(tick, EVERY_MS);
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
  global.auditViews = { show };
})(window);
