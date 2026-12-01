/**
 * app-moves.js — on the asset page: moves announced beforehand, and what came back.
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
  const typed = { device_id: "", to_room: "", to_dept: "", hours: "24" };
  const offers = {};             // suggested address by move id

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick, disabled: busy });
  const dept = (name) => (name ? t("acc.dept_" + name) : "-");

  function problem(err) {
    const code = String(err.code || err.message || "");
    for (const prefix of ["move.err_", "asset.err_", "work.err_"]) {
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
      ({ data } = await global.apiFetch("/api/v1/moves"));
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  async function run(work) {
    if (busy) return;
    busy = true;
    note = null;
    draw();
    try {
      await work();
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  const act = (move, action) => run(async () => {
    ({ data } = await global.apiPost("/api/v1/moves/" + move.id, { action }));
  });

  function select(name, choices) {
    const node = el("select", { name }, ...choices.map(([v, label]) => el("option", { value: v, textContent: label })));
    node.value = typed[name];
    node.onchange = () => { typed[name] = node.value; };
    return node;
  }
  const field = (name, input) => el("label", { className: "tri-part" }, el("b", { textContent: t("move.f_" + name) }), input);

  function form() {
    const room = el("input", { name: "to_room", maxLength: 60, value: typed.to_room });
    room.setAttribute("list", "moveRooms");
    room.oninput = () => { typed.to_room = room.value; };
    return el("details", { className: "move-form" }, el("summary", { textContent: t("move.new") }),
      field("device", select("device_id", [["", "-"], ...data.devices.map((d) => [d.device_id, d.name + (d.room ? " · " + d.room : "")])])),
      field("room", room), el("datalist", { id: "moveRooms" }, ...data.rooms.map((r) => el("option", { value: r }))),
      field("dept", select("to_dept", [["", "-"], ...data.departments.map((d) => [d, dept(d)])])),
      field("hours", select("hours", HOURS.map((h) => [String(h), h < 48 ? h + " " + t("sum.hours") : h / 24 + " " + t("sum.days")]))),
      el("div", { className: "mon-actions" }, button(t("move.declare"), () => run(async () => {
        ({ data } = await global.apiPost("/api/v1/moves", { ...typed, hours: Number(typed.hours) }));
        typed.device_id = "";
        typed.to_room = "";
        note = { text: () => t("move.declared"), bad: false };
      }), "primary")));
  }

  function moveRow(move) {
    const look = { moving: "info", returned: "ok", missing: "warn", confirmed: "off", cancelled: "off" }[move.state];
    const box = el("div", { className: "board-row move-row" },
      el("div", { className: "mon-actions" }, pill(t("move.s_" + move.state), look), el("b", { textContent: move.name })),
      sub((move.from_room || "-") + " → " + move.to_room + " · " + t("move.f_dept") + " " + dept(move.to_dept)),
      sub(move.declared_by + " · " + when(move.at) + (move.state === "moving" ? " · " + t("move.expected") + " " + when(move.until) : "")));
    const open = move.state === "moving" || move.state === "returned" || move.state === "missing";
    if (open) {
      box.append(sub("IP " + (move.ip_before || "-") + (move.ip_now && move.ip_now !== move.ip_before ? " → " + move.ip_now : "")));
      if (move.ip_check === "outside") {
        box.append(el("div", { className: "fe-msg bad", textContent: t("move.ip_outside") + " " + move.range_name }));
      } else if (move.ip_check === "fits") {
        box.append(sub(t("move.ip_fits") + " " + move.range_name));
      } else if (move.ip_check === "no_range" && move.to_dept) {
        box.append(sub(t("move.ip_no_range")));
      }
      const actions = el("div", { className: "mon-actions" });
      if (move.ip_check === "outside") {
        actions.append(button(t("asset.suggest"), () => run(async () => {
          const reply = await global.apiPost("/api/v1/assets/ranges/" + move.range_id + "/suggest", {});
          offers[move.id] = reply.data;
        })));
      }
      if (data.can_manage) {
        if (move.state !== "returned") actions.append(button(t("move.arrived"), () => act(move, "arrived")));
        if (move.state !== "moving") actions.append(button(t("move.confirm"), () => act(move, "confirm"), "primary"));
        if (move.state !== "returned") actions.append(button(t("move.cancel"), () => act(move, "cancel")));
      }
      box.append(actions);
      const offer = offers[move.id];
      if (offer) {
        box.append(el("div", { className: "fe-msg " + (offer.checked ? "ok" : "bad"),
          textContent: offer.ip + " · " + t(offer.checked ? "asset.silent" : "asset.not_asked") }));
      }
      if (move.state === "returned") box.append(sub(t("move.todo")));
    }
    return box;
  }

  function draw() {
    const node = $("moveBox");
    if (!node) return;
    const card = el("div", { className: "card job-card move-card" }, el("b", { textContent: t("move.title") }), sub(t("move.explain")));
    if (note) card.append(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) {
      if (data.can_manage) card.append(form());
      card.append(...(data.moves.length ? data.moves.map(moveRow) : [sub(t("move.none"))]));
    }
    node.replaceChildren(card);
  }

  function show() {
    if (!$("moveBox")) return;
    note = null;
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.moveViews = { show };
})(window);
