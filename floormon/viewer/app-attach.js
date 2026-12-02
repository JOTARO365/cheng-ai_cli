/**
 * app-attach.js — the files that go with a ticket, in its window: what the checker
 * found, download, delete, and putting typed-over Excel formulas back as a new file.
 * Security (D19): names, findings and formulas come from a file somebody made, so they
 * are only ever shown with textContent or as a link target the server builds.  A file
 * is never opened here; it leaves only as a download.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });
  const known = (key, fallback) => (t(key) !== key ? t(key) : fallback);

  function problem(err) {
    const code = String(err.code || err.message || "");
    for (const prefix of ["att.err_", "work.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code;
  }

  const kilobytes = (bytes) => Math.max(1, Math.round(bytes / 1024)) + " KB";
  const LOOK = { bad: "down", warn: "warn", info: "info" };

  /** The files part of a ticket's window.  *changed* is called when what is attached changes. */
  function box(row, changed) {
    const base = "/api/v1/tickets/" + row.ticket_id + "/files";
    const node = el("div", {});
    let files = [];
    let failed = null;
    let busy = false;
    let sure = "";                 // the file whose delete was clicked once
    let offer = null;              // {file, data}: formulas offered for one file
    let chosen = new Set();
    let message = "";
    let gone = false;

    async function run(work) {
      if (busy) return;
      busy = true;
      failed = null;
      message = "";
      redraw();
      try {
        await work();
      } catch (err) {
        failed = err;
      }
      busy = false;
      if (gone) return;
      redraw();
    }

    async function load() {
      try {
        files = (await global.apiFetch(base)).data.files;
      } catch (err) {
        files = [];                // no store here: the window works without it
      }
      if (!gone) redraw();
    }

    const cellsOf = (finding) => (finding.code === "formula_typed_over"
      ? finding.part.split(" ").slice(1).filter((x) => x !== "...").join(" ") + (finding.part.endsWith("...") ? " ..." : "")
      : "");

    function findings(file) {
      if (!file.checked) return [el("div", { className: "sub", textContent: t("att.unchecked") })];
      if (!file.findings.length) return [el("div", { className: "sub", textContent: t("att.clean") })];
      return file.findings.map((f) => {
        const lines = [el("div", { className: "mon-actions" }, pill(t("fd.sev_" + f.severity), LOOK[f.severity] || "off"),
          el("span", { textContent: known("fd.c_" + f.code, f.code) + (f.count ? " · " + t("fd.count") + " " + f.count : "") }))];
        const cells = cellsOf(f);
        if (cells) lines.push(el("div", { className: "sub", textContent: t("att.cells") + " " + cells }));
        const advice = known("fd.h_" + f.code, "");
        if (advice) lines.push(el("div", { className: "sub", textContent: advice }));
        return el("div", {}, ...lines);
      });
    }

    function offerBox(file) {
      if (!offer || offer.file !== file.id) return "";
      const rows = [];
      for (const sheet of offer.data.sheets) {
        rows.push(el("b", { textContent: (sheet.name || sheet.part) }));
        for (const p of sheet.proposals) {
          const key = sheet.part + "!" + p.cell;
          const check = el("input", { type: "checkbox", checked: chosen.has(key), disabled: busy });
          check.onchange = () => { if (check.checked) chosen.add(key); else chosen.delete(key); redraw(); };
          rows.push(el("label", { className: "wk-check" }, check,
            el("span", { textContent: p.cell + " · " + (p.kind === "empty" ? t("att.now_empty") : t("att.now") + " " + p.value)
              + " → =" + p.formula + (p.kind === "edge" ? " · " + t("att.edge_note") : "") })));
        }
        for (const s of sheet.skipped) {
          rows.push(el("div", { className: "sub", textContent: s.cell + " · " + t("att.why_" + s.why) }));
        }
      }
      if (!offer.data.proposed) rows.push(el("div", { className: "sub", textContent: t("att.no_offer") }));
      else {
        const make = button(t("att.make"), () => run(async () => {
          const cells = [...chosen].map((k) => ({ part: k.split("!")[0], cell: k.split("!")[1] }));
          const made = (await global.apiPost(base + "/" + file.id + "/restore", { cells })).data.file;
          offer = null;
          chosen = new Set();
          message = t("att.made") + " " + made.name;
          await load();
          if (changed) changed();
        }), "primary");
        make.disabled = busy || !chosen.size;
        rows.push(el("div", { className: "sub", textContent: t("att.check_first") }), el("div", { className: "mon-actions" }, make));
      }
      return el("div", { className: "tri-part" }, ...rows);
    }

    function fileBox(file) {
      const title = [file.name, kilobytes(file.size), file.by,
        file.origin === "fixed" ? t("att.fixed_copy") : ""].filter(Boolean).join(" · ");
      const download = el("a", { className: "btn", href: base + "/" + file.id, textContent: t("att.download"),
        rel: "noopener" });
      const drop = button(t(sure === file.id ? "att.sure" : "att.delete"), () => {
        if (sure !== file.id) { sure = file.id; redraw(); return; }
        run(async () => {
          await global.apiDelete(base + "/" + file.id);
          sure = "";
          offer = null;
          await load();
          if (changed) changed();
        });
      }, sure === file.id ? "danger" : "");
      drop.disabled = busy;
      const actions = el("div", { className: "mon-actions" }, download);
      if (file.restorable) {
        actions.append(button(t("att.look"), () => run(async () => {
          offer = { file: file.id, data: (await global.apiFetch(base + "/" + file.id + "/restore")).data };
          // Only what both neighbours agree on is ticked for IT; one-sided offers wait to be ticked.
          chosen = new Set(offer.data.sheets.flatMap((s) => s.proposals.filter((p) => p.kind !== "edge")
            .map((p) => s.part + "!" + p.cell)));
        })));
      }
      const about = [];
      if (file.rescuable) {
        about.push(el("div", { className: "sub", textContent: t("att.rescue_about") }));
        actions.append(button(t("att.rescue"), () => run(async () => {
          const made = (await global.apiPost(base + "/" + file.id + "/rescue", {})).data;
          message = t("att.rescued") + " " + made.file.name
            + (made.lost ? " · " + t("att.rescued_lost") + " " + made.lost : "")
            + (made.resummed ? " · " + t("att.rescued_resummed") + " " + made.resummed : "");
          await load();
          if (changed) changed();
        })));
      }
      if (file.origin === "fixed") {
        const give = button(t(file.shared ? "att.unshare" : "att.share"), () => run(async () => {
          await global.apiPost(base + "/" + file.id + "/share", { shared: !file.shared });
          message = t(file.shared ? "att.unshared" : "att.shared");
          await load();
        }));
        give.disabled = busy;
        actions.append(give);
        if (file.shared) about.push(el("div", { className: "sub", textContent: t("att.shared_note") }));
      }
      actions.append(drop);
      return el("div", { className: "board-row" }, el("b", { textContent: title }), ...findings(file), ...about,
        offerBox(file), actions);
    }

    function redraw() {
      if (!files.length && !failed) { node.replaceChildren(); return; }
      const inside = el("details", { className: "tri-box", open: true });
      inside.append(el("summary", { textContent: t("att.title") + " (" + files.length + ")" }));
      if (failed) inside.append(el("div", { className: "fe-msg bad", textContent: problem(failed) }));
      if (message) inside.append(el("div", { className: "fe-msg", textContent: message }));
      inside.append(el("div", { className: "sub", textContent: t("att.about") }), ...files.map(fileBox));
      node.replaceChildren(inside);
    }

    load();
    return { node, redraw, close: () => { gone = true; }, reload: load };
  }

  global.attachViews = { box };
})(window);
