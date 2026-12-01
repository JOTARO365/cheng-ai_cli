/**
 * app-doctor.js — File Doctor: pick a file, see what is wrong with it.
 *
 * Security (D19): everything read out of a file is shown with textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const TIMEOUT_MS = 40000;

  let available = null;
  let sizeMax = 0;
  let result = null;
  let note = null;               // {text(), bad}
  let busy = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const known = (key, fallback) => (t(key) === key ? fallback : t(key));

  function problem(err) {
    const code = String(err.code || err.message || "").split(":")[0];
    return known("fd.err_" + code, known("work.err_" + code, code));
  }

  async function check(file) {
    if (busy) return;
    result = null;
    note = null;
    if (sizeMax && file.size > sizeMax) {
      note = { text: () => t("fd.err_file_too_large"), bad: true };
      draw();
      return;
    }
    busy = true;
    draw();
    try {
      const reply = await global.apiFetch("/api/v1/filedoctor/check", {
        method: "POST", body: file, timeoutMs: TIMEOUT_MS,
        headers: { "Content-Type": "application/octet-stream", "X-File-Name": encodeURIComponent(file.name) },
      });
      result = reply.data;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  function finding(row) {
    const look = { bad: "down", warn: "warn", info: "info" }[row.severity] || "off";
    const box = el("div", { className: "board-row fd-finding" },
      el("div", { className: "mon-actions" }, pill(t("fd.sev_" + row.severity), look),
        el("b", { textContent: known("fd.c_" + row.code, row.code) })));
    const detail = [row.part, row.count ? t("fd.count") + " " + row.count : ""].filter(Boolean).join(" · ");
    if (detail) box.append(sub(detail));
    const advice = known("fd.h_" + row.code, "");
    if (advice) box.append(el("div", { textContent: advice }));
    return box;
  }

  function report() {
    const bad = result.findings.some((f) => f.severity === "bad");
    const box = el("div", { className: "card job-card fd-report" },
      el("div", { className: "mon-actions" }, pill(t(bad ? "fd.broken" : result.findings.some((f) => f.severity === "warn") ? "fd.careful" : "fd.fine"),
        bad ? "down" : result.findings.some((f) => f.severity === "warn") ? "warn" : "ok"), el("b", { textContent: result.name })),
      sub(t("fd.kind") + " " + known("fd.kind_" + result.kind, result.kind) + " · " + Math.max(1, Math.round(result.size / 1024)) + " KB"
        + (result.parts_total ? " · " + t("fd.parts") + " " + result.parts_whole + "/" + result.parts_total : "")));
    box.append(...result.findings.map(finding));
    if (result.more) box.append(sub(t("fd.more") + " " + result.more));
    if (result.recoverable.length) {
      box.append(el("b", { textContent: t("fd.recoverable") }), sub(result.recoverable.join(", ")), sub(t("fd.recover_note")));
    }
    box.append(sub(t("fd.limits")));
    return box;
  }

  function draw() {
    const node = $("fdCards");
    if (!node) return;
    const pick = el("input", { type: "file", id: "fdFile", disabled: busy || available === false });
    pick.setAttribute("aria-label", t("fd.choose"));
    pick.onchange = () => { if (pick.files && pick.files[0]) check(pick.files[0]); };
    const card = el("div", { className: "card job-card" }, el("b", { textContent: t("fd.choose") }), sub(t("fd.explain")), pick);
    const parts = [card];
    if (available === false) parts.push(el("div", { className: "fe-msg bad", textContent: t("fd.err_not_built") }));
    if (busy) parts.push(sub(t("fd.checking")));
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (result) parts.push(report());
    node.replaceChildren(...parts);
  }

  async function show() {
    if (!$("fdCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    draw();
    try {
      const reply = await global.apiFetch("/api/v1/filedoctor");
      available = reply.data.available;
      sizeMax = reply.data.size_max;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.doctorViews = { show };
})(window);
