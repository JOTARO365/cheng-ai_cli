/**
 * app-inventory.js — what is installed on each device, how old it is, what its settings are, and where
 * they differ from the baseline.
 *
 * The page only records what a person reports (paste a list) and shows what the server compares; nothing
 * here reaches into a device.  The server keeps every rule.  Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const STAGES = ["planned", "active", "spare", "retired", "disposed"];
  const KINDS = ["pc", "laptop", "server", "printer", "switch", "router", "phone", "ups", "camera", "other"];
  const ADMIN = ["it_admin", "owner", "admin"];
  const STAGE_LOOK = { planned: "info", active: "ok", spare: "info", retired: "warn", disposed: "info" };

  let fleet = null;
  let selected = "";
  let detail = null;
  let note = null;
  let busy = false;
  let me = "";

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick, disabled: busy });
  const isAdmin = () => ADMIN.includes(me);

  function problem(err) {
    const code = String(err.code || err.message || "").split(":")[0];
    for (const prefix of ["inv.err_", "work.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code.startsWith("bad_") ? t("inv.err_bad_input") : code;
  }

  async function load() {
    try {
      const reply = await global.apiFetch("/api/v1/inventory");
      fleet = reply.data;
      me = fleet.me.role;
      if (selected) detail = (await global.apiFetch("/api/v1/inventory/" + encodeURIComponent(selected))).data;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  async function run(work, done) {
    if (busy) return;
    busy = true;
    note = null;
    draw();
    try {
      const result = await work();
      if (done) note = { text: () => (typeof done === "function" ? done(result) : t(done)), bad: false };
      await load();
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  const post = (path, body) => global.apiPost("/api/v1/inventory/" + path, body);

  function facts(pairs) {
    const list = el("dl", { className: "sum-facts" });
    for (const [key, value] of pairs) list.append(el("dt", { textContent: t(key) }), el("dd", { textContent: String(value) }));
    return list;
  }

  function table(heads, rows) {
    return el("div", { className: "sum-scroll" }, el("table", { className: "tbl" },
      el("thead", {}, el("tr", {}, ...heads.map((h) => el("th", { textContent: t(h) })))),
      el("tbody", {}, ...rows.map((cells) => el("tr", {}, ...cells.map((c) => (c instanceof Node ? el("td", {}, c) : el("td", { textContent: String(c) }))))))));
  }

  const lines = (text) => text.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  const when = (iso) => (iso ? new Date(iso).toLocaleString(global.getLang ? global.getLang() : undefined, { dateStyle: "short", timeStyle: "short" }) : "-");

  // ── the fleet ────────────────────────────────────────────────────────────

  function deviceRow(d) {
    const badges = [];
    if (d.drift) badges.push(pill(t("inv.drift") + " " + d.drift, "warn"));
    if (d.software_flags) badges.push(pill(t("inv.sw_flags") + " " + d.software_flags, "warn"));
    if (d.unplanned_recent) badges.push(pill(t("inv.unplanned") + " " + d.unplanned_recent, "down"));
    for (const flag of d.lifecycle_flags) badges.push(pill(t("inv.lf_" + flag), flag === "end_of_life_passed" ? "down" : "warn"));
    const fresh = !d.software_reported && !d.config_reported;
    const node = el("div", { className: "row click", tabIndex: 0, role: "button" },
      el("div", { className: "grow" }, el("b", { textContent: d.name }), sub(d.kind + (fresh ? " · " + t("inv.never_reported") : ""))),
      ...badges, pill(t("inv.stage_" + d.stage), STAGE_LOOK[d.stage] || "info"));
    const open = () => { selected = d.device_id; note = null; load(); };
    node.onclick = open;
    node.onkeydown = (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); } };
    return node;
  }

  function summary() {
    const devices = fleet.devices;
    const count = (pick) => devices.filter(pick).length;
    return el("div", { className: "card job-card" }, el("b", { textContent: t("inv.numbers") }), facts([
      ["inv.n_devices", devices.length], ["inv.n_attention", count((d) => d.drift || d.software_flags || d.unplanned_recent)],
      ["inv.n_unplanned", devices.reduce((n, d) => n + d.unplanned_recent, 0)], ["inv.n_eol", count((d) => d.lifecycle_flags.includes("end_of_life_passed"))],
      ["inv.n_reporting", count((d) => d.software_reported || d.config_reported) + " / " + devices.length]]));
  }

  function baselineForm() {
    const name = el("input", { type: "text", maxLength: 40 });
    const kinds = el("input", { type: "text", maxLength: 200, placeholder: KINDS.join(", ") });
    const expected = el("textarea", { rows: 4, placeholder: "firewall=on\nbitlocker=on" });
    return el("div", {}, el("b", { textContent: t("inv.baseline_new") }), sub(t("inv.baseline_note")),
      el("label", { className: "chg-field" }, el("span", { textContent: t("inv.f_name") }), name), el("label", { className: "chg-field" }, el("span", { textContent: t("inv.f_kinds") }), kinds),
      el("label", { className: "chg-field" }, el("span", { textContent: t("inv.f_expected") }), expected),
      el("div", { className: "mon-actions" }, button(t("inv.save"), () => run(async () => {
        const wanted = {};
        for (const line of lines(expected.value)) {
          const at = line.indexOf("=");
          if (at > 0) wanted[line.slice(0, at).trim()] = line.slice(at + 1).trim();
        }
        await global.apiPost("/api/v1/inventory/baselines", { name: name.value.trim(), kinds: kinds.value.split(",").map((s) => s.trim()).filter(Boolean), expected: wanted });
      }, "inv.saved"), "primary")));
  }

  function baselinesCard() {
    const rows = Object.entries(fleet.baselines).map(([name, b]) => {
      const row = el("div", { className: "row" }, el("div", { className: "grow" }, el("b", { textContent: name }),
        sub((b.kinds.join(", ") || t("inv.all_kinds")) + " · v" + b.version + " · " + Object.keys(b.expected).length + " " + t("inv.settings"))));
      if (isAdmin()) row.append(button(t("inv.remove"), () => run(async () => { await global.apiPost("/api/v1/inventory/baselines/" + encodeURIComponent(name) + "/remove", {}); }, "inv.removed")));
      return row;
    });
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("inv.baselines") + " (" + rows.length + ")" }), sub(t("inv.baselines_note")));
    box.append(rows.length ? el("div", { className: "list" }, ...rows) : sub(t("inv.none")));
    if (isAdmin()) box.append(baselineForm());
    return box;
  }

  function policyCard() {
    const policy = fleet.policy;
    const allowed = el("textarea", { rows: 4, value: policy.allowed.join("\n"), disabled: !isAdmin() });
    const prohibited = el("textarea", { rows: 4, value: policy.prohibited.join("\n"), disabled: !isAdmin() });
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("inv.policy") }), sub(t("inv.policy_note")),
      el("label", { className: "chg-field" }, el("span", { textContent: t("inv.allowed") }), allowed), el("label", { className: "chg-field" }, el("span", { textContent: t("inv.prohibited") }), prohibited));
    if (isAdmin()) {
      box.append(el("div", { className: "mon-actions" }, button(t("inv.save"), () => run(async () => {
        await global.apiPost("/api/v1/inventory/policy", { allowed: lines(allowed.value), prohibited: lines(prohibited.value) });
      }, "inv.saved"), "primary")), sub(t("inv.policy_version") + " " + policy.version));
    }
    return box;
  }

  // ── one device ───────────────────────────────────────────────────────────

  function lifecycleCard(d) {
    const life = d.lifecycle;
    const stage = el("select", {}, ...STAGES.map((s) => el("option", { value: s, textContent: t("inv.stage_" + s) })));
    stage.value = life.stage;
    const bought = el("input", { type: "date", value: life.purchased });
    const eol = el("input", { type: "date", value: life.basis === "set by hand" ? life.end_of_life : "" });
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("inv.lifecycle") }), facts([
      ["inv.f_stage", t("inv.stage_" + life.stage)], ["inv.f_purchased", life.purchased || "-"],
      ["inv.f_eol", (life.end_of_life || "-") + (life.basis ? " (" + (life.basis === "set by hand" ? t("inv.by_hand") : life.basis) + ")" : "")]]));
    if (life.flags.length) box.append(el("div", { className: "mon-actions" }, ...life.flags.map((f) => pill(t("inv.lf_" + f), f === "end_of_life_passed" ? "down" : "warn"))));
    box.append(el("label", { className: "chg-field" }, el("span", { textContent: t("inv.f_stage") }), stage), el("label", { className: "chg-field" }, el("span", { textContent: t("inv.f_purchased") }), bought),
      el("label", { className: "chg-field" }, el("span", { textContent: t("inv.f_eol_by_hand") }), eol), sub(t("inv.eol_note")),
      el("div", { className: "mon-actions" }, button(t("inv.save"), () => run(async () => {
        await post(encodeURIComponent(d.device_id) + "/lifecycle", { stage: stage.value, purchased: bought.value, eol_override: eol.value });
      }, "inv.saved"), "primary")));
    return box;
  }

  function softwareCard(d) {
    const sw = d.software;
    const flagOf = new Map(sw.flags.map((f) => [f.name, f.flag]));
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("inv.software") + " (" + sw.count + ")" }),
      sub(sw.reported_at ? t("inv.reported_at") + " " + when(sw.reported_at) : t("inv.never_reported")));
    if (sw.items.length) {
      box.append(table(["inv.f_name", "inv.f_version", "inv.f_policy"], sw.items.map((s) => [s.name, s.version || "-",
        flagOf.has(s.name) ? pill(t("inv.flag_" + flagOf.get(s.name)), "warn") : ""])));
    }
    const area = el("textarea", { rows: 5, placeholder: "7-Zip | 23.01\nMicrosoft Office | 16.0" });
    box.append(el("b", { textContent: t("inv.report_software") }), sub(t("inv.report_software_note")), area,
      el("div", { className: "mon-actions" }, button(t("inv.report"), () => run(async () => {
        const items = lines(area.value).map((line) => {
          const [name, ...rest] = line.split(/\s*[|\t]\s*/);
          return { name, version: rest.join(" ") };
        });
        return post(encodeURIComponent(d.device_id) + "/software", { items, source: "manual" });
      }, (r) => t("inv.reported") + " " + (r.data.first_report ? t("inv.first_report") : "+" + r.data.added.length + " / -" + r.data.removed.length + " / ~" + r.data.changed.length)), "primary")));
    return box;
  }

  function configCard(d) {
    const cfg = d.config;
    const drifting = new Set(cfg.drift.filter((x) => x.state === "differs").map((x) => x.key));
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("inv.config") }),
      sub(cfg.reported_at ? t("inv.reported_at") + " " + when(cfg.reported_at) : t("inv.never_reported")));
    const entries = Object.entries(cfg.values);
    if (entries.length) box.append(table(["inv.f_setting", "inv.f_value"], entries.map(([k, v]) => [k, drifting.has(k) ? pill(v, "warn") : v])));
    if (cfg.drift.length) {
      box.append(el("b", { textContent: t("inv.drift_title") }), table(["inv.f_baseline", "inv.f_setting", "inv.f_expected_value", "inv.f_value", "inv.f_state"],
        cfg.drift.map((x) => [x.baseline + " v" + x.baseline_version, x.key, x.expected, x.actual === null ? "-" : x.actual, t("inv.drift_" + x.state)])));
    }
    const area = el("textarea", { rows: 5, placeholder: "firewall=on\nbitlocker=off" });
    box.append(el("b", { textContent: t("inv.report_config") }), sub(t("inv.report_config_note")), area,
      el("div", { className: "mon-actions" }, button(t("inv.report"), () => run(async () => {
        const values = {};
        for (const line of lines(area.value)) {
          const at = line.indexOf("=");
          if (at > 0) values[line.slice(0, at).trim()] = line.slice(at + 1).trim();
        }
        return post(encodeURIComponent(d.device_id) + "/config", { values, source: "manual" });
      }, (r) => t("inv.reported") + " " + (r.data.first_report ? t("inv.first_report") : r.data.changes.length + " " + t("inv.changes") + (r.data.unplanned.length ? " · " + r.data.unplanned.length + " " + t("inv.unplanned") : ""))), "primary")));
    return box;
  }

  function historyCard(d) {
    const box = el("div", { className: "card job-card" }, el("b", { textContent: t("inv.history") }), sub(t("inv.history_note")));
    if (!d.history.length) {
      box.append(sub(t("inv.none")));
      return box;
    }
    box.append(...d.history.slice().reverse().slice(0, 25).map((e) => {
      const what = e.kind === "config" ? e.key + ": " + (e.old === null ? "-" : e.old) + " → " + (e.new === null ? "-" : e.new)
        : e.kind === "software" ? ["added", "removed", "changed"].map((k) => (e[k] && e[k].length ? t("inv.ev_" + k) + " " + e[k].join(", ") : "")).filter(Boolean).join(" · ")
        : t("inv.ev_lifecycle") + " " + (e.stage || "");
      const covered = e.kind === "lifecycle" ? "" : e.covered_by.length ? " · " + t("inv.covered_by") + " " + e.covered_by.join(", ") : " · " + t("inv.not_covered");
      return el("div", { className: "sub" + (e.kind !== "lifecycle" && !e.covered_by.length ? " down" : ""), textContent: when(e.ts) + " · " + e.by + " · " + what + covered });
    }));
    return box;
  }

  function deviceView() {
    const d = detail;
    const head = el("div", { className: "card job-card" }, el("div", { className: "mon-actions" }, el("b", { textContent: d.name }),
      pill(d.kind, "info"), pill(t("inv.stage_" + d.lifecycle.stage), STAGE_LOOK[d.lifecycle.stage] || "info")));
    if (d.unplanned_recent.length) head.append(el("div", { className: "fe-msg bad", textContent: d.unplanned_recent.length + " " + t("inv.unplanned_note") }));
    return [button(t("chg.back"), () => { selected = ""; detail = null; draw(); }), head, lifecycleCard(d), softwareCard(d), configCard(d), historyCard(d)];
  }

  // ── the page ─────────────────────────────────────────────────────────────

  function draw() {
    const node = $("invCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (fleet) {
      if (selected && detail) parts.push(...deviceView());
      else {
        parts.push(summary(), el("div", { className: "card job-card" }, el("b", { textContent: t("inv.devices") }), sub(t("inv.devices_note")),
          fleet.devices.length ? el("div", { className: "list" }, ...fleet.devices.map(deviceRow)) : sub(t("inv.no_devices"))),
        baselinesCard(), policyCard());
      }
    }
    node.replaceChildren(...parts);
  }

  function show() {
    if (!$("invCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    selected = "";
    detail = null;
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);
  global.inventoryViews = { show };
})(window);
