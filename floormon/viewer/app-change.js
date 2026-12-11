/**
 * app-change.js — change management: the calendar of changes, one change in full, asking for one,
 * approving it, running it, checking it afterwards, and putting it back.
 *
 * The server decides the risk level, who may approve and what is missing; this page only shows that and
 * sends what the person pressed.  Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const TOUCHES = ["accounts", "data", "network", "server", "security", "backup", "database", "device", "software"];
  const LOOK = { draft: "info", submitted: "warn", approved: "info", implementing: "info", verified: "ok", failed: "down",
    rolled_back: "warn", closed: "info", cancelled: "info", rejected: "info", expired: "info" };
  const RISK_LOOK = { R1: "ok", R2: "warn", R3: "down" };

  let data = null;          // the calendar
  let selected = "";        // change id being looked at
  let detail = null;
  let form = null;          // null, or {id} (edit) / {} (new)
  let note = null;
  let busy = false;
  let askAgainFor = "";     // change id that wants the password typed again before it can be approved

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick, disabled: busy });
  const when = (iso) => (iso ? new Date(iso).toLocaleString(global.getLang ? global.getLang() : undefined, { dateStyle: "short", timeStyle: "short" }) : "-");
  const window_ = (row) => when(row.planned_start) + " → " + when(row.planned_end);

  function problem(err) {
    const code = String(err.code || err.message || "").split(":")[0];
    for (const prefix of ["chg.err_", "req.err_", "work.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code.startsWith("bad_") ? t("chg.err_bad_input") : code;
  }

  async function load() {
    try {
      data = (await global.apiFetch("/api/v1/changes")).data;
      if (selected) detail = (await global.apiFetch("/api/v1/changes/" + selected)).data;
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

  function act(id, route, body, done) {
    return run(async () => { await global.apiPost("/api/v1/changes/" + id + "/" + route, body || {}); }, done);
  }

  function facts(pairs) {
    const list = el("dl", { className: "sum-facts" });
    for (const [key, value] of pairs) {
      list.append(el("dt", { textContent: t(key) }), el("dd", { textContent: String(value) }));
    }
    return list;
  }

  // ── the calendar ─────────────────────────────────────────────────────────

  function row(item) {
    const node = el("div", { className: "row click", tabIndex: 0, role: "button" },
      el("div", { className: "grow" }, el("b", { textContent: item.title }), sub(window_(item) + " · " + item.requester_sub)),
      pill(t("chg.risk_" + item.risk), RISK_LOOK[item.risk] || "info"),
      pill(t("chg.state_" + item.state), LOOK[item.state] || "info"));
    const open = () => { selected = item.change_id; form = null; note = null; load(); };
    node.onclick = open;
    node.onkeydown = (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); } };
    return node;
  }

  function group(titleKey, rows) {
    return el("div", { className: "card job-card" }, el("b", { textContent: t(titleKey) + " (" + rows.length + ")" }),
      rows.length ? el("div", { className: "list" }, ...rows.map(row)) : sub(t("chg.none")));
  }

  function calendar() {
    const all = data.changes;
    const mine = (states) => all.filter((c) => states.includes(c.state));
    const finished = mine(["verified", "failed", "rolled_back", "closed", "cancelled", "rejected", "expired"]).slice(-15).reverse();
    const stats = data.statistics;
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("chg.numbers") }));
    box.append(facts([["chg.total", stats.total], ["chg.failure_rate", stats.failure_rate === null ? "-" : Math.round(stats.failure_rate * 100) + "%"],
      ["chg.emergency", stats.emergency]]));
    const head = el("div", { className: "mon-actions" });
    if (data.can_ask) head.append(button(t("chg.new"), () => { form = {}; selected = ""; detail = null; draw(); }, "primary"));
    return [head, box, group("chg.g_running", mine(["implementing", "approved"])), group("chg.g_waiting", mine(["submitted", "draft"])),
      group("chg.g_finished", finished)];
  }

  // ── one change ───────────────────────────────────────────────────────────

  // whoever asked, or rewrote the plan, neither approves nor reviews it (the server refuses too); the one
  // exception, an only IT administrator approving a plan they edited, is for the server to say
  const wrote = (d) => d.requester_sub === data.me.sub || d.events.some((e) => e.event === "edited" && e.by === data.me.sub);

  function canApprove(d) {
    const role = data.me.role;
    const allowed = d.risk === "R3" ? ["it_admin", "owner"] : ["it_admin"];
    return d.state === "submitted" && allowed.includes(role) && (!wrote(d) || d.may_approve_own_edit) && !d.approvals.some((a) => a.sub === data.me.sub);
  }

  // R2 wants the password again: the server says so, and this asks for it (the same step-up as the approval requests)
  function approve(d, password) {
    return run(async () => {
      try {
        if (password) await global.apiPost("/api/v1/approval-requests/step-up", { password });
        await global.apiPost("/api/v1/changes/" + d.change_id + "/approve", { seen_hash: d.plan_hash });
        askAgainFor = "";
        note = { text: () => t("chg.done_approve"), bad: false };
      } catch (err) {
        if (String(err.code || err.message || "").startsWith("needs_step_up")) askAgainFor = d.change_id;
        throw err;
      }
    });
  }

  function passwordRow(d) {
    const pass = el("input", { type: "password", maxLength: 200, autocomplete: "current-password" });
    pass.setAttribute("aria-label", t("chg.password"));
    pass.placeholder = t("chg.password");
    const go = () => { const word = pass.value; pass.value = ""; approve(d, word); };
    pass.onkeydown = (event) => { if (event.key === "Enter") go(); };
    return el("div", { className: "mon-actions" }, pass, button(t("chg.step_up_go"), go, "primary"));
  }

  function actions(d) {
    const mineOrAdmin = d.requester_sub === data.me.sub || data.me.role === "it_admin";
    const bar = el("div", { className: "mon-actions" });
    const add = (key, route, look, body) => bar.append(button(t(key), () => act(d.change_id, route, body, "chg.done_" + route), look));
    if (["draft", "submitted"].includes(d.state) && mineOrAdmin) bar.append(button(t("chg.edit"), () => { form = { id: d.change_id }; draw(); }));
    if (d.state === "draft" && mineOrAdmin) add("chg.submit", "submit", "primary");
    if (canApprove(d)) {
      bar.append(button(t("chg.approve"), () => approve(d, ""), "primary"));
      bar.append(el("input", { type: "text", maxLength: 300, id: "chgReason", placeholder: t("chg.reject_reason") }),
        button(t("chg.reject"), () => act(d.change_id, "reject", { reason: $("chgReason").value }, "chg.done_reject")));
    }
    if (d.state === "approved" && mineOrAdmin) add("chg.start", "start", "primary");
    if (d.state === "implementing" && mineOrAdmin) bar.append(button(t("chg.rolled_back"), () => rollback(d)));
    if (["verified", "rolled_back"].includes(d.state) && mineOrAdmin) add("chg.close", "close", "primary");
    if (["draft", "submitted", "approved"].includes(d.state) && mineOrAdmin) add("chg.cancel", "cancel");
    return bar;
  }

  let noteBox = el("textarea", { rows: 2, maxLength: 300 });

  function rollback(d) {
    return act(d.change_id, "rolled-back", { note: noteBox.value.trim() || t("chg.rolled_back_default") }, "chg.done_rolled-back");
  }

  function checksForm(d) {
    const boxes = d.data.verify_steps.map((step) => {
      const ok = el("input", { type: "checkbox" });
      return { ok, label: el("label", { className: "auto-level" }, ok, el("span", { textContent: step })) };
    });
    const card = el("div", { className: "card job-card" }, el("b", { textContent: t("chg.checks") }), sub(t("chg.checks_note")),
      ...boxes.map((b) => b.label), el("label", {}, el("span", { textContent: t("chg.note") }), noteBox),
      el("div", { className: "mon-actions" }, button(t("chg.report"), () =>
        act(d.change_id, "complete", { results: boxes.map((b) => ({ ok: b.ok.checked })), note: noteBox.value }, "chg.done_complete"), "primary"),
      button(t("chg.rolled_back"), () => rollback(d))));
    return card;
  }

  function reviewForm(d) {
    const text = el("textarea", { rows: 3, maxLength: 500 });
    return el("div", { className: "card job-card" }, el("b", { textContent: t("chg.review") }), sub(t("chg.review_note")), text,
      el("div", { className: "mon-actions" }, button(t("chg.review_save"), () => act(d.change_id, "review", { note: text.value }, "chg.done_review"))));
  }

  function reasonText(reason) {
    // "touches security, accounts" names things; the others are fixed sentences
    if (reason.startsWith("touches ")) {
      return t("chg.reason_touches") + " " + reason.slice(8).split(", ").map((x) => t("chg.touch_" + x)).join(", ");
    }
    return t("chg.reason_" + reason.replace(/ /g, "_"));
  }

  function detailCard() {
    const d = detail;
    const box = el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, el("b", { textContent: d.data.title }), pill(t("chg.state_" + d.state), LOOK[d.state] || "info"),
        pill(t("chg.risk_" + d.risk), RISK_LOOK[d.risk] || "info"),
        pill(t("chg.cat_" + d.data.category), d.data.category === "emergency" ? "warn" : "info")),
      el("div", { textContent: d.data.description }));
    if (d.reasons.length) box.append(sub(t("chg.why_risk") + " " + d.reasons.map(reasonText).join(" · ")));
    if (d.missing.length && d.state === "draft") {
      box.append(el("div", { className: "fe-msg bad", textContent: t("chg.missing") + " " + d.missing.map((m) => t("chg.f_" + m)).join(", ") }));
    }
    box.append(facts([
      ["chg.f_window", window_(d.data)], ["chg.f_impact", t("chg.impact_" + d.data.impact)],
      ["chg.f_touches", d.data.touches.map((x) => t("chg.touch_" + x)).join(", ") || "-"],
      ["chg.f_affected", d.data.affected.join(", ")], ["chg.f_downtime", d.data.downtime_minutes + " " + t("chg.minutes")],
      ["chg.f_reversible", t(d.data.reversible ? "chg.yes" : "chg.no") + (d.data.rollback_tested ? " · " + t("chg.tested") : "")],
      ["chg.f_rollback_plan", d.data.rollback_plan || "-"], ["chg.f_backup_ref", d.data.backup_ref || "-"],
      ["chg.f_verify_steps", d.data.verify_steps.join(" | ") || "-"], ["chg.f_requester", d.requester_sub],
      ["chg.f_plan", d.plan_hash.slice(0, 12)]]));
    if (d.checks) {
      box.append(el("b", { textContent: t("chg.checks") }), ...d.checks.map((c) => el("div", { className: c.ok ? "ok" : "down",
        textContent: (c.ok ? t("chg.passed") : t("chg.not_passed")) + " · " + c.step })));
    }
    if (d.review) box.append(sub(t("chg.reviewed_by") + " " + d.review.by + ": " + d.review.note));
    box.append(el("b", { textContent: t("chg.approvals") }));
    box.append(d.approvals.length ? el("div", {}, ...d.approvals.map((a) => sub(a.sub + " (" + a.role + ") · " + when(a.ts)))) : sub(t("chg.no_approvals")));
    box.append(actions(d));
    if (askAgainFor === d.change_id && canApprove(d)) box.append(sub(t("chg.step_up_note")), passwordRow(d));
    box.append(el("b", { textContent: t("chg.history") }),
      ...d.events.slice(-10).reverse().map((e) => sub(when(e.ts) + " · " + e.by + " · " + t("chg.ev_" + e.event) + (e.note ? " · " + e.note : ""))));
    const parts = [box];
    if (d.state === "implementing") parts.push(checksForm(d));
    if (["verified", "failed", "rolled_back"].includes(d.state) && ["it_admin", "owner"].includes(data.me.role) && !wrote(d) && !d.review) {
      parts.push(reviewForm(d));
    }
    if (d.state === "failed") parts.push(el("div", { className: "fe-msg bad", textContent: t("chg.failed_note") },
      button(t("chg.rolled_back"), () => rollback(d))));
    return parts;
  }

  // ── asking for a change ──────────────────────────────────────────────────

  function field(labelKey, control, hintKey) {
    const wrap = el("label", { className: "chg-field" }, el("span", { textContent: t(labelKey) }), control);
    if (hintKey) wrap.append(sub(t(hintKey)));
    return wrap;
  }

  function localValue(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + "T" + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }
  const lines = (text) => text.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);

  function formCard() {
    const old = form.id && detail ? detail.data : {};
    const text = (value, extra) => el("input", Object.assign({ type: "text", value: value || "" }, extra || {}));
    const area = (value, rows) => el("textarea", { rows, value: value || "" });
    const select = (values, current, label) => {
      const node = el("select", {}, ...values.map((v) => el("option", { value: v, textContent: t(label + v) })));
      node.value = current || values[0];
      return node;
    };
    const f = {
      title: text(old.title, { maxLength: 120 }), description: area(old.description, 3),
      category: select(["normal", "emergency"], old.category, "chg.cat_"), impact: select(["low", "medium", "high"], old.impact, "chg.impact_"),
      affected: area((old.affected || []).join("\n"), 2), downtime: text(String(old.downtime_minutes || 0), { inputMode: "numeric" }),
      reversible: el("input", { type: "checkbox", checked: old.reversible !== false }), tested: el("input", { type: "checkbox", checked: !!old.rollback_tested }),
      rollback: area(old.rollback_plan, 3), backup: text(old.backup_ref, { maxLength: 200 }), verify: area((old.verify_steps || []).join("\n"), 3),
      start: el("input", { type: "datetime-local", value: localValue(old.planned_start) }), end: el("input", { type: "datetime-local", value: localValue(old.planned_end) }),
    };
    const touches = TOUCHES.map((name) => {
      const box = el("input", { type: "checkbox", value: name, checked: (old.touches || []).includes(name) });
      return { box, label: el("label", { className: "auto-level" }, box, el("span", { textContent: t("chg.touch_" + name) })) };
    });
    const save = () => run(async () => {
      const body = {
        title: f.title.value, description: f.description.value, category: f.category.value, impact: f.impact.value,
        touches: touches.filter((x) => x.box.checked).map((x) => x.box.value), affected: lines(f.affected.value),
        downtime_minutes: Number(f.downtime.value) || 0, reversible: f.reversible.checked, rollback_tested: f.tested.checked,
        rollback_plan: f.rollback.value, backup_ref: f.backup.value, verify_steps: lines(f.verify.value),
        planned_start: f.start.value ? new Date(f.start.value).toISOString() : "", planned_end: f.end.value ? new Date(f.end.value).toISOString() : "",
      };
      const reply = form.id ? await global.apiPost("/api/v1/changes/" + form.id + "/edit", body) : await global.apiPost("/api/v1/changes", body);
      selected = form.id || reply.data.change_id;
      form = null;
      note = { text: () => t("chg.saved_draft"), bad: false };
    });
    return el("div", { className: "card job-card" }, el("b", { textContent: t(form.id ? "chg.edit" : "chg.new") }), sub(t("chg.form_note")),
      field("chg.f_title", f.title), field("chg.f_description", f.description), field("chg.f_category", f.category), field("chg.f_impact", f.impact, "chg.h_impact"),
      el("b", { textContent: t("chg.f_touches") }), ...touches.map((x) => x.label), field("chg.f_affected", f.affected, "chg.h_affected"),
      field("chg.f_downtime", f.downtime), el("label", { className: "auto-level" }, f.reversible, el("span", { textContent: t("chg.f_reversible") })),
      el("label", { className: "auto-level" }, f.tested, el("span", { textContent: t("chg.tested") })),
      field("chg.f_rollback_plan", f.rollback), field("chg.f_backup_ref", f.backup), field("chg.f_verify_steps", f.verify, "chg.h_verify"),
      field("chg.f_start", f.start), field("chg.f_end", f.end),
      el("div", { className: "mon-actions" }, button(t("chg.save_draft"), save, "primary"), button(t("chg.back"), () => { form = null; draw(); })));
  }

  // ── the page ─────────────────────────────────────────────────────────────

  function draw() {
    const node = $("chgCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data && data.ready === false) parts.push(el("div", { className: "fe-msg bad", textContent: t("chg.not_ready") }));
    else if (data) {
      if (form) parts.push(formCard());
      else {
        if (detail && selected) {
          parts.push(button(t("chg.back"), () => { selected = ""; detail = null; draw(); }), ...detailCard());
        } else parts.push(...calendar());
      }
    }
    node.replaceChildren(...parts);
  }

  function show() {
    if (!$("chgCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    form = null;
    selected = "";
    detail = null;
    askAgainFor = "";
    noteBox = el("textarea", { rows: 2, maxLength: 300 });
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
  global.changeViews = { show };
})(window);
