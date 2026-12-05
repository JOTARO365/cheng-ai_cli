/**
 * app-report.js — the report for the owner: health, IT work, risk and an estimated replacement cost, a
 * printable copy, a spreadsheet, and when it is sent by itself.
 *
 * Every number comes from the server, which takes it from the parts that count it; a part that could not be
 * read is shown as "unknown", never as fine.  Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const SECTIONS = ["health", "work", "risk", "cost"];
  const LOOK = { ok: "ok", warn: "warn", bad: "down", unknown: "info" };
  const WHOLE = ["health", "work", "changes", "problems", "inventory"];       // a whole part that could not be read
  const KINDS = ["pc", "laptop", "server", "printer", "switch", "router", "phone", "ups"];
  const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

  let data = null;
  let days = 30;
  let saved = [];
  let note = null;
  let busy = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick, disabled: busy });

  function problem(err) {
    const code = String(err.code || err.message || "").split(":")[0];
    for (const prefix of ["rep.err_", "work.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code.startsWith("bad_") ? t("rep.err_bad_input") : code;
  }

  async function load() {
    const asked = days;
    try {
      const reply = await global.apiFetch("/api/v1/report?days=" + asked);
      if (asked !== days) return;
      data = reply.data;
      saved = (await global.apiFetch("/api/v1/report/saved")).data.saved;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  async function run(work, done) {
    if (busy) return;
    busy = true;
    note = null;
    draw();
    try {
      await work();
      if (done) note = { text: () => t(done), bad: false };
      await load();
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  // ── what a line says ─────────────────────────────────────────────────────

  function shown(line) {
    const value = line.value;
    const detail = line.detail || {};
    if (line.state === "unknown" && value === null) return WHOLE.includes(line.key) ? t("rep.unknown_note") : "-";
    if (line.key === "replacement_forecast") {
      const count = t("rep.devices").replace("{n}", String(detail.devices || 0));
      if (value === null) return count + " · " + t("rep.no_unit_cost");
      return Number(value).toLocaleString() + " " + (detail.currency || "") + " · " + count
        + (detail.without_unit_cost ? " · " + detail.without_unit_cost + " " + t("rep.without_unit") : "");
    }
    if ((line.key === "change_failure_rate" || line.key === "sla_met_share") && typeof value === "number") return Math.round(value * 100) + "%";
    if (line.key === "devices_reporting") return value + " " + t("rep.of").replace("{n}", String(detail.of || 0));
    if ((line.key === "backup" || /^check_/.test(line.key) || line.key === "health_overall") && typeof value === "string") {
      return t("rep.code_" + value) !== "rep.code_" + value ? t("rep.code_" + value) : value || "-";
    }
    return value === null || value === undefined ? "-" : String(value);
  }

  function label(key) {
    if (key.startsWith("check_disk:")) return t("rep.k_check_disk") + " " + key.slice(11);
    return t("rep.k_" + key) !== "rep.k_" + key ? t("rep.k_" + key) : key;
  }

  // ── the report ───────────────────────────────────────────────────────────

  function overall() {
    const report = data.report;
    const period = el("select", { id: "repDays", "aria-label": t("rep.period") }, ...data.periods.map((n) => el("option", { value: String(n), textContent: n + " " + t("sum.days") })));
    period.value = String(days);
    period.onchange = () => { days = Number(period.value); load(); };
    return el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, el("b", { textContent: t("rep.overall") }), pill(t("rep.state_" + report.overall), LOOK[report.overall] || "info"), period),
      sub(t("rep.made") + " " + new Date(report.at).toLocaleString(global.getLang ? global.getLang() : undefined)),
      el("div", { className: "mon-actions" },
        el("a", { className: "btn", href: "/api/v1/report/view?days=" + days, target: "_blank", rel: "noopener", textContent: t("rep.open_page") }),
        el("a", { className: "btn", href: "/api/v1/report/export.csv?days=" + days, textContent: t("rep.download_csv") })));
  }

  function sectionCard(name) {
    const rows = data.report.sections[name].map((line) => el("tr", {},
      el("td", {}, pill(t("rep.state_" + line.state), LOOK[line.state] || "info")), el("td", { textContent: label(line.key) }), el("td", { textContent: shown(line) })));
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("rep.section_" + name) }),
      el("div", { className: "sum-scroll" }, el("table", { className: "tbl" }, el("tbody", {}, ...rows))));
    if (name === "cost") box.append(sub(t("rep.estimate")));
    return box;
  }

  // ── the schedule and the owner's unit costs ──────────────────────────────

  function settingsCard() {
    const s = data.settings;
    const select = (values, current, name, disabled) => {
      const node = el("select", { disabled: busy }, ...values.map((v) => el("option", { value: String(v), textContent: name(v) })));
      node.value = String(current);
      return node;
    };
    const schedule = select(["off", "weekly", "monthly"], s.schedule, (v) => t("rep.sched_" + v));
    const weekday = select([0, 1, 2, 3, 4, 5, 6], s.weekday, (v) => t("rep.wd_" + WEEKDAYS[v]));
    const hour = select(Array.from({ length: 24 }, (_, n) => n), s.hour, (n) => String(n).padStart(2, "0") + ":00");
    const period = select(data.periods, s.days, (n) => n + " " + t("sum.days"));
    const lang = select(["th", "en"], s.lang, (v) => t("rep.lang_" + v));
    const currency = el("input", { type: "text", maxLength: 8, value: s.currency });
    const costs = KINDS.map((kind) => ({ kind, input: el("input", { type: "text", inputMode: "numeric", value: s.unit_costs[kind] === undefined ? "" : String(s.unit_costs[kind]) }) }));
    const save = () => run(async () => {
      const unit = {};
      for (const c of costs) {
        const digits = c.input.value.replace(/[,\s]/g, "");
        if (digits !== "") unit[c.kind] = Number(digits);
      }
      await global.apiPost("/api/v1/report/settings", {
        schedule: schedule.value, weekday: Number(weekday.value), hour: Number(hour.value), days: Number(period.value),
        lang: lang.value, currency: currency.value.trim(), unit_costs: unit });
    }, "rep.saved");
    return el("div", { className: "card job-card" }, el("b", { textContent: t("rep.schedule") }), sub(t("rep.schedule_note")),
      el("label", { className: "chg-field" }, el("span", { textContent: t("rep.f_schedule") }), schedule), el("label", { className: "chg-field" }, el("span", { textContent: t("rep.f_weekday") }), weekday),
      el("label", { className: "chg-field" }, el("span", { textContent: t("rep.f_hour") }), hour), el("label", { className: "chg-field" }, el("span", { textContent: t("rep.f_days") }), period),
      el("label", { className: "chg-field" }, el("span", { textContent: t("rep.f_lang") }), lang),
      el("b", { textContent: t("rep.unit_costs") }), sub(t("rep.unit_costs_note")),
      el("label", { className: "chg-field" }, el("span", { textContent: t("rep.f_currency") }), currency),
      ...costs.map((c) => el("label", { className: "chg-field" }, el("span", { textContent: c.kind }), c.input)),
      el("div", { className: "mon-actions" }, button(t("rep.save"), save, "primary")),
      s.last_sent ? sub(t("rep.last_sent") + " " + s.last_sent) : sub(t("rep.never_sent")));
  }

  function savedCard() {
    const names = saved.filter((n) => n.endsWith(".html"));
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("rep.saved_copies") + " (" + names.length + ")" }), sub(t("rep.saved_note")));
    if (!names.length) {
      box.append(sub(t("rep.none")));
      return box;
    }
    box.append(el("div", { className: "list" }, ...names.map((n) => el("div", { className: "row" }, el("div", { className: "grow", textContent: n.replace(".html", "") }),
      el("a", { className: "btn", href: "/api/v1/report/saved/" + n, target: "_blank", rel: "noopener", textContent: t("rep.open_page") }),
      el("a", { className: "btn", href: "/api/v1/report/saved/" + n.replace(".html", ".csv"), textContent: t("rep.download_csv") })))));
    return box;
  }

  function draw() {
    const node = $("repCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) parts.push(overall(), ...SECTIONS.map(sectionCard), settingsCard(), savedCard());
    node.replaceChildren(...parts);
  }

  function show() {
    if (!$("repCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
  global.reportViews = { show };
})(window);
