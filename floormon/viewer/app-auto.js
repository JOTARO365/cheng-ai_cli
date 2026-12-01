/**
 * app-auto.js — on the approvals page: how much the AI may approve by itself,
 * whose computer is whose, and what it has approved.
 *
 * Security (D19): textContent only.  The server decides what is allowed.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);

  let data = null;
  let note = null;               // {text(), bad}
  let wanted = null;             // {level, auto_look} as chosen but not saved
  let sure = false;
  let busy = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick, disabled: busy });
  const ticketNo = (value) => "TKT-" + String(value).padStart(4, "0");
  const action = (name) => (name === "file_change" ? t("auto.file_change") : t("tri.a_" + name));

  function problem(err) {
    const code = String(err.code || err.message || "");
    for (const prefix of ["auto.err_", "work.err_", "ai.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code;
  }

  /** Unattended, "owner only" means a personal subscription is the active provider. */
  const whyNot = (code) => (code === "owner_only" ? "subscription" : code);

  function when(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return "";
    const lang = typeof global.getLang === "function" && global.getLang() === "en" ? "en-GB" : "th-TH";
    return date.toLocaleString(lang, { dateStyle: "short", timeStyle: "short" });
  }

  async function load() {
    try {
      ({ data } = await global.apiFetch("/api/v1/auto"));
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  async function send(path, body) {
    if (busy) return;
    busy = true;
    note = null;
    draw();
    try {
      ({ data } = await global.apiPost("/api/v1/auto/" + path, body));
      wanted = null;
      note = { text: () => t("auto.saved"), bad: false };
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    sure = false;
    draw();
  }

  function levelRows(chosen) {
    const rows = [{ level: 0, actions: [] }, ...data.levels];
    return rows.map((row) => {
      const radio = el("input", { type: "radio", name: "autoLevel", value: String(row.level),
        checked: chosen.level === row.level, disabled: !data.can_change });
      radio.onchange = () => { wanted = { ...chosen, level: row.level }; sure = false; draw(); };
      const what = row.level === 0 ? t("auto.nothing") : (row.level > 1 ? t("auto.also") + " " : "") + row.actions.map(action).join(", ");
      return el("label", { className: "auto-level" }, radio,
        el("span", {}, el("b", { textContent: t("auto.level") + " " + row.level + " " }), el("span", { textContent: what })));
    });
  }

  function settingsCard() {
    const saved = { level: data.level, auto_look: data.auto_look };
    const chosen = wanted || saved;
    const box = el("div", { className: "card job-card auto-card" },
      el("div", { className: "mon-actions" }, pill(data.level ? t("auto.on") + " " + data.level : t("auto.off"), data.level ? "warn" : "off"),
        el("b", { textContent: t("auto.title") })),
      sub(t("auto.explain")), ...levelRows(chosen),
      sub(t("auto.never") + " " + data.never.map(action).join(", ")));
    const looks = el("input", { type: "checkbox", checked: chosen.auto_look && chosen.level > 0, disabled: !data.can_change || chosen.level === 0 });
    looks.onchange = () => { wanted = { ...chosen, auto_look: looks.checked }; sure = false; draw(); };
    box.append(el("label", { className: "auto-level" }, looks, el("span", { textContent: t("auto.look") })),
      sub(t("auto.look_note")),
      sub(t("auto.limits") + " " + data.per_computer_day + " / " + data.per_day + " · " + data.looks_per_hour));
    if (data.auto_look && !data.provider.available) {
      box.append(el("div", { className: "fe-msg bad", textContent: t("auto.look_blocked") + " " + problem({ code: whyNot(data.provider.reason) }) }));
    } else if (data.auto_look && data.last_problem) {
      box.append(el("div", { className: "fe-msg bad", textContent: t("auto.look_failed") + " " + problem({ code: whyNot(data.last_problem) }) }));
    }
    if (data.stale.length) box.append(el("div", { className: "fe-msg bad", textContent: t("auto.stale") + " " + data.stale.map(action).join(", ") }));
    if (data.changed_by) box.append(sub(t("auto.set_by") + " " + data.changed_by + " · " + when(data.changed_at)));
    if (data.can_change) {
      const more = chosen.level > saved.level || (chosen.auto_look && !saved.auto_look) || data.stale.length > 0;
      const changed = chosen.level !== saved.level || chosen.auto_look !== saved.auto_look || data.stale.length > 0;
      const actions = el("div", { className: "mon-actions" });
      if (changed) {
        actions.append(button(t(more && sure ? "auto.save_sure" : "work.save"), () => {
          if (more && !sure) { sure = true; draw(); return; }
          send("level", { level: chosen.level, auto_look: chosen.auto_look && chosen.level > 0 });
        }, "primary"));
      }
      if (data.level) actions.append(button(t("auto.stop"), () => send("level", { level: 0, auto_look: false }), "danger"));
      box.append(actions);
      if (!data.can_raise) box.append(sub(t("auto.owner_raises")));
    }
    return box;
  }

  function computersCard() {
    const box = el("details", { className: "card job-card auto-computers" },
      el("summary", { textContent: t("auto.computers") }), sub(t("auto.computers_note")));
    box.open = data.level >= 2;
    if (!data.computers.length) box.append(sub(t("auto.no_computers")));
    for (const computer of data.computers) {
      const pick = el("select", { disabled: !data.can_change || busy },
        el("option", { value: "", textContent: t("auto.nobody") }),
        ...data.staff.map((p) => el("option", { value: p.username, textContent: p.name + " (" + p.username + ")" })));
      pick.value = computer.user;
      pick.setAttribute("aria-label", computer.name);
      pick.onchange = () => send("computers", { computer_id: computer.computer_id, username: pick.value });
      box.append(el("div", { className: "mon-actions" }, el("b", { textContent: computer.name }),
        pill(t(computer.online ? "auto.online" : "auto.offline"), computer.online ? "ok" : "off"), pick));
    }
    return box;
  }

  function usedCard() {
    const box = el("details", { className: "card job-card" }, el("summary", { textContent: t("auto.used") + " (" + data.used.length + ")" }));
    if (!data.used.length) box.append(sub(t("auto.none_used")));
    for (const row of data.used) {
      box.append(sub([when(row.at), ticketNo(row.ticket), action(row.action), t("auto.level") + " " + row.level].join(" · ")));
    }
    return box;
  }

  function draw() {
    const node = $("autoBox");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) parts.push(settingsCard(), computersCard(), usedCard());
    node.replaceChildren(...parts);
  }

  function show() {
    if (!$("autoBox")) return;
    note = null;
    wanted = null;
    sure = false;
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.autoViews = { show };
})(window);
