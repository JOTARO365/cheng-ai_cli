/**
 * app-health.js — the system's look at itself: disk, memory, database, background jobs, kill switches and
 * backups, each with its state and the numbers behind it, and the bundle IT sends when asking for help.
 *
 * Read-only: the page shows what the server measured and changes nothing.  A part that could not be
 * looked at is "unknown", never "fine".  Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const LOOK = { ok: "ok", warn: "warn", bad: "down", unknown: "info" };
  const BUNDLE = ["it_admin", "owner", "admin"];
  const EVERY_MS = 60000;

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
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick, disabled: busy });
  const when = (iso) => (iso ? new Date(iso).toLocaleString(global.getLang ? global.getLang() : undefined, { dateStyle: "short", timeStyle: "medium" }) : "-");
  const has = (key) => t(key) !== key;

  function problem(err) {
    const code = String(err.code || err.message || "").split(":")[0];
    return has("hlt.err_" + code) ? t("hlt.err_" + code) : code;
  }

  async function load(quiet) {
    if (busy) return;
    busy = true;
    if (!quiet) { note = null; draw(); }
    try {
      data = (await global.apiFetch("/api/v1/health")).data;
      if (quiet) note = null;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  // ── what a check says ───────────────────────────────────────────────────

  function nameOf(check) {
    if (check.id.startsWith("disk:")) return t("rep.k_check_disk") + " " + check.id.slice(5);
    return has("rep.k_check_" + check.id) ? t("rep.k_check_" + check.id) : check.id;
  }

  function numbers(check) {
    const v = check.value || {};
    const gb = (n) => (n === undefined || n === null ? "-" : n + " GB");
    if (check.id.startsWith("disk:")) return [t("hlt.free") + " " + gb(v.free_gb) + " / " + gb(v.total_gb) + (v.used_percent !== undefined && v.used_percent !== null ? " · " + t("hlt.used") + " " + v.used_percent + "%" : "")];
    if (check.id === "memory") return [t("hlt.free") + " " + gb(v.free_gb) + " / " + gb(v.total_gb)];
    if (check.id === "database") return [v.seconds === undefined ? "-" : t("hlt.answered_in") + " " + v.seconds + " " + t("hlt.seconds")];
    if (check.id === "jobs") {
      const lines = [t("hlt.running") + " " + (v.running === undefined ? "-" : v.running)];
      if (v.ended && v.ended.length) lines.push(t("hlt.ended") + " " + v.ended.join(", "));
      return lines;
    }
    if (check.id === "switches") return [v.off && v.off.length ? t("hlt.switches_off") + " " + v.off.join(", ") : t("hlt.switches_all_on")];
    if (check.id === "backup") {
      const lines = [];
      if (v.last_backup_age_hours !== undefined) lines.push(t("hlt.last_backup") + " " + v.last_backup_age_hours + " " + t("hlt.hours_ago"));
      if (v.last_restore_test_age_days !== undefined) lines.push(t("hlt.last_restore_test") + " " + v.last_restore_test_age_days + " " + t("hlt.days_ago"));
      if (v.measured_rto_minutes !== undefined) lines.push(t("hlt.measured_rto") + " " + v.measured_rto_minutes + " " + t("hlt.minutes"));
      return lines;
    }
    return [];
  }

  function row(check) {
    const why = check.code && has("rep.code_" + check.code) ? t("rep.code_" + check.code) : check.code;
    const head = el("div", { className: "mon-actions" }, pill(t("rep.state_" + check.state), LOOK[check.state] || "info"), el("b", { textContent: nameOf(check) }));
    if (check.state !== "ok" && why) head.append(el("span", { textContent: why }));
    return el("div", { className: "row" }, el("div", { className: "grow" }, head, ...numbers(check).map(sub)));
  }

  // ── the page ─────────────────────────────────────────────────────────────

  function overall() {
    const bar = el("div", { className: "mon-actions" }, el("b", { textContent: t("hlt.overall") }), pill(t("rep.state_" + data.overall), LOOK[data.overall] || "info"),
      button(t("hlt.check_again"), () => load(false), "primary"));
    if (BUNDLE.includes(data.me.role)) {
      bar.append(el("a", { className: "btn", href: "/api/v1/health/diagnostics", textContent: t("hlt.diagnostics") }));
    }
    const box = el("div", { className: "card job-card" }, bar, sub(t("hlt.checked_at") + " " + when(data.at) + " · " + t("hlt.auto")));
    if (BUNDLE.includes(data.me.role)) box.append(sub(t("hlt.diagnostics_note")));
    return box;
  }

  function checksCard() {
    return el("div", { className: "card job-card" }, el("b", { textContent: t("hlt.checks") }), el("div", { className: "list" }, ...data.checks.map(row)),
      sub(t("hlt.unknown_note")));
  }

  function aboutCard() {
    return el("div", { className: "card job-card" }, el("b", { textContent: t("hlt.about") }), sub(t("hlt.about_incident")), sub(t("hlt.about_limits")), sub(t("hlt.about_readonly")));
  }

  function draw() {
    const node = $("hltCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) parts.push(overall(), checksCard(), aboutCard());
    node.replaceChildren(...parts);
  }

  function tick() {
    const view = $("v-hlt");
    if (!view || view.hidden) { clearInterval(timer); timer = null; return; }     // left the page: stop asking
    load(true);
  }

  function show() {
    if (!$("hltCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    load(false);
    if (!timer) timer = setInterval(tick, EVERY_MS);
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
  global.healthViews = { show };
})(window);
