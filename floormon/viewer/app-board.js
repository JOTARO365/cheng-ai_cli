/**
 * app-board.js — on the Server page: announcements shown on the staff page.
 *
 * Security (D19): textContent and field values only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const HOURS = [4, 24, 72, 168];

  let data = null;
  let note = null;               // {text(), bad}
  let busy = false;
  const typed = { text: "", level: "problem", hours: "24" };

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick, disabled: busy });

  function problem(err) {
    const code = String(err.code || err.message || "");
    for (const prefix of ["board.err_", "work.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code;
  }

  function when(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return "";
    const lang = typeof global.getLang === "function" && global.getLang() === "en" ? "en-GB" : "th-TH";
    return date.toLocaleString(lang, { dateStyle: "short", timeStyle: "short" });
  }

  async function load() {
    try {
      ({ data } = await global.apiFetch("/api/v1/board"));
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  async function send(path, body, done) {
    if (busy) return false;
    busy = true;
    note = null;
    draw();
    let ok = false;
    try {
      ({ data } = await global.apiPost("/api/v1/board" + path, body));
      note = { text: () => t(done), bad: false };
      ok = true;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
    return ok;
  }

  function choose(name, choices) {
    const node = el("select", { name }, ...choices.map(([v, label]) => el("option", { value: v, textContent: label })));
    node.value = typed[name];
    node.onchange = () => { typed[name] = node.value; };
    node.setAttribute("aria-label", t("board." + name));
    return node;
  }

  function form() {
    const text = el("textarea", { name: "text", rows: 2, maxLength: 300, value: typed.text, placeholder: t("board.hint") });
    text.setAttribute("aria-label", t("board.hint"));
    text.oninput = () => { typed.text = text.value; };
    return [text, el("div", { className: "mon-actions" },
      choose("level", [["problem", t("board.level_problem")], ["info", t("board.level_info")]]),
      choose("hours", HOURS.map((h) => [String(h), t("board.for") + " " + (h < 48 ? h + " " + t("sum.hours") : h / 24 + " " + t("sum.days"))])),
      button(t("board.post"), async () => {
        const ok = await send("", { text: typed.text, level: typed.level, hours: Number(typed.hours) }, "board.posted");
        if (ok) { typed.text = ""; draw(); }
      }, "primary"))];
  }

  function row(item) {
    const head = el("div", { className: "mon-actions" },
      pill(t(item.live ? "board.live" : "board.over"), item.live ? (item.level === "problem" ? "warn" : "info") : "off"),
      el("span", { className: "kb-text", textContent: item.text }));
    const box = el("div", { className: "board-row" }, head,
      sub(item.by + " · " + when(item.at) + " · " + t("board.until") + " " + when(item.ended_at || item.until)));
    if (item.live) box.append(el("div", { className: "mon-actions" }, button(t("board.end"), () => send("/" + item.id + "/end", {}, "board.ended"))));
    return box;
  }

  function draw() {
    const node = $("boardBox");
    if (!node) return;
    const card = el("div", { className: "card job-card board-card" }, el("b", { textContent: t("board.title") }), sub(t("board.explain")));
    if (note) card.append(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) {
      if (!data.door_open) card.append(el("div", { className: "fe-msg bad", textContent: t("board.door_shut") }));
      else if (!data.part_on) card.append(el("div", { className: "fe-msg bad", textContent: t("board.part_off") }));
      card.append(...form(), ...data.news.map(row));
    }
    node.replaceChildren(card);
  }

  function show() {
    if (!$("boardBox")) return;
    note = null;
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.boardViews = { show };
})(window);
