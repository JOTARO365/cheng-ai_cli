/**
 * app-printers.js — what network printers report: on the devices page, as a short
 * list beside the map, and in the window of a ticket about a printer.
 *
 * Security (D19): everything a printer says is shown with textContent.  The only
 * link is to the printer's own web page, at the address kept on the floor plan,
 * which the server has checked to be a private one.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const REFRESH_MS = 60000;
  const TIMEOUT_MS = 40000;       // printers that do not answer take a while
  const ONLINE = { OK: ["ok", "prn.online"], WARN: ["warn", "prn.online"], DOWN: ["down", "prn.offline"] };

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });

  function when(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return "";
    const lang = typeof global.getLang === "function" && global.getLang() === "en" ? "en-GB" : "th-TH";
    return date.toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  const word = (key, fallback) => (t(key) === key ? fallback : t(key));

  function problems(report) {
    return report.problems.map((p) => pill(word("prn.p_" + p.code, p.code) + (p.text ? ": " + p.text : ""),
      p.severity === "error" ? "down" : "warn"));
  }

  function supply(item) {
    const row = el("div", { className: "prn-supply" }, el("span", { textContent: item.name || "-" }));
    if (item.percent === null) {
      row.append(el("span", { className: "sub", textContent: t("prn.level_unknown") }));
    } else {
      const bar = el("meter", { min: 0, max: 100, low: 15, high: 40, optimum: 100, value: item.percent });
      bar.setAttribute("aria-label", item.name);
      row.append(bar, el("span", { textContent: item.percent + "%" }));
    }
    return row;
  }

  function card(p) {
    const [look, key] = ONLINE[p.online] || ["off", "prn.unknown"];
    const box = el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, pill(t(key), look), el("b", { textContent: p.name }),
        sub([p.room, p.floor].filter(Boolean).join(" · "))));
    if (!p.ip) { box.append(sub(t("prn.no_ip"))); return box; }
    const address = el("div", { className: "mon-actions" }, el("span", { className: "mono", textContent: p.ip }));
    if (p.askable) {
      address.append(el("a", { href: "http://" + p.ip + "/", target: "_blank", rel: "noopener noreferrer",
        textContent: t("prn.open_page") }));
    }
    box.append(address);
    const report = p.report;
    if (!report) {
      box.append(sub(t(p.askable ? "prn.silent" : "prn.not_local")));
    } else {
      box.append(sub([word("prn.s_" + report.state, report.state), report.model].filter(Boolean).join(" · ")));
      const found = problems(report);
      box.append(found.length ? el("div", { className: "mon-actions" }, ...found) : sub(t("prn.no_problem")));
      if (report.panel.length) box.append(el("div", { className: "prn-panel mono", textContent: report.panel.join("\n") }));
      box.append(...report.supplies.map(supply));
      const counts = [report.jobs === null ? "" : t("prn.jobs") + " " + report.jobs,
        report.pages === null ? "" : t("prn.pages") + " " + report.pages].filter(Boolean).join(" · ");
      if (counts) box.append(sub(counts));
    }
    if (p.checked_at) box.append(sub(t("prn.checked") + " " + when(p.checked_at) + (report ? " · " + report.via.join(" + ").toUpperCase() : "")));
    return box;
  }

  async function fetchPrinters(query) {
    const { data } = await global.apiFetch("/api/v1/printers" + query, { timeoutMs: TIMEOUT_MS });
    return data.printers || [];
  }

  /** A place that loads printers and can draw them again when the language changes. */
  function place(draw) {
    const kept = { rows: null, failed: "", loading: false };
    kept.draw = () => draw(kept);
    kept.load = async (query) => {
      if (kept.loading) return;
      kept.loading = true;
      kept.draw();
      try {
        kept.rows = await fetchPrinters(query);
        kept.failed = "";
      } catch (err) {
        kept.failed = String(err.code || err.message);
      }
      kept.loading = false;
      kept.draw();
    };
    return kept;
  }

  const trouble = (kept) => (kept.failed ? el("div", { className: "fe-msg bad", textContent: t("msg.error_prefix") + kept.failed }) : "");

  // ── the devices page ──────────────────────────────────────────────────────

  const onDevices = place((kept) => {
    const node = $("devPrinters");
    if (!node) return;
    const again = el("button", { className: "btn", type: "button", disabled: kept.loading,
      textContent: t(kept.loading ? "prn.reading" : "prn.again"), onclick: () => kept.load("?again=1") });
    const parts = [el("div", { className: "mon-actions" }, el("b", { textContent: t("prn.title") }), again), trouble(kept)];
    if (kept.rows && !kept.rows.length) parts.push(sub(t("prn.none")));
    parts.push(el("div", { className: "prn-grid" }, ...(kept.rows || []).map(card)));
    node.replaceChildren(...parts);
  });
  const devices = () => onDevices.load("");

  // ── beside the map: only what needs a look ────────────────────────────────

  let timer = 0;
  const onMap = place((kept) => {
    const node = $("mapPrinters");
    if (!node) return;
    const bad = (kept.rows || []).filter((p) => p.online === "DOWN" || (p.report && p.report.problems.length));
    if (!bad.length) { node.replaceChildren(); return; }
    node.replaceChildren(el("div", { className: "card job-card" },
      el("b", { textContent: t("prn.attention") + " (" + bad.length + ")" }),
      ...bad.map((p) => el("div", { className: "prn-line" },
        el("div", { textContent: p.name + (p.room ? " · " + p.room : "") }),
        el("div", { className: "mon-actions" },
          ...(p.online === "DOWN" ? [pill(t("prn.offline"), "down")] : []),
          ...(p.report ? problems(p.report) : []))))));
  });

  function map() {
    const view = $("v-map");
    if (!view) return;
    global.clearInterval(timer);
    timer = global.setInterval(() => {
      if (view.hidden) global.clearInterval(timer);
      else onMap.load("");
    }, REFRESH_MS);
    onMap.load("");
  }

  // ── in a ticket window ────────────────────────────────────────────────────

  /** Shows the ticket's device when it is a printer; stays empty otherwise. */
  function box(deviceId) {
    const node = el("div", { className: "tri-box" });
    const kept = place((now) => {
      if (!now.rows || !now.rows.length) { node.replaceChildren(trouble(now)); node.hidden = !now.failed; return; }
      node.hidden = false;
      const again = el("button", { className: "btn", type: "button", disabled: now.loading,
        textContent: t(now.loading ? "prn.reading" : "prn.again"),
        onclick: () => now.load("?again=1&device=" + encodeURIComponent(deviceId)) });
      node.replaceChildren(el("div", { className: "mon-actions" }, el("b", { textContent: t("prn.title") }), again),
        trouble(now), ...now.rows.map(card));
    });
    node.hidden = true;
    kept.load("?device=" + encodeURIComponent(deviceId));
    return { node, redraw: kept.draw };
  }

  if (doc.addEventListener) {
    doc.addEventListener("vissanic:langchange", () => { onDevices.draw(); onMap.draw(); });
  }

  global.printerViews = { devices, map, box };
})(window);
