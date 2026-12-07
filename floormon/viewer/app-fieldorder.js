/**
 * app-fieldorder.js — work orders on site (T-26): the order of the signed-in person, a checklist that keeps working with no network, a button
 * to call for help, and a sync that never overwrites the server's status.
 *
 * What is kept on the phone: this person's orders and the things they did while offline, in localStorage under their own user name.  It is
 * cleared on sign-out and when another person signs in.  Photos are not uploaded yet: only the file name is noted.
 * Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const has = (key) => t(key) !== key;
  const KEY = "vissanix-fo";
  const NEXT = { open: ["en_route", "on_site"], en_route: ["on_site"], on_site: ["verifying"], verifying: ["done", "on_site"], escalated: ["on_site", "done"], done: [] };
  const LOOK = { open: "info", en_route: "info", on_site: "warn", verifying: "warn", done: "ok", escalated: "down" };

  let store = { user: "", orders: {}, queue: {} };
  let current = "";
  let online = true;
  let busy = false;
  let note = null;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const status = (s) => (has("fo.st_" + s) ? t("fo.st_" + s) : s);

  function problem(err) {
    const code = String(err.code || err.message || "").split(":")[0];
    return has("fo.err_" + code) ? t("fo.err_" + code) : code;
  }

  function save() {
    try { global.localStorage.setItem(KEY, JSON.stringify(store)); } catch (e) { /* storage full or blocked: still works while the page is open */ }
  }
  function forget() {
    try { global.localStorage.removeItem(KEY); } catch (e) { /* nothing to do */ }
    store = { user: "", orders: {}, queue: {} };
  }
  function restore(user) {
    try {
      const raw = JSON.parse(global.localStorage.getItem(KEY) || "null");
      if (raw && raw.user === user && raw.orders && raw.queue) { store = raw; return; }
    } catch (e) { /* damaged: start again */ }
    forget();
    store.user = user;
  }

  // ── what a tap does to the copy on the phone (the server decides again on sync) ─────────────

  function applyLocal(view, op) {
    const wo = view.wo;
    if (op.type === "step_done" && !view.done.includes(op.step_id)) view.done.push(op.step_id);
    else if (op.type === "note") wo.report.notes = (wo.report.notes + "\n" + op.text).trim();
    else if (op.type === "photo" && !wo.report.photos.includes(op.name)) wo.report.photos.push(op.name);
    else if (op.type === "feedback") wo.report.step_feedback.push({ step_id: op.step_id, verdict: op.verdict, note: op.note || "" });
    else if (op.type === "help" || op.type === "stop_if") { if (wo.status !== "done") wo.status = "escalated"; }
    else if (op.type === "status" && (NEXT[wo.status] || []).includes(op.to)) wo.status = op.to;
  }

  function queueOp(id, op) {
    const view = store.orders[id];
    if (!view) return;
    applyLocal(view, op);
    (store.queue[id] = store.queue[id] || []).push(op);
    save();
    draw();
    if (online) sync(id);
  }

  async function sync(id) {
    const sent = (store.queue[id] || []).slice();
    const view = store.orders[id];
    if (!view || busy) return;
    busy = true;
    let again = false;
    try {
      const res = await global.apiFetch("/api/v1/fieldorders/" + encodeURIComponent(id) + "/sync", {
        method: "POST", body: JSON.stringify({ ops: sent, base_rev: view.rev, base_status: view.serverStatus || view.wo.status }) });
      const fresh = Object.assign({}, res.data, { serverStatus: res.data.wo.status });
      const later = (store.queue[id] || []).slice(sent.length);               // what was done while this was on its way
      later.forEach((op) => applyLocal(fresh, op));
      store.orders[id] = fresh;
      store.queue[id] = later;
      again = later.length > 0;
      online = true;
      note = res.data.refused.length ? { text: () => t("fo.refused") + " " + res.data.refused.map((r) => (has("fo.err_" + r.why.split(":")[0]) ? t("fo.err_" + r.why.split(":")[0]) : r.why)).join(", "), bad: true } : null;
    } catch (err) {
      if (err.status) { note = { text: () => problem(err), bad: true }; } else { online = false; }      // no status = the network, not the server
    }
    busy = false;
    save();
    draw();
    if (again && online) sync(id);
  }

  async function load() {
    try {
      const me = (await global.apiFetch("/api/v1/auth/me")).data || {};
      restore(String(me.username || me.user_id || ""));
      const res = await global.apiFetch("/api/v1/fieldorders");
      for (const view of res.data.orders) {
        if ((store.queue[view.wo.wo_id] || []).length) continue;          // what was done offline is sent first, then replaced by the server's copy
        store.orders[view.wo.wo_id] = Object.assign({}, view, { serverStatus: view.wo.status });
      }
      online = true;
      save();
      for (const id of Object.keys(store.queue)) if (store.queue[id].length) await sync(id);
    } catch (err) {
      if (err.status) note = { text: () => problem(err), bad: true }; else online = false;
    }
    draw();
  }

  // ── drawing ──────────────────────────────────────────────────────────────

  function listCard() {
    const rows = Object.values(store.orders).map((v) => {
      const pending = (store.queue[v.wo.wo_id] || []).length;
      return el("button", { className: "row fo-row", type: "button", onclick: () => { current = v.wo.wo_id; draw(); } },
        el("div", { className: "grow" }, el("div", { className: "mon-actions" }, el("b", { textContent: v.wo.summary || v.wo.wo_id }), pill(status(v.wo.status), LOOK[v.wo.status] || "info"),
          pending ? pill(pending + " " + t("fo.pending"), "warn") : ""), sub(v.wo.location.device_ids.join(", ") + " · " + v.wo.location.room_id)));
    });
    return el("div", { className: "card job-card" }, el("b", { textContent: t("fo.mine") }), rows.length ? el("div", { className: "list" }, ...rows) : sub(t("fo.none")));
  }

  function list(title, items) {
    return items && items.length ? el("div", {}, el("b", { textContent: title }), ...items.map((x) => sub("• " + x))) : "";
  }

  function stepRow(id, view, s) {
    const done = view.done.includes(s.step_id);
    const locked = s.locked && !view.confirmed.includes(s.step_id);
    const box = el("input", { type: "checkbox", checked: done, disabled: done || locked || view.wo.status === "done" });
    box.addEventListener("change", () => { if (box.checked) queueOp(id, { type: "step_done", step_id: s.step_id }); });
    const kids = [el("label", { className: "fo-step" }, box, el("span", { textContent: s.text }))];
    kids.push(sub(t("fo.why") + ": " + s.why + " · ~" + s.est_min + " " + t("fo.min")));
    if (locked) kids.push(el("div", { className: "fe-msg bad", textContent: t("fo.locked") }));
    const why = el("input", { className: "input", type: "text", maxLength: 200, placeholder: t("fo.fb_note") });
    const say = (verdict) => { queueOp(id, { type: "feedback", step_id: s.step_id, verdict, note: why.value.trim() }); };
    kids.push(why, el("div", { className: "mon-actions" }, el("button", { className: "btn", type: "button", textContent: t("fo.fb_wrong"), onclick: () => say("wrong") }),
      el("button", { className: "btn", type: "button", textContent: t("fo.fb_missing"), onclick: () => say("missing") })));
    if (s.stop_if) {
      kids.push(sub(t("fo.stop_if") + ": " + s.stop_if), el("button", { className: "btn", type: "button", textContent: t("fo.stop_now"), onclick: () => queueOp(id, { type: "stop_if", step_id: s.step_id }) }));
    }
    return el("div", { className: "row" }, el("div", { className: "grow" }, ...kids));
  }

  function detail(id) {
    const view = store.orders[id];
    if (!view) { current = ""; return listCard(); }
    const wo = view.wo;
    const text = el("input", { className: "input", type: "text", maxLength: 500 });
    const file = el("input", { className: "input", type: "file", accept: "image/*" });
    file.setAttribute("capture", "environment");
    file.addEventListener("change", () => {
      const name = file.files && file.files[0] ? file.files[0].name.replace(/[^A-Za-z0-9_.-]/g, "_").slice(0, 64) : "";
      if (name) queueOp(id, { type: "photo", name });
    });
    const buttons = (NEXT[wo.status] || []).map((to) => el("button", { className: "btn primary", type: "button", textContent: status(to), onclick: () => queueOp(id, { type: "status", to }) }));
    return el("div", { className: "card job-card" },
      el("button", { className: "btn", type: "button", textContent: t("fo.back"), onclick: () => { current = ""; draw(); } }),
      el("div", { className: "mon-actions" }, el("b", { textContent: wo.summary || wo.wo_id }), pill(status(wo.status), LOOK[wo.status] || "info")),
      !wo.source.reviewed ? el("div", { className: "fe-msg bad", textContent: t("fo.draft") }) : "",
      view.escalation ? el("div", { className: "fe-msg bad", textContent: t("fo.escalated") + " (" + view.escalation + ")" }) : "",
      sub(t("fo.where") + ": " + wo.location.device_ids.join(", ") + " · " + wo.location.room_id),
      sub(t("fo.impact") + ": " + wo.prep.impact),
      list(t("fo.safety"), wo.safety), list(t("fo.tools"), wo.prep.tools), list(t("fo.notify"), wo.prep.notify),
      el("b", { textContent: t("fo.steps") }), el("div", { className: "list" }, ...wo.fix_steps.map((s) => stepRow(id, view, s))),
      el("div", { className: "mon-actions" }, ...buttons,
        wo.status !== "done" && wo.status !== "escalated" ? el("button", { className: "btn", type: "button", textContent: t("fo.help"), onclick: () => queueOp(id, { type: "help" }) }) : ""),
      el("b", { textContent: t("fo.report") }), sub(wo.report.notes || "-"), sub(t("fo.photos") + ": " + (wo.report.photos.join(", ") || "-") + " (" + t("fo.photo_note") + ")"),
      text, el("button", { className: "btn", type: "button", textContent: t("fo.add_note"), onclick: () => { if (text.value.trim()) { queueOp(id, { type: "note", text: text.value.trim() }); text.value = ""; } } }),
      file);
  }

  function draw() {
    const node = $("foCards");
    if (!node) return;
    const parts = [];
    parts.push(online ? "" : el("div", { className: "fe-msg bad", role: "status", textContent: t("fo.offline") }));
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    parts.push(current ? detail(current) : listCard());
    const waiting = Object.values(store.queue).reduce((n, q) => n + q.length, 0);
    if (waiting) parts.push(el("button", { className: "btn", type: "button", disabled: busy, textContent: t("fo.sync") + " (" + waiting + ")", onclick: () => Object.keys(store.queue).forEach(sync) }));
    node.replaceChildren(...parts.filter(Boolean));
  }

  function show() {
    if (!$("foCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    load();
  }

  global.addEventListener("online", () => { online = true; load(); });
  global.addEventListener("offline", () => { online = false; draw(); });
  const out = $("logoutBtn");
  if (out) out.addEventListener("click", forget);
  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
  global.fieldOrderViews = { show };
})(window);
