/**
 * app-monitor.js — the live monitoring pages: incidents, devices, alerts.
 *
 * Data comes from /api/v1/incidents/history, /api/v1/devices,
 * /api/v1/notifications and /api/v1/auditlog.  A page refreshes itself while it is shown.
 * Closing an incident needs a second click, and says so when devices are still
 * down (no new alert comes until they recover and fail again).
 * Security (D19): textContent / DOM APIs only.
 */
(function (global) {
  "use strict";

  const REFRESH_MS = 8000;
  const CONFIRM_MS = 6000;
  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);

  let tab = "active";            // incidents page: active | history
  let confirming = "";           // incident id waiting for the second click
  let confirmTimer = null;
  let failed = "";               // last action error
  let testResult = "";           // i18n key of the last test e-mail's outcome
  let testing = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }

  function when(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return "";
    const lang = typeof global.getLang === "function" && global.getLang() === "en" ? "en-GB" : "th-TH";
    return date.toLocaleString(lang,
      { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  const PILLS = { OK: "ok", WARN: "warn", DOWN: "down", UNKNOWN: "off",
                  open: "down", acknowledged: "warn", closed: "ok" };
  const pill = (value) => el("span", { className: "pill " + (PILLS[value] || "off"),
    textContent: t("mon.state_" + String(value).toLowerCase()) });

  const cell = (...kids) => el("td", {}, ...kids);

  function message(body, columns, text) {
    const td = cell(text);
    td.setAttribute("colspan", String(columns));
    body.replaceChildren(el("tr", {}, td));
  }

  function setBadge(count) {
    const badge = doc.querySelector('.feat[data-view="v-inc"] .n');
    if (badge) badge.textContent = String(count);
  }

  /** The number of incidents still open, for the tab. */
  async function badge() {
    try {
      const { data } = await global.apiFetch("/api/v1/incidents/history?state=active&limit=200");
      setBadge((data.incidents || []).length);
    } catch (err) {
      /* keep the last number; the page itself reports trouble */
    }
  }

  // ── incidents ─────────────────────────────────────────────────────────────

  async function act(id, action) {
    failed = "";
    try {
      await global.apiPost("/api/v1/incidents/" + encodeURIComponent(id) + "/" + action, {});
    } catch (err) {
      failed = err.message;
    }
    confirming = "";
    incidents();
  }

  function actions(row) {
    const box = el("div", { className: "mon-actions" });
    if (row.status === "closed") return box;
    if (row.status === "open") {
      const ack = el("button", { className: "btn", type: "button", textContent: t("mon.ack") });
      ack.onclick = () => act(row.incident_id, "ack");
      box.append(ack);
    }
    const asking = confirming === row.incident_id;
    const ticket = el("button", { className: "btn", type: "button", textContent: t("work.open_ticket") });
    ticket.onclick = () => { if (global.workViews) global.workViews.fromIncident(row.incident_id); };
    box.append(ticket);
    const close = el("button", { className: "btn danger", type: "button",
      textContent: t(asking ? "mon.close_confirm" : "mon.close") });
    close.onclick = () => {
      if (asking) { act(row.incident_id, "close"); return; }
      confirming = row.incident_id;
      clearTimeout(confirmTimer);
      confirmTimer = setTimeout(() => { confirming = ""; incidents(); }, CONFIRM_MS);
      incidents();
    };
    box.append(close);
    if (asking && row.down && row.down.length) {
      box.append(el("div", { className: "mon-warn",
        textContent: t("mon.close_still_down") + " " + row.down.join(", ") }));
    }
    return box;
  }

  async function incidents() {
    const body = $("incRows");
    if (!body) return;
    doc.querySelectorAll("#incTabs button").forEach((b) => {
      b.classList.toggle("on", b.dataset.tab === tab);
      b.setAttribute("aria-pressed", String(b.dataset.tab === tab));
    });
    let rows;
    try {
      // The active list comes from here too: its rows say which devices are still down.
      const { data } = await global.apiFetch("/api/v1/incidents/history?"
        + (tab === "history" ? "limit=100" : "state=active&limit=200"));
      rows = data.incidents || [];
    } catch (err) {
      message(body, 6, t("msg.error_prefix") + err.message);
      return;
    }
    setBadge(rows.filter((r) => r.status !== "closed").length);
    const note = $("incMsg");
    note.textContent = failed ? t("msg.error_prefix") + failed : "";
    note.hidden = !failed;
    if (!rows.length) {
      message(body, 6, t(tab === "history" ? "mon.no_history" : "msg.no_incidents"));
      return;
    }
    body.replaceChildren(...rows.map((row) => {
      const times = cell(el("div", { textContent: when(row.opened_at) }));
      if (row.acknowledged_at) {
        times.append(el("div", { className: "sub",
          textContent: t("mon.acked_at") + " " + when(row.acknowledged_at) }));
      }
      if (row.closed_at) {
        times.append(el("div", { className: "sub",
          textContent: t("mon.closed_at") + " " + when(row.closed_at) }));
      }
      const affected = row.affected || [];
      const shown = affected.slice(0, 6).join(", ")
        + (affected.length > 6 ? " +" + (affected.length - 6) : "");
      return el("tr", {}, cell(pill(row.status)), cell(row.root_device || ""),
        el("td", { textContent: shown, title: affected.join(", ") }),
        cell(row.summary || ""), times, cell(actions(row)));
    }));
  }

  // ── devices ───────────────────────────────────────────────────────────────

  const ORDER = { DOWN: 0, WARN: 1, UNKNOWN: 2, OK: 3 };

  async function devices() {
    const body = $("devApiRows");
    if (!body) return;
    let rows;
    try {
      const { data } = await global.apiFetch("/api/v1/devices");
      rows = data.devices || [];
    } catch (err) {
      message(body, 8, t("msg.error_prefix") + err.message);
      return;
    }
    const count = (status) => rows.filter((d) => d.status === status).length;
    $("devSummary").textContent = ["DOWN", "WARN", "UNKNOWN", "OK"]
      .map((s) => t("mon.state_" + s.toLowerCase()) + " " + count(s)).join(" · ");
    if (!rows.length) { message(body, 8, t("msg.no_data")); return; }
    // The user's own floors first, then by trouble.
    rows.sort((a, b) => (a.source === "user" ? 0 : 1) - (b.source === "user" ? 0 : 1)
      || (ORDER[a.status] ?? 4) - (ORDER[b.status] ?? 4) || a.id.localeCompare(b.id));
    body.replaceChildren(...rows.map((d) => {
      let floor;
      if (d.source === "user") {
        floor = el("a", { textContent: d.floor,
          href: "app.html?floor=" + encodeURIComponent(d.floor_id) });
      } else {
        floor = el("span", { className: "sub", textContent: t("mon.lab") });
      }
      const name = el("div", { textContent: d.id });
      const flags = [d.critical ? t("floor.critical") : "", d.sleeps ? t("mon.sleeps") : ""]
        .filter(Boolean).join(" · ");
      const id = cell(name);
      if (flags) id.append(el("div", { className: "sub", textContent: flags }));
      return el("tr", {}, id, cell(floor), cell(d.room || ""),
        cell(d.kind ? t("floor.type_" + d.kind) : ""), el("td", { className: "mono", textContent: d.ip || "" }),
        cell(pill(d.status)), cell(when(d.since)),
        cell(d.incident_id ? el("span", { className: "pill down", textContent: t("mon.has_incident") }) : ""));
    }));
  }

  // ── alert delivery ────────────────────────────────────────────────────────

  async function sendTest() {
    testing = true;
    testResult = "mon.mail_sending";
    notifications();
    try {
      const { data } = await global.apiPost("/api/v1/notifications/email/test", {});
      testResult = data.sent ? "mon.mail_test_ok" : "mon.mail_err_" + data.error;
    } catch (err) {
      testResult = "mon.mail_err_send_failed";
    }
    testing = false;
    notifications();
  }

  function emailLine(line, mail) {
    const notes = [];
    let look = "off";
    let state = "mon.not_set";
    if (mail.problem) {
      look = "down";
      state = "mon.mail_bad_config";
      notes.push(mail.problem);
    } else if (mail.configured) {
      look = mail.last_error ? "down" : "ok";
      state = mail.last_error ? "mon.mail_failing" : "mon.on";
      notes.push(t("mon.mail_recipients") + " " + mail.recipients);
      if (mail.pending) notes.push(t("mon.pending") + " " + mail.pending);
      if (mail.last_error) notes.push(t("mon.mail_err_" + mail.last_error));
      else if (mail.last_sent) notes.push(t("mon.mail_last_sent") + " " + when(mail.last_sent));
    } else {
      notes.push(t("mon.mail_setup"));
    }
    const row = line(t("mon.ch_email"), notes.join(" · "), look, t(state));
    if (mail.configured) {
      const button = el("button", { className: "btn", type: "button",
        textContent: t("mon.mail_test"), disabled: testing });
      button.onclick = sendTest;
      row.firstChild.append(el("div", { className: "mon-actions" }, button,
        el("span", { className: "sub", role: "status",
          textContent: testResult ? t(testResult) : "" })));
    }
    return row;
  }

  async function notifications() {
    const box = $("alrRows");
    if (!box) return;
    let data;
    try {
      ({ data } = await global.apiFetch("/api/v1/notifications"));
    } catch (err) {
      box.textContent = t("msg.error_prefix") + err.message;
      return;
    }
    const line = (title, detail, look, state) => el("div", { className: "row" },
      el("div", { className: "grow" }, el("div", { textContent: title }),
        el("div", { className: "sub", textContent: detail })),
      el("span", { className: "pill " + look, textContent: state }));
    const irc = data.irc || {};
    const gateway = data.chat_gateway || {};
    const ircLook = !irc.configured ? "off" : irc.connected ? "ok" : "down";
    const ircState = !irc.configured ? "mon.not_set" : irc.connected ? "mon.connected" : "mon.disconnected";
    box.replaceChildren(
      line(t("mon.ch_web"), t("mon.ch_web_note"), "ok", t("mon.on")),
      line(t("mon.ch_irc"),
        irc.pending ? t("mon.pending") + " " + irc.pending : t("mon.ch_irc_note"),
        ircLook, t(ircState)),
      line(t("mon.ch_chat"), t("mon.ch_chat_note") + " " + (gateway.port || ""),
        gateway.listening ? "ok" : "off", t(gateway.listening ? "mon.on" : "mon.off")),
      emailLine(line, data.email || {}),
      line(t("mon.ch_other"), t("mon.ch_other_note"), "off", t("mon.not_built")));
  }

  // ── audit log ─────────────────────────────────────────────────────────────

  async function auditlog() {
    const body = $("audlogRows");
    if (!body) return;
    const state = $("audlogState");
    let data;
    try {
      ({ data } = await global.apiFetch("/api/v1/auditlog?limit=200"));
    } catch (err) {
      state.textContent = "";
      message(body, 4, t("msg.error_prefix") + err.message);
      return;
    }
    const notes = [t(data.storage === "memory" ? "audit.memory" : "audit.chain_" + data.chain)];
    if (data.failures) notes.push(t("audit.write_failed") + " " + data.failures);
    state.textContent = notes.join(" · ");
    state.classList.toggle("mon-warn", data.chain === "broken" || data.failures > 0);
    const rows = data.entries || [];
    if (!rows.length) { message(body, 4, t("audit.empty")); return; }
    body.replaceChildren(...rows.map((row) => {
      const key = "audit.act_" + row.action;
      const label = t(key) === key ? row.action : t(key);
      const target = cell(el("div", { textContent: row.target || "" }));
      const extra = Object.entries(row.detail || {})
        .filter(([, v]) => v !== "").map(([k, v]) => k + "=" + v).join("  ");
      if (extra) target.append(el("div", { className: "sub mon-detail", textContent: extra }));
      return el("tr", {}, cell(when(row.ts)), cell(row.user || ""), cell(label), target);
    }));
  }

  // ── wiring ────────────────────────────────────────────────────────────────

  const PAGES = { "v-inc": incidents, "v-dev": devices, "v-alr": notifications,
                  "v-audlog": auditlog };

  function refreshShown() {
    const view = doc.querySelector(".view:not([hidden])");
    if (view && PAGES[view.id]) PAGES[view.id]();
  }

  doc.querySelectorAll("#incTabs button").forEach((b) => {
    b.onclick = () => { tab = b.dataset.tab; confirming = ""; failed = ""; incidents(); };
  });
  setInterval(refreshShown, REFRESH_MS);

  global.monitorViews = { incidents, devices, notifications, auditlog, badge };
})(window);
