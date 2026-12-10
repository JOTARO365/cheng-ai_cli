/**
 * app-assets.js — the asset register and the address ranges.
 *
 * Security (D19): textContent and field values only.  The server checks every
 * change; a downloaded sheet is made by the server.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const TEXT = [["owner", 60], ["serial", 60], ["model", 80], ["os_version", 60]];
  const DATES = ["last_update", "warranty_until"];
  const SHOWN = 200;

  let data = null;
  let note = null;               // {text(), bad}
  let busy = false;
  let editing = null;            // {key, values}
  let search = "";
  let sheet = null;              // {text, result}
  let sure = "";
  const range = { name: "", addresses: "", dept: "", kinds: "", reserved: "" };
  const offers = {};             // suggested address by range id

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick, disabled: busy });
  const dept = (name) => (name ? t("acc.dept_" + name) : "");
  const field = (name, input) => el("label", { className: "tri-part" }, el("b", { textContent: t("asset.f_" + name) }), input);

  function problem(err) {
    const code = String(err.code || err.message || "");
    for (const prefix of ["asset.err_", "work.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code;
  }

  async function load() {
    try {
      ({ data } = await global.apiFetch("/api/v1/assets"));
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
    sure = "";
    draw();
  }

  const send = (path, body, done) => run(async () => {
    ({ data } = await global.apiPost("/api/v1/assets" + path, body));
    if (done) note = { text: () => t(done), bad: false };
  });

  function twice(key, work) {
    if (sure !== key) { sure = key; draw(); return; }
    work();
  }

  function select(name, choices, value, onchange) {
    const node = el("select", { name }, ...choices.map(([v, label]) => el("option", { value: v, textContent: label })));
    node.value = value;
    node.onchange = () => onchange(node.value);
    return node;
  }

  const input = (name, props, values) => {
    const node = el("input", { name, value: values[name] || "", ...props });
    node.oninput = () => { values[name] = node.value; };
    return node;
  };

  // ── one asset ─────────────────────────────────────────────────────────────

  function editor() {
    const values = editing.values;
    const own = !editing.row || !editing.row.device_id;
    const parts = [el("b", { textContent: editing.row ? editing.row.name : t("asset.new") })];
    if (own) {
      parts.push(field("name", input("name", { maxLength: 60 }, values)),
        field("kind", input("kind", { maxLength: 60 }, values)));
    } else {
      parts.push(sub(t("asset.from_plan")));
    }
    parts.push(field("dept", select("dept", [["", "-"], ...data.departments.map((d) => [d, dept(d)])], values.dept || "",
      (v) => { values.dept = v; })));
    for (const [name, limit] of TEXT) parts.push(field(name, input(name, { maxLength: limit }, values)));
    for (const name of DATES) parts.push(field(name, input(name, { type: "date" }, values)));
    parts.push(field("note", input("note", { maxLength: 200 }, values)), sub(t("asset.private")),
      el("div", { className: "mon-actions" }, button(t("work.save"), () => run(async () => {
        const fields = { ...values };
        if (!own) { delete fields.name; delete fields.kind; }
        ({ data } = await global.apiPost("/api/v1/assets", { key: editing.row ? editing.row.key : "", fields }));
        editing = null;
        note = { text: () => t("auto.saved"), bad: false };
      }), "primary"), button(t("floor.cancel"), () => { editing = null; draw(); })));
    return el("div", { className: "card job-card kb-editor asset-editor" }, ...parts);
  }

  function edit(row) {
    const values = {};
    for (const name of ["name", "kind", "dept", "note", ...TEXT.map((f) => f[0]), ...DATES]) values[name] = row ? row[name] : "";
    editing = { row, values };
    draw();
    const box = doc.querySelector(".asset-editor");
    if (box && box.scrollIntoView) box.scrollIntoView({ block: "nearest" });
  }

  function assetCard(row) {
    const head = el("div", { className: "mon-actions" }, el("b", { textContent: row.name }));
    if (row.kind) head.append(pill(row.kind, "info"));
    for (const flag of row.flags) head.append(pill(t("asset.flag_" + flag), flag === "warranty_ended" || flag === "update_old" ? "warn" : "off"));
    if (row.missing) head.append(pill(t("asset.missing"), "off"));
    const facts = [row.ip, row.room, row.dept ? t("asset.f_dept") + " " + dept(row.dept) : "", row.owner ? t("asset.f_owner") + " " + row.owner : "",
      row.serial ? "S/N " + row.serial : "", row.model, row.os_version,
      row.last_update ? t("asset.f_last_update") + " " + row.last_update : "",
      row.warranty_until ? t("asset.f_warranty_until") + " " + row.warranty_until : "", row.note];
    const actions = el("div", { className: "mon-actions" }, button(t("kb.edit"), () => edit(row)));
    if (data.can_manage && !row.on_plan) {
      actions.append(button(t(sure === row.key ? "asset.remove_sure" : "asset.remove"),
        () => twice(row.key, () => send("/remove", { key: row.key }, "asset.removed")), "danger"));
    }
    const card = el("div", { className: "card job-card asset-card" }, head, sub(facts.filter(Boolean).join(" · ") || "-"), actions);
    if (global.qrViews && row.on_plan) card.append(global.qrViews.box("device", row.device_id));
    return card;
  }

  function matching() {
    const wanted = search.trim().toLowerCase();
    return data.assets.filter((r) => !wanted
      || [r.name, r.ip, r.owner, r.serial, r.model, r.room, r.kind, dept(r.dept)].join(" ").toLowerCase().includes(wanted));
  }

  function cards() {
    const rows = matching();
    const parts = rows.slice(0, SHOWN).map(assetCard);
    if (rows.length > SHOWN) parts.push(sub(t("asset.more")));
    return parts.length ? parts : [sub(t("asset.none"))];
  }

  function assetList() {
    const flagged = data.assets.filter((r) => r.flags.length).length;
    const box = el("input", { type: "search", value: search, placeholder: t("asset.search") });
    box.setAttribute("aria-label", t("asset.search"));
    box.oninput = () => { search = box.value; const list = $("assetList"); if (list) list.replaceChildren(...cards()); };
    const list = el("div", { className: "asset-list", id: "assetList" });
    list.append(...cards());
    return [el("div", { className: "mon-actions" }, el("b", { textContent: t("asset.title") + " (" + data.assets.length + ")" }),
      button(t("asset.new"), () => edit(null))),
    sub(t("asset.flagged") + " " + flagged + " · " + t("asset.rules") + " " + data.rules.warranty_soon_days + " / " + data.rules.update_days),
    box, list];
  }

  // ── address ranges ────────────────────────────────────────────────────────

  function rangeCard(item) {
    const limits = [item.dept ? dept(item.dept) : "", item.kinds.join(", "),
      item.reserved.length ? t("asset.reserved") + " " + item.reserved.join(", ") : ""].filter(Boolean).join(" · ");
    const box = el("div", { className: "card job-card range-card" }, el("b", { textContent: item.name }),
      el("div", { textContent: item.first + " – " + item.last }),
      sub(t("asset.used") + " " + item.used + " / " + item.size + " · " + t("asset.free") + " " + item.free));
    if (limits) box.append(sub(limits));
    const actions = el("div", { className: "mon-actions" }, button(t("asset.suggest"), () => run(async () => {
      const reply = await global.apiPost("/api/v1/assets/ranges/" + item.id + "/suggest", {});
      offers[item.id] = reply.data;
    })));
    if (data.can_manage && !data.plan.from_ip_plan) {
      actions.append(button(t(sure === "r" + item.id ? "asset.remove_sure" : "asset.remove"),
        () => twice("r" + item.id, () => send("/ranges/" + item.id + "/remove", {}, "asset.removed")), "danger"));
    }
    box.append(actions);
    const offer = offers[item.id];
    if (offer) {
      box.append(el("div", { className: "fe-msg " + (offer.checked ? "ok" : "bad"),
        textContent: offer.ip + " · " + t(offer.checked ? "asset.silent" : "asset.not_asked") }));
    }
    return box;
  }

  function rangeForm() {
    const list = (text) => text.split(/[\s,]+/).filter(Boolean);
    return el("details", { className: "card job-card kb-editor range-form" },
      el("summary", { textContent: t("asset.add_range") }),
      field("range_name", input("name", { maxLength: 60 }, range)),
      field("addresses", input("addresses", { maxLength: 40, placeholder: "192.168.1.0/24 · 192.168.1.10-192.168.1.99" }, range)),
      field("dept", select("dept", [["", "-"], ...data.departments.map((d) => [d, dept(d)])], range.dept, (v) => { range.dept = v; })),
      field("kinds", input("kinds", { maxLength: 200, placeholder: data.kinds.join(", ") }, range)),
      field("reserved", input("reserved", { maxLength: 2000, placeholder: "192.168.1.1, 192.168.1.2" }, range)),
      el("div", { className: "mon-actions" }, button(t("asset.add_range"), () => run(async () => {
        ({ data } = await global.apiPost("/api/v1/assets/ranges",
          { ...range, kinds: list(range.kinds), reserved: list(range.reserved) }));
        for (const key of Object.keys(range)) range[key] = "";
        note = { text: () => t("auto.saved"), bad: false };
      }), "primary")));
  }

  function planPart() {
    const parts = [el("b", { textContent: t("asset.plan") }), sub(t("asset.plan_note"))];
    if (data.plan.unreadable) parts.push(el("div", { className: "fe-msg bad", textContent: t("plan.err_unreadable") }));
    parts.push(...(data.plan.ranges.length ? data.plan.ranges.map(rangeCard) : [sub(t("asset.no_ranges"))]));
    if (data.plan.problems.length) {
      parts.push(el("b", { textContent: t("asset.problems") + " (" + data.plan.problems.length + ")" }),
        ...data.plan.problems.slice(0, SHOWN).map((p) => el("div", { className: "fe-msg bad asset-problem",
          textContent: [t("asset.p_" + p.code), p.ip, p.devices.join(", "), p.range].filter(Boolean).join(" · ") })));
    }
    if (data.plan.from_ip_plan) {
      parts.push(el("div", { className: "mon-actions" }, button(t("asset.open_plan"), () => global.showView("v-ipplan"))));
    } else if (data.can_manage) parts.push(rangeForm());
    return parts;
  }

  // ── spreadsheets ──────────────────────────────────────────────────────────

  /** Excel in Thai often saves Windows-874: use it when the bytes are not UTF-8. */
  async function textOf(file) {
    const bytes = await file.arrayBuffer();
    try {
      return new global.TextDecoder("utf-8", { fatal: true }).decode(bytes);
    } catch (_) {
      return new global.TextDecoder("windows-874").decode(bytes);
    }
  }

  const applySheet = () => run(async () => {
    ({ data } = await global.apiPost("/api/v1/assets/import", { csv: sheet.text, apply: true }));
    sheet = null;
    note = { text: () => t("asset.imported"), bad: false };
  });

  function sheetPart() {
    if (!data.can_manage) return [];
    const pick = el("input", { type: "file", accept: ".csv,text/csv", disabled: busy });
    pick.setAttribute("aria-label", t("asset.choose"));
    pick.onchange = () => run(async () => {
      const file = pick.files && pick.files[0];
      if (!file) return;
      if (file.size > 200 * 1024) throw new Error("file_too_large");
      sheet = { text: await textOf(file), result: null };
      ({ data } = await global.apiPost("/api/v1/assets/import", { csv: sheet.text, apply: false }));
      sheet.result = data.imported;
    });
    const box = el("div", { className: "card job-card asset-sheet" }, el("b", { textContent: t("asset.sheet") }),
      sub(t("asset.sheet_note")),
      el("div", { className: "mon-actions" }, el("a", { className: "btn", href: "/api/v1/assets/export.csv", textContent: t("asset.export"), download: "vissanix-assets.csv" })),
      el("label", { className: "tri-part" }, el("b", { textContent: t("asset.choose") }), pick));
    const result = sheet && sheet.result;
    if (result) {
      box.append(el("div", { className: "fe-msg " + (result.error_count ? "bad" : "ok"),
        textContent: t("asset.will_add") + " " + result.added + " · " + t("asset.will_change") + " " + result.changed + " · " + t("asset.bad_rows") + " " + result.error_count }));
      for (const row of result.errors) box.append(sub(t("asset.line") + " " + row.line + ": " + problem({ code: row.code })));
      if (!result.error_count) box.append(el("div", { className: "mon-actions" }, button(t("asset.apply"), applySheet, "primary")));
    }
    return [box];
  }

  function draw() {
    const node = $("assetCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (editing && data) parts.push(editor());
    if (data) parts.push(...assetList(), ...planPart(), ...sheetPart());
    node.replaceChildren(...parts);
  }

  function show() {
    if (!$("assetCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    sure = "";
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.assetViews = { show };
})(window);
