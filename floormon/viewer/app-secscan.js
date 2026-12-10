/**
 * app-secscan.js — "Security scan": look for weak settings and risky files.  What the
 * system read itself is "confirmed"; what the AI suspects is "check further".
 *
 * Security (D19): textContent / DOM APIs only; the AI's words are never markup.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const has = (key) => t(key) !== key;
  const TIMEOUT_MS = 600000;               // two passes of a large model take minutes
  const SCOPES = ["settings", "files"];

  let data = null;           // {models, ai_on, last}
  let shown = null;          // {text, hash} waiting for a yes
  let note = null;           // {text(), bad}
  let busy = false;
  let provider = "";
  const picked = { settings: true, files: true };
  const ticketed = new Set();

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick, disabled: busy });
  const card = (...kids) => el("div", { className: "card" }, el("div", { className: "b" }, ...kids));
  const scopes = () => SCOPES.filter((s) => picked[s]);

  function problem(err) {
    const code = String(err.code || err.message || "").split(":")[0];
    const key = ["scan.err_", "ai.err_"].map((p) => p + code).find(has);
    return key ? t(key) : code;
  }

  async function run(job) {
    if (busy) return;
    busy = true;
    note = null;
    draw();
    try {
      await job();
    } catch (err) {
      shown = null;
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  const load = () => run(async () => {
    ({ data } = await global.apiFetch("/api/v1/secscan"));
    if (!data.models.some((m) => m.id === provider)) provider = data.models.length ? data.models[0].id : "";
  });

  const scanNow = () => run(async () => {
    const body = { scopes: scopes(), provider, hash: shown ? shown.hash : "" };
    ({ data: data.last } = await global.apiPost("/api/v1/secscan/run", body, { timeoutMs: TIMEOUT_MS }));
    shown = null;
  });

  // With an AI the text is shown first and needs a yes; without one there is nothing to send.
  const start = () => {
    if (!scopes().length) return;
    if (!provider) { scanNow(); return; }
    run(async () => {
      ({ data: shown } = await global.apiPost("/api/v1/secscan/preview", { scopes: scopes() }));
    });
  };

  function chooser() {
    const head = el("b", { textContent: t("scan.model") });
    if (!data.models.length) return card(head, sub(t(data.ai_on ? "scan.no_model" : "scan.ai_off")));
    const select = el("select", { disabled: busy, onchange: (e) => { provider = e.target.value; shown = null; draw(); } },
      ...data.models.map((m) => el("option", { value: m.id, selected: m.id === provider,
        textContent: m.model + " · " + t(m.external ? "scan.outside" : "scan.local") })));
    select.setAttribute("aria-label", t("scan.model"));
    const model = data.models.find((m) => m.id === provider);
    return card(head, select, el("div", { className: "fe-msg" + (model.external ? " bad" : ""),
      textContent: t(model.external ? "scan.leaves" : "scan.stays") }));
  }

  function ask() {
    const box = el("div", { className: "b" }, el("b", { textContent: t("scan.title_pick") }));
    for (const scope of SCOPES) {
      const tick = el("input", { type: "checkbox", checked: picked[scope], disabled: busy,
        onchange: (e) => { picked[scope] = e.target.checked; shown = null; draw(); } });
      box.append(el("label", {}, tick, " ", el("b", { textContent: t("scan.s_" + scope) })), sub(t("scan.s_" + scope + "_note")));
    }
    box.append(sub(t("scan.s_code_later")));
    const when = data.last ? new Date(data.last.at).toLocaleString() : t("scan.never");
    box.append(el("div", { className: "mon-actions" }, button(t(busy ? "scan.working" : "scan.go"), start, "primary"),
      el("span", { className: "sub", textContent: t("scan.last") + " " + when })), sub(t("scan.readonly")));
    if (shown) {
      box.append(el("b", { textContent: t("scan.will_send") }), el("pre", { className: "fe-msg", textContent: shown.text || "—" }),
        sub(t("scan.not_sent")),
        el("div", { className: "mon-actions" }, button(t("scan.send"), scanNow, "primary"),
          button(t("scan.cancel"), () => { shown = null; draw(); })));
    }
    return el("div", { className: "card" }, box);
  }

  const sureTitle = (row) => {
    const base = t("scan.f_" + row.code);
    if (!row.detail) return base;
    const prefix = { device: "au.code_", file: "fd.c_", watched: "watch.c_", backup: "scan.b_" }[row.code];
    const detail = row.detail.split(",").map((c) => (prefix && has(prefix + c) ? t(prefix + c) : c)).join(", ");
    return row.code === "device" || row.code === "file" ? detail : base + ": " + detail;
  };

  function ticketButton(list, index, title) {
    const at = data.last.at;
    const key = at + list + index;
    if (ticketed.has(key)) return el("span", { className: "sub", textContent: t("scan.ticketed") });
    return button(t("scan.ticket"), () => run(async () => {
      await global.apiPost("/api/v1/secscan/ticket", { at, list, index, title });
      ticketed.add(key);
    }));
  }

  function results() {
    const last = data.last;
    const out = [];
    const sure = el("div", { className: "b" }, el("b", { textContent: t("scan.sure") + " (" + last.sure.length + ")" }), sub(t("scan.sure_note")));
    last.sure.forEach((row, i) => {
      const title = sureTitle(row);
      sure.append(el("div", { className: "mon-actions" },
        el("span", { className: "fe-msg" + (row.severity === "high" ? " bad" : ""), textContent: t("scan.lv_" + row.severity) }),
        el("b", { textContent: title }), el("span", { textContent: row.where }), ticketButton("sure", i, title)));
    });
    out.push(el("div", { className: "card" }, sure));
    const maybe = el("div", { className: "b" }, el("b", { textContent: t("scan.maybe") + " (" + last.maybe.length + ")" }), sub(t("scan.maybe_note")));
    last.maybe.forEach((row, i) => {
      maybe.append(el("div", { className: "mon-actions" }, el("b", { textContent: row.title }),
        el("span", { textContent: row.where }), ticketButton("maybe", i, row.title)), sub(row.check));
    });
    if (last.ai.used) maybe.append(sub(t("scan.by") + " " + last.ai.model + " · " + t("scan.dropped") + " " + last.dropped));
    else maybe.append(el("div", { className: "fe-msg bad", textContent: t("scan.no_ai_used") +
      (last.ai.reason ? ": " + problem({ code: last.ai.reason }) : "") }));
    out.push(el("div", { className: "card" }, maybe));
    if (last.missed.length) {
      out.push(el("div", { className: "fe-msg bad",
        textContent: t("scan.missed") + " " + last.missed.map((m) => t("scan.src_" + m)).join(", ") }));
    }
    return out;
  }

  function draw() {
    const root = $("scanCards");
    if (!root) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg" + (note.bad ? " bad" : ""), textContent: note.text() }));
    if (data) {
      parts.push(chooser(), ask());
      if (data.last) parts.push(...results());
    }
    root.replaceChildren(...parts);
  }

  global.secScanViews = { show: load };
  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
})(window);
