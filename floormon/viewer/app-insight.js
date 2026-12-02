/**
 * app-insight.js — today's summary, patterns that repeat, the report for a
 * period, and an AI's wording of those figures when asked.
 *
 * Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const ASK_TIMEOUT_MS = 130000;

  let data = null;
  let days = 30;
  let figures = null;            // what the AI would be given
  let answer = null;
  let note = null;               // {text(), bad}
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
  const tickets = (ids) => ids.map((id) => "TKT-" + String(id).padStart(4, "0")).join(", ");
  const dept = (name) => (name ? t("acc.dept_" + name) : t("sum.no_dept"));
  const minutes = (value) => (value === null || value === undefined ? "-"
    : value < 120 ? value + " " + t("sum.minutes") : Math.round(value / 60) + " " + t("sum.hours"));
  const counted = (map, name) => Object.entries(map).map(([key, count]) => name(key) + " " + count).join(" · ") || "-";

  function problem(err) {
    const code = String(err.code || err.message || "");
    if (code.startsWith("timeout")) return t("ai.err_timeout");
    for (const prefix of ["sum.err_", "work.err_", "ai.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code;
  }

  async function load() {
    const asked = days;
    try {
      const reply = await global.apiFetch("/api/v1/insight?days=" + asked);
      if (asked !== days) return;
      data = reply.data;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  async function run(work) {
    if (busy) return;
    busy = true;
    note = null;
    draw();
    try {
      await work();
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  function facts(pairs) {
    const list = el("dl", { className: "sum-facts" });
    for (const [key, value] of pairs) {
      list.append(el("dt", { textContent: t(key) }), el("dd", { textContent: String(value) }));
    }
    return list;
  }

  function todayCard() {
    const day = data.digest;
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("sum.today") + " " + day.date }));
    if (day.quiet) box.append(sub(t("sum.quiet")));
    box.append(facts([
      ["sum.opened", day.opened], ["sum.closed", day.closed], ["sum.open", day.open],
      ["sum.overdue", day.overdue + (day.overdue_tickets.length ? " (" + tickets(day.overdue_tickets) + ")" : "")],
      ["sum.met", day.met + " / " + day.missed], ["sum.average", minutes(day.average_minutes)],
      ["sum.by_dept", counted(day.by_dept, dept)],
      ["sum.incidents", day.incidents_opened + " / " + day.incidents_open]]));
    return box;
  }

  function signalCard(signal) {
    const title = signal.kind === "similar_tickets" ? signal.subject + " · " + dept(signal.dept) : signal.subject;
    const look = signal.level === "medium" ? "warn" : signal.level === "low" ? "info" : "off";
    const box = el("div", { className: "card job-card sum-signal" },
      el("div", { className: "mon-actions" }, pill(t("sum.level_" + signal.level), look),
        el("b", { textContent: t("sum.k_" + signal.kind) })));
    if (title) box.append(el("div", { textContent: title }));
    box.append(sub(t("sum.count") + " " + signal.count + " · " + t("sum.within") + " " + signal.days + " " + t("sum.days")
      + (signal.previous === null ? "" : " · " + t("sum.previous") + " " + signal.previous)));
    box.append(sub(t("sum.from") + " " + (signal.tickets.length ? tickets(signal.tickets)
      : signal.incidents.map((id) => id.slice(0, 8)).join(", "))));
    return box;
  }

  function table(heads, rows) {
    return el("div", { className: "sum-scroll" }, el("table", { className: "tbl" },
      el("thead", {}, el("tr", {}, ...heads.map((h) => el("th", { textContent: t(h) })))),
      el("tbody", {}, ...rows.map((cells) => el("tr", {}, ...cells.map((c) => el("td", { textContent: String(c) })))))));
  }

  function reportCard() {
    const found = data.report;
    const period = el("select", { id: "sumDays" },
      ...[7, 30, 90].map((n) => el("option", { value: String(n), textContent: n + " " + t("sum.days") })));
    period.value = String(days);
    period.setAttribute("aria-label", t("sum.period"));
    period.onchange = () => { days = Number(period.value); figures = null; answer = null; load(); };
    const box = el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, el("b", { textContent: t("sum.report") }), period));
    if (found.few) box.append(el("div", { className: "fe-msg bad", textContent: t("sum.few") }));
    if (data.truncated) box.append(sub(t("sum.truncated")));
    box.append(facts([
      ["sum.opened", found.opened], ["sum.closed", found.closed], ["sum.met", found.met + " / " + found.missed],
      ["sum.incidents_period", found.incidents], ["sum.without_note", found.without_note],
      ["sum.by_dept", counted(found.by_dept, dept)]]));
    if (found.close_times.length) {
      box.append(el("b", { textContent: t("sum.close_times") }), table(["sum.priority", "sum.count", "sum.average"],
        found.close_times.map((r) => [r.priority, r.count, minutes(r.average_minutes)])));
    }
    if (found.devices.length) {
      box.append(el("b", { textContent: t("sum.devices") }), table(["sum.device", "sum.tickets", "sum.incidents_period"],
        found.devices.map((r) => [r.device, r.tickets + (r.ticket_ids.length ? " (" + tickets(r.ticket_ids) + ")" : ""), r.incidents])));
    }
    if (found.groups.length) {
      box.append(el("b", { textContent: t("sum.groups") }), table(["sum.problem", "sum.dept", "sum.tickets"],
        found.groups.map((g) => [g.title, dept(g.dept), tickets(g.tickets)])));
    }
    if (found.jobs.length) {
      box.append(el("b", { textContent: t("sum.jobs") }), table(["sum.job", "sum.done", "sum.failed", "sum.unknown"],
        found.jobs.map((j) => [t("job.rb_" + j.runbook), j.done, j.failed, j.unknown])));
    }
    return box;
  }

  function aiCard() {
    const provider = data.provider;
    const box = el("div", { className: "card job-card sum-ai" }, el("b", { textContent: t("sum.ai_title") }),
      sub(t("sum.ai_note")));
    box.append(el("div", { className: "mon-actions" }, button(t("sum.show_figures"), () => run(async () => {
      ({ data: { figures } } = await global.apiFetch("/api/v1/insight/figures?days=" + days));
    }))));
    if (figures !== null) {
      box.append(el("pre", { className: "file-text sum-figures", textContent: figures }));
      if (provider.available) {
        box.append(sub(t(provider.external ? "files.goes_out" : "files.stays_here") + " " + provider.provider + " · " + provider.model),
          el("div", { className: "mon-actions" }, button(t(busy ? "files.asking" : "files.ask"), () => run(async () => {
            answer = null;
            ({ data: answer } = await global.apiPost("/api/v1/insight/explain", { days }, { timeoutMs: ASK_TIMEOUT_MS }));
          }), "primary")));
      } else {
        box.append(el("div", { className: "fe-msg bad", textContent: problem({ code: provider.reason }) }));
      }
    }
    if (answer) {
      if (answer.unchecked.length) {
        box.append(el("div", { className: "fe-msg bad", textContent: t("sum.unchecked") + " " + answer.unchecked.join(", ") }));
      }
      box.append(el("div", { className: "kb-text sum-answer", textContent: answer.answer }));
    }
    return box;
  }

  function dailyCard() {
    const settings = data.settings;
    const on = el("input", { type: "checkbox", checked: settings.digest_on, disabled: !data.can_change || busy });
    const hour = el("select", { disabled: !data.can_change || busy },
      ...Array.from({ length: 24 }, (_, n) => el("option", { value: String(n), textContent: String(n).padStart(2, "0") + ":00" })));
    hour.value = String(settings.hour);
    hour.setAttribute("aria-label", t("sum.hour"));
    const risk = el("input", { type: "checkbox", checked: !!settings.risk_on, disabled: !data.can_change || busy });
    const save = () => run(async () => {
      const reply = await global.apiPost("/api/v1/insight/settings",
        { digest_on: on.checked, hour: Number(hour.value), risk_on: risk.checked });
      data.settings = reply.data.settings;
      note = { text: () => t("auto.saved"), bad: false };
    });
    on.onchange = save;
    hour.onchange = save;
    risk.onchange = save;
    return el("div", { className: "card job-card sum-daily" }, el("b", { textContent: t("sum.daily") }),
      el("label", { className: "auto-level" }, on, el("span", { textContent: t("sum.daily_on") })),
      el("div", { className: "mon-actions" }, el("span", { textContent: t("sum.hour") }), hour),
      sub(t("sum.daily_note")),
      el("label", { className: "auto-level" }, risk, el("span", { textContent: t("sum.risk_on") })),
      sub(t("sum.risk_note")));
  }

  function draw() {
    const node = $("sumCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) {
      parts.push(todayCard(), el("b", { textContent: t("sum.signals") }), sub(t("sum.signals_note")));
      parts.push(...(data.signals.length ? data.signals.map(signalCard) : [sub(t("sum.no_signals"))]));
      parts.push(reportCard(), aiCard(), dailyCard());
    }
    node.replaceChildren(...parts);
  }

  function show() {
    if (!$("sumCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    figures = null;
    answer = null;
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.insightViews = { show };
})(window);
