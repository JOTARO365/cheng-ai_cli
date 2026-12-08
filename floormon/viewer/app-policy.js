/**
 * app-policy.js — write a policy as text, see what it compiles to (T-21/T-23).  PREVIEW ONLY: nothing is saved and nothing is sent to a model.
 * Lines the compiler does not know are shown as refused with the reason.  Everything wider than the default is listed with a box; only boxes that are ticked
 * are in the resulting policy.yaml shown at the bottom.  Only an IT administrator sees the page.  Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const has = (key) => t(key) !== key;

  let text = "";
  let result = null;
  let note = null;
  let confirmed = new Set();
  let busy = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const sub = (s) => el("div", { className: "sub", textContent: s });

  function problem(err) {
    const code = String(err.code || err.message || "").split(":")[0];
    return has("pol.err_" + code) ? t("pol.err_" + code) : code;
  }

  async function run() {
    busy = true;
    note = null;
    draw();
    try {
      result = (await global.apiFetch("/api/v1/setup/policy/preview", { method: "POST", body: JSON.stringify({ text, confirmed: [...confirmed] }) })).data;
      const ids = new Set(result.wider.map((w) => w.id));
      confirmed = new Set([...confirmed].filter((c) => ids.has(c)));       // a box for a line that is gone is dropped
    } catch (err) {
      note = problem(err);
      result = null;
    }
    busy = false;
    draw();
  }

  function input() {
    const area = el("textarea", { className: "input", rows: 8, maxLength: 20000, value: text, placeholder: t("pol.example") });
    area.addEventListener("input", () => { text = area.value; const b = $("polRun"); if (b) b.disabled = busy || !text.trim(); });
    return el("div", { className: "card job-card" }, el("b", { textContent: t("pol.write") }), sub(t("pol.grammar")), area,
      el("div", { className: "mon-actions" }, el("button", { id: "polRun", className: "btn primary", type: "button", disabled: busy || !text.trim(), textContent: t("pol.check"), onclick: run })),
      sub(t("pol.preview_only")));
  }

  function wider() {
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("pol.wider") }), sub(t("pol.wider_how")));
    if (!result.wider.length) { box.append(sub(t("pol.none"))); return box; }
    for (const w of result.wider) {
      const check = el("input", { type: "checkbox", checked: confirmed.has(w.id) });
      check.addEventListener("change", () => { if (check.checked) confirmed.add(w.id); else confirmed.delete(w.id); run(); });
      box.append(el("label", { className: "row fe-msg bad" }, check, el("span", { textContent: " " + w.what })));
    }
    return box;
  }

  function refused() {
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("pol.refused") }));
    if (!result.rejected.length) { box.append(sub(t("pol.none"))); return box; }
    for (const r of result.rejected) {
      box.append(sub(t("pol.line") + " " + r.line + ": " + (has("pol.why_" + r.why) ? t("pol.why_" + r.why) : r.why) + " — " + r.text));
    }
    return box;
  }

  function outcome() {
    const lines = [];
    for (const [dept, p] of Object.entries(result.policy.departments)) {
      lines.push(dept + ": tools=[" + p.tools.join(", ") + "] cli=[" + p.allowed_clis.join(", ") + "] level=" + p.runbook_level + " model=" + p.provider);
    }
    for (const [path, label] of Object.entries(result.policy.labels)) lines.push("label " + path + " = " + label);
    return el("div", { className: "card job-card" }, el("b", { textContent: t("pol.result") }), sub(t("pol.result_note")),
      el("pre", { className: "sub", textContent: lines.join("\n") || "-" }));
  }

  function draw() {
    const node = $("polCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg bad", role: "status", textContent: note }));
    parts.push(input());
    if (result) parts.push(refused(), wider(), outcome());
    node.replaceChildren(...parts);
  }

  function show() {
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    draw();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
  global.policyViews = { show };
})(window);
