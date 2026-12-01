/**
 * app-watch.js — the "Backup / Cert" page: backups that must keep arriving and
 * things that run out, with what the last look found.
 *
 * Security (D19): file names, certificate names and addresses are shown with
 * textContent.  The server checks every change.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const TIMEOUT_MS = 90000;
  const LOOK = { ok: "ok", soon: "warn", bad: "down", unknown: "off" };
  const KINDS = ["backup", "cert", "port", "dns", "date"];
  // field, input type, value it starts with, whether it may stay empty
  const FIELDS = {
    backup: [["path", "text", ""], ["pattern", "text", "*", true], ["every_hours", "number", 26],
      ["min_mb", "number", 0], ["restore_every_days", "number", 90], ["last_restore", "date", "", true]],
    cert: [["host", "text", ""], ["port", "number", 443], ["warn_days", "number", 30]],
    port: [["host", "text", ""], ["port", "number", 443]],
    dns: [["host", "text", ""], ["expect", "text", "", true]],
    date: [["expires", "date", ""], ["warn_days", "number", 30]],
  };

  let data = null;
  let note = null;               // {text(), bad}
  let busy = false;
  let sure = 0;                  // entry whose removal waits for a second click

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });

  function problem(err) {
    const code = String(err.code || err.message || "");
    for (const key of ["watch.err_" + code, "work.err_" + code]) {
      if (t(key) !== key) return t(key);
    }
    return code;
  }

  function when(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return "";
    const lang = typeof global.getLang === "function" && global.getLang() === "en" ? "en-GB" : "th-TH";
    return date.toLocaleString(lang, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  }

  function size(bytes) {
    if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(1) + " GB";
    if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + " MB";
    return Math.ceil(bytes / 1024) + " KB";
  }

  function facts(item) {
    const r = item.result || {};
    const out = [];
    if (r.newest_name) {
      out.push(t("watch.newest") + " " + r.newest_name + " · " + when(r.newest_at) + " · " + size(r.size)
        + " · " + t("watch.age") + " " + r.age_hours + " " + t("watch.hours"));
    }
    if (r.files !== undefined) out.push(t("watch.files") + " " + r.files);
    if (r.restore_due !== undefined) {
      out.push(t("watch.restore_due") + " " + (r.restore_due || t("watch.never_tested")));
    }
    if (r.expires) out.push(t("watch.expires") + " " + r.expires + " · " + t("watch.days") + " " + r.days);
    if (r.subject || r.issuer) out.push([r.subject, r.issuer].filter(Boolean).join(" · " + t("watch.issued_by") + " "));
    if (r.trusted === false) out.push(t("watch.untrusted"));
    if (r.addresses) out.push(r.addresses.join(", "));
    return out;
  }

  const where = (item) => item.path || (item.host ? item.host + (item.port ? ":" + item.port : "") : "");

  async function run(path, body, done) {
    if (busy) return false;
    busy = true;
    note = null;
    draw();
    let ok = false;
    try {
      ({ data } = await global.apiPost("/api/v1/watch" + path, body || {}, { timeoutMs: TIMEOUT_MS }));
      if (done) note = { text: () => done(), bad: false };
      ok = true;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
    return ok;
  }

  function card(item) {
    const r = item.result;
    const state = r ? r.state : "unknown";
    const box = el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, pill(t("watch.s_" + state), LOOK[state] || "off"),
        el("b", { textContent: item.name }), sub(t("watch.k_" + item.kind))));
    if (where(item)) box.append(el("div", { className: "mono watch-where", textContent: where(item) }));
    if (r) box.append(...r.codes.map((code) => el("div", { className: state === "ok" ? "" : "mon-warn", textContent: t("watch.c_" + code) })));
    box.append(...facts(item).map(sub));
    if (item.checked_at) box.append(sub(t("watch.checked") + " " + when(item.checked_at)));
    const actions = el("div", { className: "mon-actions" });
    if (item.kind === "backup" && item.restore_every_days) {
      actions.append(button(t("watch.restored"), () => run("/" + item.id + "/restored", {}, () => t("watch.restored_saved"))));
    }
    if (data.can_edit) {
      actions.append(button(t(sure === item.id ? "watch.remove_sure" : "watch.remove"), () => {
        if (sure !== item.id) { sure = item.id; draw(); return; }
        sure = 0;
        run("/" + item.id + "/remove", {});
      }, "danger"));
    }
    if (actions.childNodes.length) box.append(actions);
    return box;
  }

  function draw() {
    const node = $("watchList");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) {
      parts.push(data.items.length ? el("div", { className: "prn-grid" }, ...data.items.map(card)) : sub(t("watch.none")));
    }
    node.replaceChildren(...parts);
    $("watchForm").hidden = !(data && data.can_edit);
    $("watchCheck").disabled = busy || !(data && data.items.length);
    $("watchCheck").textContent = t(busy ? "watch.working" : "watch.check");
  }

  /** The inputs of the chosen kind. */
  function fields() {
    const kind = $("watchKind").value;
    $("watchFields").replaceChildren(...FIELDS[kind].map(([name, type, start, optional]) => {
      const input = el("input", { name, type, value: String(start), required: !optional, autocomplete: "off" });
      if (type === "number") input.min = "0";
      return el("label", { className: name === "path" ? "wide" : "" },
        el("span", { textContent: t("watch.f_" + name) }), input);
    }));
    $("watchHint").textContent = t("watch.hint_" + kind);
  }

  async function submit(event) {
    event.preventDefault();
    const form = $("watchForm");
    const kind = $("watchKind").value;
    const body = { kind, name: form.elements.name.value.trim() };
    for (const [name, type] of FIELDS[kind]) {
      const value = form.elements[name].value.trim();
      body[name] = type === "number" ? Number(value) : value;
    }
    if (await run("", body, () => t("watch.added"))) {
      form.elements.name.value = "";
      fields();
    }
  }

  async function show() {
    if (!$("watchList")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    sure = 0;
    try {
      ({ data } = await global.apiFetch("/api/v1/watch"));
    } catch (err) {
      data = null;
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  function wire() {
    if (!$("watchForm")) return;
    const select = $("watchKind");
    select.replaceChildren(...KINDS.map((kind) => el("option", { value: kind, textContent: t("watch.k_" + kind) })));
    select.value = "backup";
    select.addEventListener("change", fields);
    $("watchForm").addEventListener("submit", submit);
    $("watchCheck").addEventListener("click", () => run("/check", {}, () => t("watch.checked_all")));
    doc.addEventListener("vissanic:langchange", () => {
      const chosen = select.value;
      select.replaceChildren(...KINDS.map((kind) => el("option", { value: kind, textContent: t("watch.k_" + kind) })));
      select.value = chosen;
      fields();
      draw();
    });
    fields();
  }
  wire();

  global.watchViews = { show };
})(window);
