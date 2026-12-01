/**
 * app-work.js — tickets (with SLA) and on-site work orders.
 *
 * Security (D19): textContent / DOM APIs only; names and notes typed by people
 * are never markup.  Every change is checked again by the server.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const TICKET_STATUSES = ["open", "in_progress", "done", "cancelled"];
  const ORDER_MOVES = ["en_route", "on_site", "verifying", "escalated"];
  const SLA_LOOK = { on_time: "ok", due_soon: "warn", overdue: "down", met: "ok", missed: "down", none: "off" };
  const DEVICE_LOOK = { OK: "ok", WARN: "warn", DOWN: "down", UNKNOWN: "off" };

  let people = [];
  let devices = [];
  let note = null;                  // {text(), bad} shown above the ticket table
  let openId = 0;                   // work order on screen
  let current = null;               // its latest copy from the server
  let orderNote = null;
  let pending = null;               // a change that needs a second click: {key, send()}
  let drafts = {};                  // unsaved report / step text per work order
  let busy = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });
  const number = (prefix, value) => prefix + "-" + String(value).padStart(4, "0");
  const problem = (err) => {
    const code = err.code || err.message;
    const key = "work.err_" + code;
    return t(key) === key ? code : t(key);
  };

  function when(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return "";
    const lang = typeof global.getLang === "function" && global.getLang() === "en" ? "en-GB" : "th-TH";
    return date.toLocaleString(lang, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  }

  function choices(select, options, value) {
    select.replaceChildren(...options.map(([key, label]) => el("option", { value: key, textContent: label })));
    if (value && !options.some(([key]) => key === value)) {
      select.append(el("option", { value, textContent: value }));
    }
    select.value = value || "";
    return select;
  }
  const priorityOptions = () => ["P1", "P2", "P3", "P4"].map((p) => [p, t("work.p_" + p)]);
  const peopleOptions = () => [["", "-"], ...people.map((p) => [p.username, p.name])];

  function hideMock() {
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
  }

  function showNote(id, message) {
    const box = $(id);
    if (!box) return;
    box.hidden = !message;
    box.textContent = message ? message.text() : "";
    box.className = "fe-msg " + (message && !message.bad ? "ok" : "bad");
  }

  /** Open another page the way a click does, so the leader lines follow. */
  function go(view) {
    const tab = doc.querySelector('.feat[data-view="' + view + '"]');
    if (tab) tab.click();
    else global.showView(view);
  }

  // ── tickets ───────────────────────────────────────────────────────────────

  async function changeTicket(id, change) {
    try {
      await global.apiPost("/api/v1/tickets/" + id, change);
      note = null;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    tickets();
  }

  async function makeOrder(ticketId) {
    try {
      const { data } = await global.apiPost("/api/v1/workorders", { ticket_id: ticketId });
      showOrder(data.workorder.wo_id);
    } catch (err) {
      note = { text: () => problem(err), bad: true };
      tickets();
    }
  }

  function showOrder(woId) {
    openId = woId;
    orderNote = null;
    pending = null;
    go("v-wo");
  }

  function ticketRow(row) {
    const ended = row.status === "done" || row.status === "cancelled";
    const subject = el("td", {}, el("div", { textContent: row.title }));
    const under = [row.device_id, row.incident_id ? t("work.from_incident") : ""].filter(Boolean).join(" · ");
    if (under) subject.append(el("div", { className: "sub", textContent: under }));
    if (row.detail) subject.title = row.detail;

    const level = choices(el("select", {}), priorityOptions(), row.priority);
    level.onchange = () => changeTicket(row.ticket_id, { priority: level.value });
    const who = choices(el("select", {}), peopleOptions(), row.assignee);
    who.onchange = () => changeTicket(row.ticket_id, { assignee: who.value });
    const state = choices(el("select", {}), TICKET_STATUSES.map((s) => [s, t("work.t_" + s)]), row.status);
    state.onchange = () => changeTicket(row.ticket_id, { status: state.value });
    level.disabled = who.disabled = ended;
    level.setAttribute("aria-label", t("table.level"));
    who.setAttribute("aria-label", t("work.f_assignee"));
    state.setAttribute("aria-label", t("table.status"));

    const sla = el("td", {}, pill(t("work.sla_" + row.sla), SLA_LOOK[row.sla] || "off"),
      el("div", { className: "sub", textContent: t("work.due") + " " + when(row.due_at) }));
    const actions = el("div", { className: "mon-actions" });
    if (row.wo_id) actions.append(button(t("work.view_order"), () => showOrder(row.wo_id)));
    if (!ended && !row.wo_id) actions.append(button(t("work.make_order"), () => makeOrder(row.ticket_id), "primary"));
    return el("tr", {},
      el("td", { textContent: number("TKT", row.ticket_id) }), subject,
      el("td", { textContent: row.reporter === "monitoring" ? t("work.reporter_system") : row.reporter }),
      el("td", {}, level), sla, el("td", {}, who), el("td", {}, state), el("td", {}, actions));
  }

  function fillForm() {
    const form = $("tkForm");
    const keep = (name, fallback) => form.elements[name].value || fallback;
    choices(form.elements.priority, priorityOptions(), keep("priority", "P3"));
    choices(form.elements.assignee, peopleOptions(), keep("assignee", ""));
    choices(form.elements.device_id, [["", "-"], ...devices.map((d) =>
      [d.id, d.id + (d.room ? " · " + d.room : "") + (d.source === "lab" ? " · " + t("work.sample") : "")])],
    keep("device_id", ""));
  }

  async function tickets() {
    const body = $("tkRows");
    if (!body) return;
    hideMock();
    let data;
    try {
      ({ data } = await global.apiFetch("/api/v1/tickets" + ($("tkClosed").checked ? "?closed=1" : "")));
    } catch (err) {
      showNote("tkMsg", { text: () => problem(err), bad: true });
      body.replaceChildren();
      return;
    }
    people = data.people || [];
    devices = data.devices || [];
    fillForm();
    $("tkNew").disabled = !data.ready;
    showNote("tkMsg", data.ready ? note : { text: () => t("work.err_db_update_needed"), bad: true });
    note = null;
    const rows = data.tickets || [];
    if (!rows.length) {
      body.replaceChildren(el("tr", {}, el("td", { colSpan: 8, className: "empty-msg", textContent: t("work.no_tickets") })));
      return;
    }
    body.replaceChildren(...rows.map(ticketRow));
  }

  async function submitTicket(event) {
    event.preventDefault();
    const form = $("tkForm");
    const values = Object.fromEntries(["title", "reporter", "priority", "device_id", "assignee", "detail"]
      .map((name) => [name, form.elements[name].value.trim()]));
    try {
      const { data } = await global.apiPost("/api/v1/tickets", values);
      form.reset();
      form.hidden = true;
      note = { text: () => t("work.created") + " " + number("TKT", data.ticket.ticket_id), bad: false };
    } catch (err) {
      showNote("tkMsg", { text: () => problem(err), bad: true });   // keep what was typed
      return;
    }
    tickets();
  }

  /** From the incidents page: the incident's ticket, opened now if it has none. */
  async function fromIncident(incidentId) {
    try {
      const { data } = await global.apiPost("/api/v1/tickets", { incident_id: incidentId });
      const label = number("TKT", data.ticket.ticket_id);
      note = { text: () => t(data.created ? "work.created" : "work.exists") + " " + label, bad: false };
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    go("v-tkt");
  }

  // ── work orders ───────────────────────────────────────────────────────────

  async function change(payload) {
    if (busy || !current) return;
    busy = true;
    const woId = current.wo_id;
    try {
      const { data } = await global.apiPost("/api/v1/workorders/" + woId, { version: current.version, ...payload });
      current = data.workorder;
      orderNote = null;
      pending = null;
      if (payload.report !== undefined) delete draft(woId).report;
      if (payload.add_step !== undefined) delete draft(woId).step;
    } catch (err) {
      const code = err.code || "";
      orderNote = { text: () => problem(err), bad: true };
      // Finishing with something not right: offer to finish anyway, said out loud.
      pending = payload.status === "done" && (code === "device_not_ok" || code === "steps_left" || code === "report_needed")
        ? { key: "work.finish_anyway", send: () => change({ status: "done", confirm: true }) } : null;
      if (code === "changed" || code === "order_ended") {
        busy = false;
        await orders();
        return;
      }
    }
    busy = false;
    await orders();
  }

  const draft = (woId) => (drafts[woId] = drafts[woId] || {});

  function section(title, ...kids) {
    return el("div", { className: "wk-part" }, el("b", { textContent: title }), ...kids);
  }

  function stepRow(step, index, ended) {
    const box = el("input", { type: "checkbox", checked: step.done, disabled: ended });
    const label = step.key ? t("work.step_" + step.key) : step.text;
    const row = el("div", { className: "wk-step" + (step.done ? " done" : "") },
      el("label", {}, box, el("span", { textContent: label })));
    if (step.risk) row.append(pill(t("work.risk"), "warn"));
    if (step.done) row.append(el("span", { className: "sub", textContent: step.by + " · " + when(step.at) }));
    box.onchange = () => {
      if (box.checked && step.risk) {                    // ask before, not after
        box.checked = false;
        pending = { key: "work.approved", index, send: () => change({ step: { index, done: true }, confirm: true }) };
        orderNote = { text: () => t("work.err_approval_needed"), bad: true };
        draw();
        return;
      }
      change({ step: { index, done: box.checked } });
    };
    if (pending && pending.index === index) {
      row.append(button(t(pending.key), pending.send, "danger"));
      if (orderNote) row.append(el("span", { className: "mon-warn", role: "status", textContent: orderNote.text() }));
    }
    return row;
  }

  function draw() {
    const pane = $("woDetail");
    if (!pane) return;
    const order = current;
    if (!order) {
      pane.replaceChildren(el("div", { className: "h", textContent: t("map.select_wo") }));
      return;
    }
    const body = order.body;
    const ended = order.status === "done" || order.status === "cancelled";
    const head = el("div", { className: "h" },
      el("span", { textContent: number("WO", order.wo_id) + " · " + body.title }),
      pill(t("work.o_" + order.status), order.status === "done" ? "ok" : order.status === "escalated" ? "down" : "info"));
    const content = el("div", { className: "wk-body" });

    const said = () => el("div", { className: "fe-msg bad", role: "status", textContent: orderNote.text() });

    const place = [body.floor, body.room].filter(Boolean).join(" / ");
    const where = el("div", { className: "mon-actions" },
      el("span", { textContent: [body.device_id || t("work.no_device"), place].filter(Boolean).join(" · ") }));
    if (order.device_status) {
      where.append(pill(order.device_status, DEVICE_LOOK[order.device_status] || "off"),
        button(t("work.recheck"), () => orders()));
    }
    content.append(section(t("work.where"), where,
      el("div", { className: "sub", textContent: number("TKT", order.ticket_id)
        + (body.assignee ? " · " + body.assignee : "") })));

    content.append(section(t("work.prepare"),
      el("div", { textContent: body.tools.map((tool) => t("work.tool_" + tool)).join(" · ") }),
      el("div", { className: "mon-warn", textContent: t("work.safety") })));
    content.append(section(t("work.impact"),
      el("div", { textContent: body.impact.length ? body.impact.join(", ") : t("work.no_impact") })));

    const steps = section(t("work.steps"));
    if (!body.reviewed) steps.append(el("div", { className: "mon-warn", textContent: t("work.unreviewed") }));
    steps.append(...body.steps.map((step, index) => stepRow(step, index, ended)));
    if (!ended) {
      const extra = el("input", { maxLength: 200, value: draft(order.wo_id).step || "", placeholder: t("work.add_step_hint") });
      extra.setAttribute("aria-label", t("work.add_step_hint"));
      extra.oninput = () => { draft(order.wo_id).step = extra.value; };
      steps.append(el("div", { className: "wk-add" }, extra,
        button(t("work.add_step"), () => { if (extra.value.trim()) change({ add_step: extra.value }); })));
    }
    content.append(steps);

    const text = el("textarea", { rows: 4, maxLength: 4000, disabled: ended,
      value: draft(order.wo_id).report !== undefined ? draft(order.wo_id).report : body.report });
    text.setAttribute("aria-label", t("work.report"));
    text.oninput = () => { draft(order.wo_id).report = text.value; };
    const report = section(t("work.report"), text);
    if (!ended) report.append(button(t("work.save_report"), () => change({ report: text.value })));
    if (body.closed_despite.length) {
      report.append(el("div", { className: "mon-warn",
        textContent: t("work.closed_despite") + " " + body.closed_despite.map((c) => t("work.err_" + c)).join(" · ") }));
    }
    content.append(report);

    if (!ended) {
      const moves = el("div", { className: "mon-actions" },
        ...ORDER_MOVES.filter((s) => s !== order.status)
          .map((s) => button(t("work.go_" + s), () => change({ status: s }))),
        button(t("work.go_done"), async () => {
          // A report still in the box is saved first, so finishing does not lose it.
          if (draft(order.wo_id).report !== undefined) await change({ report: draft(order.wo_id).report });
          change({ status: "done" });
        }, "primary"));
      if (pending && pending.index === undefined) moves.append(button(t(pending.key), pending.send, "danger"));
      if (orderNote && !(pending && pending.index !== undefined)) content.append(said());
      content.append(moves);
    }
    pane.replaceChildren(head, content);
  }

  async function orders() {
    const list = $("woList");
    if (!list) return;
    hideMock();
    let data;
    try {
      ({ data } = await global.apiFetch("/api/v1/workorders"));
    } catch (err) {
      list.replaceChildren(el("div", { className: "fe-msg bad", textContent: problem(err) }));
      return;
    }
    const rows = data.workorders || [];
    $("woCount").textContent = rows.length + t("msg.items_count");
    if (!rows.some((r) => r.wo_id === openId)) openId = rows.length ? rows[0].wo_id : 0;
    if (!rows.length) {
      list.replaceChildren(el("div", { className: "empty-msg",
        textContent: t(data.ready ? "work.no_orders" : "work.err_db_update_needed") }));
      current = null;
      draw();
      return;
    }
    list.replaceChildren(...rows.map((row) => {
      const item = el("button", { type: "button", className: "row click wk-item" + (row.wo_id === openId ? " on" : "") },
        pill(t("work.o_" + row.status), row.status === "done" ? "ok" : "info"),
        el("div", { className: "grow" }, el("div", { textContent: number("WO", row.wo_id) + " " + row.title }),
          el("div", { className: "m", textContent: [row.device_id, row.room, row.steps_done + "/" + row.steps]
            .filter(Boolean).join(" · ") })));
      item.setAttribute("aria-pressed", String(row.wo_id === openId));
      item.onclick = () => { openId = row.wo_id; orderNote = null; pending = null; orders(); };
      return item;
    }));
    try {
      const reply = await global.apiFetch("/api/v1/workorders/" + openId);
      current = reply.data.workorder;
    } catch (err) {
      current = null;
      orderNote = { text: () => problem(err), bad: true };
    }
    draw();
  }

  function wire() {
    if (!$("tkForm")) return;
    $("tkForm").addEventListener("submit", submitTicket);
    $("tkNew").addEventListener("click", () => {
      $("tkForm").hidden = false;
      fillForm();
      $("tkForm").elements.title.focus();
    });
    $("tkCancel").addEventListener("click", () => { $("tkForm").reset(); $("tkForm").hidden = true; });
    $("tkClosed").addEventListener("change", tickets);
  }
  wire();

  global.workViews = { tickets, orders, fromIncident };
})(window);
