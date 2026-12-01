/**
 * app-setup.js — what is set up and what is still missing, with the way there.
 *
 * Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);

  let steps = null;
  let failed = "";

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });

  function card(step) {
    const mark = step.done === true ? pill(t("setup.done"), "ok")
      : step.done === false ? pill(t("setup.todo"), step.needed ? "warn" : "off") : pill(t("setup.unknown"), "off");
    const box = el("div", { className: "card job-card setup-step" },
      el("div", { className: "mon-actions" }, mark, el("b", { textContent: t("setup.s_" + step.id) })),
      sub(t("setup.how_" + step.id)));
    if (step.view && step.done !== true) {
      box.append(el("div", { className: "mon-actions" }, el("button", {
        className: "btn", type: "button", textContent: t("setup.open"),
        onclick: () => { if (typeof global.showView === "function") global.showView(step.view); },
      })));
    }
    return box;
  }

  function draw() {
    const node = $("setupCards");
    if (!node) return;
    const parts = [];
    if (failed) parts.push(el("div", { className: "fe-msg bad", role: "status", textContent: failed }));
    if (steps) {
      const needed = steps.filter((s) => s.needed);
      parts.push(el("b", { textContent: t("setup.needed") + " " + needed.filter((s) => s.done === true).length + " / " + needed.length }),
        ...needed.map(card), el("b", { textContent: t("setup.extra") }), ...steps.filter((s) => !s.needed).map(card),
        sub(t("setup.backup")));
    }
    node.replaceChildren(...parts);
  }

  async function show() {
    if (!$("setupCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    failed = "";
    try {
      const reply = await global.apiFetch("/api/v1/setup");
      steps = reply.data.steps;
    } catch (err) {
      failed = String(err.code || err.message || "");
    }
    draw();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.setupViews = { show };
})(window);
