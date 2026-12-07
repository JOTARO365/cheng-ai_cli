/**
 * app-depts.js — department administration (T-82): the departments with their policy, the canary test, and a form that asks for a
 * new department.  Asking changes nothing: it makes an approval request (R3) that the owner or another IT administrator approves
 * on the approvals page; only then can the row be written.  Only an IT administrator sees the page.
 *
 * Usage and budget per department are not measured yet, and the page says so instead of showing numbers.
 * Security (D19): textContent only — a name that somebody typed is shown as text.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const has = (key) => t(key) !== key;
  const LOOK = { public: "ok", internal: "info", confidential: "warn" };
  const EVERY_MS = 15000;

  let data = null;
  let note = null;
  let busy = false;
  let timer = null;
  let pending = null;                                   // { approval_id, body } of the request this page has just made
  const form = { kind: "general", id: "", name: "", data_class: "internal", isolation: "2" };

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
    return has("dp.err_" + code) ? t("dp.err_" + code) : code;
  }

  async function load(quiet) {
    if (busy) return;
    busy = true;
    if (!quiet) { note = null; draw(); }
    try {
      data = (await global.apiFetch("/api/v1/departments/policy")).data;
      if (quiet) note = null;
    } catch (err) {
      data = null;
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

  function formBody() {
    return { kind: form.kind, id: form.id.trim(), name: form.name.trim() || form.id.trim(), data_class: form.data_class, isolation: Number(form.isolation) };
  }

  async function ask() {
    const body = formBody();
    const res = await post("/api/v1/departments/request", body);
    if (!res) return;
    pending = { approval_id: res.data.approval_id, body };
    note = { text: () => t("dp.asked"), bad: false };
    busy = false;
    draw();
  }

  async function apply() {
    if (!pending) return;
    const res = await post("/api/v1/departments/apply", Object.assign({ approval_id: pending.approval_id }, pending.body));
    if (!res) return;
    pending = null;
    form.id = ""; form.name = "";
    note = { text: () => t("dp.applied"), bad: false };
    await load(true);
  }

  async function canary() {
    const res = await post("/api/v1/departments/canary");
    if (res) { note = null; await load(true); }
  }

  // ── cards ────────────────────────────────────────────────────────────────

  function deptRow(d) {
    const head = el("div", { className: "mon-actions" }, el("b", { textContent: d.name }), el("span", { className: "code", textContent: d.id }),
      pill(t("dp.class_" + d.data_class), LOOK[d.data_class] || "info"), pill(t("dp.iso") + " " + d.isolation, d.isolation === 2 ? "ok" : "warn"),
      pill(t("dp.llm") + ": " + (has("dp.llm_" + d.llm) ? t("dp.llm_" + d.llm) : d.llm), d.llm === "local" ? "ok" : "info"),
      pill(t("dp.tunnel") + ": " + (d.tunnel === "denied" ? t("dp.tunnel_denied") : t("dp.tunnel_allowed")), d.tunnel === "denied" ? "ok" : "info"));
    return el("div", { className: "row" }, el("div", { className: "grow" }, head,
      sub(t("dp.tools") + ": " + (d.tools.join(", ") || "-")),
      sub(t("dp.members") + " " + d.members + " · " + t("dp.accepts") + ": " + (d.accepts_from.join(", ") || "-"))));
  }

  function listCard() {
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("dp.list") }));
    if (data.problem) {
      box.append(el("div", { className: "fe-msg bad", textContent: has("dp.file_" + data.problem) ? t("dp.file_" + data.problem) : t("dp.file_bad") + " (" + data.problem + ")" }));
    }
    if (data.departments.length) box.append(el("div", { className: "list" }, ...data.departments.map(deptRow)));
    else if (!data.problem) box.append(sub(t("dp.none")));
    box.append(sub(t("dp.not_measured")));
    return box;
  }

  function canaryCard() {
    const c = data.canary;
    const head = el("div", { className: "mon-actions" }, el("b", { textContent: t("dp.canary") }),
      el("button", { className: "btn", type: "button", disabled: busy || !data.departments.length, textContent: t("dp.canary_run"), onclick: canary }));
    const box = el("div", { className: "card job-card" }, head, sub(t("dp.canary_what")));
    if (!c) { box.append(sub(t("dp.canary_never"))); return box; }
    head.append(pill(c.passed ? t("dp.canary_pass") : t("dp.canary_fail"), c.passed ? "ok" : "down"));
    box.append(sub(when(c.at) + " · " + t("dp.canary_checked") + " " + c.checked + " · " + t("dp.canary_depts") + " " + c.departments));
    for (const b of c.breaches) box.append(el("div", { className: "fe-msg bad", textContent: b.dept + " → " + (b.other || "") + " (" + b.problem + ")" }));
    return box;
  }

  function field(label, control) {
    return el("label", { className: "sub" }, label + " ", control);
  }

  function select(key, options, labelOf) {
    const node = el("select", { className: "input" }, ...options.map((o) => el("option", { value: String(o), textContent: labelOf(o), selected: String(form[key]) === String(o) })));
    node.addEventListener("change", () => { form[key] = node.value; });
    return node;
  }

  function text(key, max) {
    const node = el("input", { className: "input", type: "text", maxLength: max, value: form[key] });
    node.addEventListener("input", () => {
      form[key] = node.value;
      const button = $("dpAsk");
      if (button) button.disabled = busy || !form.id.trim() || !!pending;       // typing enables the button without a redraw
    });
    return node;
  }

  function addCard() {
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("dp.add") }), sub(t("dp.add_how")),
      field(t("dp.f_kind"), select("kind", data.templates, (k) => t("dp.kind_" + k))),
      field(t("dp.f_id"), text("id", 32)), field(t("dp.f_name"), text("name", 60)),
      field(t("dp.f_class"), select("data_class", ["public", "internal", "confidential"], (c) => t("dp.class_" + c))),
      field(t("dp.f_iso"), select("isolation", [2, 1], (i) => t("dp.iso_" + i))),
      el("div", { className: "mon-actions" },
        el("button", { id: "dpAsk", className: "btn primary", type: "button", disabled: busy || !form.id.trim() || !!pending, textContent: t("dp.ask"), onclick: ask })));
    if (form.data_class === "confidential") box.append(sub(t("dp.confidential_note")));
    if (pending) {
      box.append(el("div", { className: "fe-msg ok", role: "status", textContent: t("dp.waiting") + " " + pending.body.id }),
        el("div", { className: "mon-actions" },
          el("button", { className: "btn primary", type: "button", disabled: busy, textContent: t("dp.apply"), onclick: apply }),
          el("button", { className: "btn", type: "button", disabled: busy, textContent: t("dp.forget"), onclick: () => { pending = null; draw(); } })));
    }
    return box;
  }

  function draw() {
    const node = $("dpCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) parts.push(listCard(), canaryCard(), addCard());
    node.replaceChildren(...parts);
  }

  function tick() {
    const view = $("v-dp");
    if (!view || view.hidden) { clearInterval(timer); timer = null; return; }
    if (doc.activeElement && doc.activeElement.closest && doc.activeElement.closest("#dpCards") && /INPUT|SELECT/.test(doc.activeElement.tagName)) return;   // do not redraw under a typing hand
    load(true);
  }

  function show() {
    if (!$("dpCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    load(false);
    if (!timer) timer = setInterval(tick, EVERY_MS);
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
  global.deptViews = { show };
})(window);
