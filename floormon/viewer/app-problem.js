/**
 * app-problem.js — problem management: patterns that keep coming back, the problems made from them, the
 * known errors with their workaround, and the road from "being looked at" to "fixed and quiet".
 *
 * The server keeps the rules (who may confirm a cause, what a fix must be, when a problem may close);
 * this page shows the result and sends what the person pressed.  Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const LOOK = { open: "warn", investigating: "info", known_error: "warn", resolved: "ok", closed: "info", rejected: "info" };

  let data = null;          // the board
  let candidates = [];
  let known = [];
  let selected = "";
  let detail = null;
  let changes = [];         // finished changes a fix may point to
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
  const when = (iso) => (iso ? new Date(iso).toLocaleString(global.getLang ? global.getLang() : undefined, { dateStyle: "short", timeStyle: "short" }) : "-");

  function problem(err) {
    const code = String(err.code || err.message || "").split(":")[0];
    for (const prefix of ["prb.err_", "work.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code.startsWith("bad_") ? t("prb.err_bad_input") : code;
  }

  async function load() {
    try {
      data = (await global.apiFetch("/api/v1/problems")).data;
      if (data.ready) {
        candidates = (await global.apiFetch("/api/v1/problems/candidates")).data.candidates;
        known = (await global.apiFetch("/api/v1/problems/known-errors")).data.known_errors;
        if (selected) detail = (await global.apiFetch("/api/v1/problems/" + selected)).data;
      }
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

  const act = (id, route, body, done) => run(async () => { await global.apiPost("/api/v1/problems/" + id + "/" + route, body || {}); }, done);

  function facts(pairs) {
    const list = el("dl", { className: "sum-facts" });
    for (const [key, value] of pairs) {
      list.append(el("dt", { textContent: t(key) }), el("dd", { textContent: String(value) }));
    }
    return list;
  }

  // ── the board ────────────────────────────────────────────────────────────

  function candidateRow(item) {
    return el("div", { className: "row" },
      el("div", { className: "grow" }, el("b", { textContent: t("sum.k_" + item.kind) + (item.subject ? " · " + item.subject : "") }),
        sub(t("sum.count") + " " + item.count + " · " + item.days + " " + t("sum.days"))),
      button(t("prb.make"), () => run(async () => {
        const reply = await global.apiPost("/api/v1/problems/from-signal", { key: item.key });
        selected = reply.data.problem_id;
      }, "prb.made"), "primary"));
  }

  function knownRow(item) {
    return el("div", { className: "row" }, el("div", { className: "grow" },
      el("div", { className: "mon-actions" }, el("b", { textContent: item.title }), pill(t(item.confirmed ? "prb.confirmed" : "prb.unconfirmed"), item.confirmed ? "ok" : "warn")),
      sub(t("prb.f_workaround") + ": " + item.workaround), sub(t("prb.f_cause") + ": " + item.root_cause)));
  }

  function problemRow(item) {
    const node = el("div", { className: "row click", tabIndex: 0, role: "button" },
      el("div", { className: "grow" }, el("b", { textContent: item.title }),
        sub((item.subject ? item.subject + " · " : "") + t("prb.links") + " " + item.links + (item.owner ? " · " + item.owner : "")
          + (item.reopened ? " · " + t("prb.reopened") + " " + item.reopened : ""))),
      pill(t("prb.state_" + item.state), LOOK[item.state] || "info"));
    const open = () => { selected = item.problem_id; note = null; load(); };
    node.onclick = open;
    node.onkeydown = (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); } };
    return node;
  }

  function section(titleKey, rows, emptyKey) {
    return el("div", { className: "card job-card" }, el("b", { textContent: t(titleKey) + " (" + rows.length + ")" }),
      rows.length ? el("div", { className: "list" }, ...rows) : sub(t(emptyKey)));
  }

  function newForm() {
    const title = el("input", { type: "text", maxLength: 140 });
    const description = el("textarea", { rows: 3 });
    const subject = el("input", { type: "text", maxLength: 80 });
    return el("div", { className: "card job-card" }, el("b", { textContent: t("prb.new") }),
      el("label", {}, el("span", { textContent: t("prb.f_title") }), title),
      el("label", {}, el("span", { textContent: t("prb.f_description") }), description),
      el("label", {}, el("span", { textContent: t("prb.f_subject") }), subject), sub(t("prb.h_subject")),
      el("div", { className: "mon-actions" }, button(t("prb.create"), () => run(async () => {
        const reply = await global.apiPost("/api/v1/problems", { title: title.value, description: description.value, subject: subject.value });
        selected = reply.data.problem_id;
      }, "prb.made"), "primary")));
  }

  function board() {
    const stats = data.statistics;
    const parts = [
      el("div", { className: "card job-card" }, el("b", { textContent: t("chg.numbers") }),
        facts([["chg.total", stats.total], ["prb.known_errors", stats.known_errors], ["prb.unconfirmed_known", stats.unconfirmed_known_errors],
          ["prb.reopened", stats.reopened]]))];
    if (data.can_write) parts.push(section("prb.candidates", candidates.map(candidateRow), "prb.no_candidates"));
    parts.push(section("prb.known", known.map(knownRow), "prb.no_known"));
    parts.push(section("prb.board", data.problems.map(problemRow), "prb.none"));
    if (data.can_write) parts.push(newForm());
    return parts;
  }

  // ── one problem ──────────────────────────────────────────────────────────

  function causeForm(d) {
    const cause = el("textarea", { rows: 3, value: d.root_cause });
    const workaround = el("textarea", { rows: 3, value: d.workaround });
    return el("div", { className: "card job-card" }, el("b", { textContent: t("prb.cause_form") }), sub(t("prb.cause_note")),
      el("label", {}, el("span", { textContent: t("prb.f_cause") }), cause),
      el("label", {}, el("span", { textContent: t("prb.f_workaround") }), workaround),
      el("div", { className: "mon-actions" }, button(t("prb.save_cause"), () =>
        act(d.problem_id, "cause", { root_cause: cause.value, workaround: workaround.value }, "prb.saved"), "primary")));
  }

  function confirmForm(d) {
    const evidence = el("textarea", { rows: 2, maxLength: 1000 });
    return el("div", { className: "card job-card" }, el("b", { textContent: t("prb.confirm") }), sub(t("prb.confirm_note")), evidence,
      el("div", { className: "mon-actions" }, button(t("prb.confirm"), () =>
        act(d.problem_id, "confirm-cause", { evidence: evidence.value }, "prb.confirmed_done"), "primary")));
  }

  function resolveForm(d) {
    const pick = el("select", {}, el("option", { value: "", textContent: t("prb.no_change") }),
      ...changes.map((c) => el("option", { value: c.change_id, textContent: c.title + " · " + t("chg.state_" + c.state) })));
    const fixNote = el("textarea", { rows: 2, maxLength: 500 });
    return el("div", { className: "card job-card" }, el("b", { textContent: t("prb.resolve") }), sub(t("prb.resolve_note")),
      el("label", {}, el("span", { textContent: t("prb.fix_change") }), pick),
      el("label", {}, el("span", { textContent: t("prb.fix_note") }), fixNote),
      el("div", { className: "mon-actions" }, button(t("prb.resolve"), () =>
        act(d.problem_id, "resolve", { fix_change: pick.value, fix_note: fixNote.value }, "prb.resolved_done"), "primary")));
  }

  function detailCard() {
    const d = detail;
    const staff = data.can_write;
    const admin = ["it_admin"].includes(data.me.role);
    const box = el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, el("b", { textContent: d.title }), pill(t("prb.state_" + d.state), LOOK[d.state] || "info"),
        d.cause ? pill(t("prb.confirmed"), "ok") : pill(t("prb.unconfirmed"), "warn")),
      el("div", { textContent: d.description }),
      facts([["prb.f_subject", d.subject || "-"], ["prb.f_owner", d.owner || "-"], ["prb.f_cause", d.root_cause || "-"],
        ["prb.f_workaround", d.workaround || "-"], ["prb.f_review_by", d.review_by || "-"],
        ["prb.f_incidents", d.incidents.map((i) => i.slice(0, 8)).join(", ") || "-"],
        ["prb.f_tickets", d.tickets.map((n) => "TKT-" + String(n).padStart(4, "0")).join(", ") || "-"],
        ["prb.f_fix", d.fix ? (d.fix.change ? t("prb.fix_change") + " " + d.fix.change : d.fix.note) : "-"]]));
    if (d.cause) box.append(sub(t("prb.confirmed_by") + " " + d.cause.by + " · " + when(d.cause.ts) + " · " + d.cause.evidence));
    const bar = el("div", { className: "mon-actions" });
    if (staff && d.state === "open") bar.append(button(t("prb.investigate"), () => act(d.problem_id, "investigate", {}, "prb.started"), "primary"));
    if (staff && d.state === "investigating") bar.append(button(t("prb.known_error"), () => act(d.problem_id, "known-error", {}, "prb.known_done")));
    if (admin && d.state === "resolved") bar.append(button(t("prb.close"), () => act(d.problem_id, "close", {}, "prb.closed_done"), "primary"));
    if (admin && ["open", "investigating"].includes(d.state)) {
      const why = el("input", { type: "text", maxLength: 300, id: "prbReason", placeholder: t("prb.reject_reason") });
      bar.append(why, button(t("prb.reject"), () => act(d.problem_id, "reject", { reason: why.value }, "prb.rejected_done")));
    }
    if (bar.childNodes.length) box.append(bar);
    box.append(el("b", { textContent: t("chg.history") }),
      ...d.events.slice(-10).reverse().map((e) => sub(when(e.ts) + " · " + e.by + " · " + t("prb.ev_" + e.event) + (e.note ? " · " + e.note : ""))));
    const parts = [button(t("chg.back"), () => { selected = ""; detail = null; draw(); }), box];
    if (staff && ["investigating", "known_error"].includes(d.state)) parts.push(causeForm(d));
    if (admin && ["investigating", "known_error"].includes(d.state) && d.root_cause) parts.push(confirmForm(d));
    if (staff && ["investigating", "known_error"].includes(d.state) && d.cause) parts.push(resolveForm(d));
    return parts;
  }

  // ── the page ─────────────────────────────────────────────────────────────

  function draw() {
    const node = $("prbCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data && data.ready === false) parts.push(el("div", { className: "fe-msg bad", textContent: t("prb.not_ready") }));
    else if (data) parts.push(...(selected && detail ? detailCard() : board()));
    node.replaceChildren(...parts);
  }

  async function loadChanges() {
    try {
      const reply = await global.apiFetch("/api/v1/changes");
      changes = (reply.data.changes || []).filter((c) => ["verified", "closed"].includes(c.state));
    } catch (err) {
      changes = [];                       // the page still works; a fix can be written as a note
    }
  }

  function show() {
    if (!$("prbCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    selected = "";
    detail = null;
    loadChanges().then(load);
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
  global.problemViews = { show };
})(window);
