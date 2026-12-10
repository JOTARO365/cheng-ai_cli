/**
 * app-ipplan.js — "IP plan": the networks and which addresses are for what.
 * Edited here, saved as a whole; "try it" asks the server about the draft.
 *
 * Security (D19): textContent / DOM APIs only.  The server checks every change.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);

  let data = null;           // what the server holds (and what may be chosen)
  let draft = null;          // {networks, ranges} being edited
  let dirty = false;
  let sure = "";             // a delete or preset waiting for its second press
  let note = null;           // {text(), bad}
  let offers = {};
  let busy = false;
  const net = { name: "", cidr: "", vlan: "", gw: "" };
  const blank = () => ({ from: "", to: "", room: "", dept: "", type: "", device: "", mode: "dhcp", manage: "check", action: "notify", reserved: "" });
  let range = blank();
  const probe = { device: "", ip: "", verdict: null };

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const cell = (text, look) => el("td", { textContent: text, className: look || "" });
  const card = (...kids) => el("div", { className: "card job-card" }, ...kids);
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });
  const table = (titles, rows) => el("div", { className: "tscroll" }, el("table", {},
    el("thead", {}, el("tr", {}, ...titles.map((x) => el("th", { textContent: x })))), el("tbody", {}, ...rows)));
  const typeName = (type) => (type === "ot" ? t("plan.type_ot") : t("floor.type_" + type));
  const deptName = (id) => (t("acc.dept_" + id) === "acc.dept_" + id ? id : t("acc.dept_" + id));
  const deviceName = (id) => (data.options.devices.find((d) => d.id === id) || {}).name || id;

  function problem(err) {
    const code = String(err.code || err.message || "");
    const said = t("plan.err_" + code);
    const detail = String(err.message || "").split(code)[1] || "";
    return said !== "plan.err_" + code ? said + (detail.trim() ? " · " + detail.trim() : "") : code;
  }
  const fail = (err) => { note = { text: () => problem(err), bad: true }; };

  const num = (ip) => String(ip).split(".").reduce((a, x) => a * 256 + Number(x), 0);

  function take(reply) {
    data = reply.data;
    draft = { networks: data.networks.map((n) => ({ ...n })), ranges: data.ranges.map((r) => ({ ...r })) };
    dirty = false;
    offers = {};
  }

  /** Send the draft; it is only changed here when the server says it is a valid plan. */
  async function change(next) {
    note = null;
    sure = "";
    try {
      if (next.ranges.length || next.networks.length) {
        await global.apiPost("/api/v1/ip/plan/try", { ...next, device_id: (data.options.devices[0] || {}).id || "", ip: "10.0.0.1" });
      }
    } catch (err) {
      if (err.code !== "no_device") { fail(err); draw(); return false; }
    }
    draft = { networks: next.networks, ranges: next.ranges.slice().sort((a, b) => num(a.from) - num(b.from)) };
    dirty = true;
    draw();
    judge();
    return true;
  }

  async function judge() {
    probe.verdict = null;
    if (probe.device && probe.ip) {
      try {
        probe.verdict = (await global.apiPost("/api/v1/ip/plan/try", { ...draft, device_id: probe.device, ip: probe.ip })).data;
      } catch (err) {
        probe.verdict = { ok: false, code: "error", said: problem(err) };
      }
    }
    draw();
  }

  async function save() {
    if (busy) return;
    busy = true;
    note = null;
    draw();
    try {
      take(await global.apiPut("/api/v1/ip/plan", { rev: data.rev, ...draft }));
      note = { text: () => t("plan.saved"), bad: false };
    } catch (err) {
      fail(err);
      if (err.code === "changed_meanwhile") dirty = false;        // opening the page again then shows what the other person saved
    }
    busy = false;
    draw();
  }

  async function load() {
    try {
      take(await global.apiFetch("/api/v1/ip/plan"));
      if (!data.options.devices.some((d) => d.id === probe.device)) {
        const first = data.options.devices[0] || {};
        probe.device = first.id || "";
        probe.ip = first.ip || "";
      }
    } catch (err) {
      fail(err);
    }
    draw();
    if (data) judge();
  }

  function field(label, node) {
    return el("label", {}, el("span", { textContent: label }), node);
  }
  function input(holder, key, props) {
    const node = el("input", { value: holder[key], autocomplete: "off", disabled: !data.can_edit, ...props });
    node.oninput = () => { holder[key] = node.value; };
    return node;
  }
  function select(value, options, onchange, free) {
    const node = el("select", { disabled: !free && !data.can_edit }, ...options.map(([v, text]) => el("option", { value: v, textContent: text })));
    node.value = value;
    node.onchange = () => onchange(node.value);
    return node;
  }

  /** The second press does it. */
  function twice(key, work) {
    if (sure !== key) { sure = key; draw(); return; }
    sure = "";
    work();
  }

  const range_ = (from, to, more) => ({ name: "", from, to, room: "", dept: "", types: [], device: "", mode: "dhcp", manage: "check", action: "notify", reserved: [], ...more });
  const PRESETS = {
    flat: { networks: ["192.168.1"], ranges: [range_("192.168.1.1", "192.168.1.19", { mode: "blocked" }),
      range_("192.168.1.20", "192.168.1.49", { types: ["printer"], mode: "reservation" }), range_("192.168.1.100", "192.168.1.220")] },
    dept: { networks: ["192.168.10", "192.168.30"], ranges: [range_("192.168.10.50", "192.168.10.200", { dept: "accounting" }),
      range_("192.168.30.10", "192.168.30.99", { dept: "production", mode: "static", action: "ticket" })] },
    type: { networks: ["192.168.1"], ranges: [range_("192.168.1.20", "192.168.1.39", { types: ["printer"], mode: "reservation" }),
      range_("192.168.1.40", "192.168.1.59", { types: ["camera"], mode: "static" }), range_("192.168.1.90", "192.168.1.99", { types: ["ot"], mode: "static", action: "ticket" }),
      range_("192.168.1.100", "192.168.1.220", { types: ["pc", "laptop"] })] },
    none: { networks: [], ranges: [] },
  };

  function presetCard() {
    return card(el("b", { textContent: t("plan.presets") }), el("div", { className: "mon-actions" }, ...Object.keys(PRESETS).map((key) => {
      const apply = () => change({
        networks: PRESETS[key].networks.map((base) => ({ name: base + ".0/24", cidr: base + ".0/24", vlan: "", gw: base + ".1" })),
        ranges: PRESETS[key].ranges.map((r) => ({ ...r })),
      });
      return button(t(sure === "p" + key ? "plan.over_sure" : "plan.preset_" + key),
        () => (draft.networks.length ? twice("p" + key, apply) : apply()), key === "none" ? "danger" : "");
    })), sub(t("plan.presets_note")));
  }

  function netCard() {
    const rows = draft.networks.map((n, i) => el("tr", {}, cell(n.name), cell(n.cidr, "mono"), cell(n.vlan || "—"), cell(n.gw || "—", "mono"),
      el("td", {}, ...(data.can_edit ? [button(t(sure === "n" + i ? "plan.del_sure" : "plan.del"), () => twice("n" + i, () => {
        const [base, bits] = n.cidr.split("/");
        const lo = num(base), hi = lo + 2 ** (32 - Number(bits)) - 1;
        change({ networks: draft.networks.filter((x) => x !== n), ranges: draft.ranges.filter((r) => num(r.from) < lo || num(r.from) > hi) });
      }), "danger")] : []))));
    const parts = [el("b", { textContent: t("plan.nets") }), table([t("ip.name"), "CIDR", "VLAN", t("plan.gw"), ""], rows)];
    if (data.can_edit) {
      parts.push(el("div", { className: "plan-form" }, field(t("ip.name"), input(net, "name", { maxLength: 32 })),
        field("CIDR", input(net, "cidr", { placeholder: "192.168.1.0/24", maxLength: 18 })), field("VLAN", input(net, "vlan", { inputMode: "numeric", maxLength: 4 })),
        field(t("plan.gw"), input(net, "gw", { placeholder: "192.168.1.1", maxLength: 15 })),
        button(t("plan.add_net"), async () => {
          if (await change({ networks: [...draft.networks, { ...net }], ranges: draft.ranges })) {
            for (const k of Object.keys(net)) net[k] = "";
            draw();
          }
        })));
    }
    return card(...parts);
  }

  function bars() {
    return draft.networks.map((n) => {
      const [base, bits] = n.cidr.split("/");
      const lo = num(base), size = 2 ** (32 - Number(bits));
      const bar = el("div", { className: "plan-bar" });
      for (const r of draft.ranges) {
        const a = num(r.from), z = num(r.to);
        if (a < lo || a >= lo + size) continue;
        const part = el("span", { className: r.mode === "blocked" ? "blocked" : r.mode === "dhcp" ? "dhcp" : "", title: r.from + "–" + r.to + " " + scope(r).join(", ") });
        part.style.left = ((a - lo) / size) * 100 + "%";
        part.style.width = ((z - a + 1) / size) * 100 + "%";
        bar.append(part);
      }
      return el("div", {}, sub(n.name === n.cidr ? n.cidr : n.name + " " + n.cidr), bar);
    });
  }

  const scope = (r) => [r.device && t("plan.s_device") + " " + deviceName(r.device), r.types.length && t("ip.type") + " " + r.types.map(typeName).join(", "),
    r.room && t("ip.room") + " " + r.room, r.dept && t("plan.s_dept") + " " + deptName(r.dept)].filter(Boolean);

  async function suggest(r) {
    note = null;
    try {
      offers[r.id] = (await global.apiPost("/api/v1/ip/plan/suggest", { id: r.id, rev: data.rev })).data;
    } catch (err) {
      fail(err);
    }
    draw();
  }

  function rangeCard() {
    const rows = draft.ranges.map((r, i) => {
      const where = el("td", { className: "mono" }, el("div", { textContent: r.from + " – " + r.to }));
      if (r.name) where.append(sub(r.name));
      if (r.reserved.length) where.append(sub(t("plan.reserved") + " " + r.reserved.join(", ")));
      const check = r.mode === "blocked" ? t("plan.a_notify") : r.manage === "self" ? t("plan.self_short") : t("plan.a_" + r.action);
      const use = el("td", {}, el("div", { textContent: r.size ? r.used + " / " + r.size : "—" }));
      if (offers[r.id]) use.append(sub(offers[r.id].ip + " · " + t(offers[r.id].checked ? "asset.silent" : "asset.not_asked")));
      const acts = el("td", {});
      if (!dirty && r.mode !== "blocked" && r.mode !== "dhcp") acts.append(button(t("asset.suggest"), () => suggest(r)));
      if (data.can_edit) {
        acts.append(button(t(sure === "r" + i ? "plan.del_sure" : "plan.del"),
          () => twice("r" + i, () => change({ networks: draft.networks, ranges: draft.ranges.filter((x) => x !== r) })), "danger"));
      }
      return el("tr", {}, where, cell(scope(r).join(" · ") || (r.mode === "blocked" ? "—" : t("plan.everyone"))),
        cell(t("plan.m_" + (r.mode || "unsaid"))), cell(check), use, acts);
    });
    const parts = [el("b", { textContent: t("plan.ranges") }), ...bars(), sub(t("plan.bar_note")),
      table([t("plan.range"), t("plan.for"), t("ip.how_given"), t("plan.if_wrong"), t("plan.use"), ""], rows)];
    if (!draft.ranges.length) parts.push(sub(t("plan.no_ranges")));
    if (data.can_edit) parts.push(rangeForm());
    return card(...parts);
  }

  function rangeForm() {
    const any = [["", t("plan.any")]];
    const o = data.options;
    const choose = (key, options) => select(range[key], options, (v) => { range[key] = v; });
    return el("div", { className: "plan-form" },
      field(t("plan.from"), input(range, "from", { placeholder: "192.168.1.20", maxLength: 15 })),
      field(t("plan.to"), input(range, "to", { placeholder: "192.168.1.49", maxLength: 15 })),
      field(t("ip.room"), choose("room", any.concat(o.rooms.map((x) => [x, x])))),
      field(t("plan.s_dept"), choose("dept", any.concat(o.depts.map((x) => [x, deptName(x)])))),
      field(t("ip.type"), choose("type", any.concat(o.types.map((x) => [x, typeName(x)])))),
      field(t("plan.s_device"), choose("device", any.concat(o.devices.map((d) => [d.id, d.name])))),
      field(t("ip.how_given"), choose("mode", ["dhcp", "static", "reservation", "blocked"].map((m) => [m, t("plan.m_" + m)]))),
      field(t("plan.manage"), choose("manage", [["check", t("plan.check")], ["self", t("plan.self")]])),
      field(t("plan.if_wrong"), choose("action", [["notify", t("plan.a_notify")], ["ticket", t("plan.a_ticket")]])),
      field(t("plan.reserved"), input(range, "reserved", { maxLength: 2000, placeholder: "192.168.1.21, 192.168.1.22" })),
      button(t("plan.add_range"), async () => {
        const { type, reserved, ...rest } = range;
        const row = { name: "", ...rest, types: type ? [type] : [], reserved: reserved.split(/[\s,]+/).filter(Boolean) };
        if (await change({ networks: draft.networks, ranges: [...draft.ranges, row] })) {
          range = blank();
          draw();
        }
      }, "primary"));
  }

  function verdictLines(v) {
    const r = v.range;
    const span = r ? r.from + "–" + r.to : "";
    const then = () => t(v.action === "ticket" ? "plan.will_ticket" : "plan.will_notify");
    const lines = {
      no_plan: [t("plan.v_no_plan")], outside_network: [t("plan.v_outside")], no_rule: [t("plan.v_no_rule")],
      blocked: [t("plan.v_blocked"), span], reserved: [t("plan.v_reserved"), span],
      other_scope: r && [t("plan.v_other") + " " + scope(r).join(", "), then()],
      self: r && [t("plan.v_self"), t("plan.v_still_dup")],
      in_range: r && [t("plan.v_in") + " " + span, scope(r).join(", ")],
      wrong_range: v.expected && [t("plan.v_wrong") + " " + v.expected.join(", "), scope(r).join(", "),
        r.mode === "dhcp" ? t("plan.v_dhcp") : t("plan.v_suggest") + " " + (v.suggest || "—"), then()],
      error: [v.said],
    }[v.code] || [v.code];
    if (v.shared_with && v.shared_with.length) lines.push(t("plan.v_shared") + " " + v.shared_with.join(", "));
    return lines;
  }

  function tryCard() {
    const box = el("input", { value: probe.ip, maxLength: 15, autocomplete: "off" });
    box.onchange = () => { probe.ip = box.value.trim(); judge(); };
    const parts = [el("b", { textContent: t("plan.try") }), el("div", { className: "plan-form" },
      field(t("plan.s_device"), select(probe.device, data.options.devices.map((d) => [d.id, d.name]), (v) => {
        probe.device = v;
        probe.ip = (data.options.devices.find((d) => d.id === v) || {}).ip || "";
        judge();
      }, true)), field(t("plan.ip_used"), box))];
    if (probe.verdict) {
      parts.push(el("div", { className: "fe-msg " + (probe.verdict.ok ? "ok" : "bad"), role: "status" },
        ...verdictLines(probe.verdict).map((line) => el("div", { textContent: line }))));
    }
    parts.push(sub(t("plan.order")), sub(t("plan.who")));
    return card(...parts);
  }

  function draw() {
    const node = $("ipPlanCards");
    if (!node) return;
    const parts = [card(el("b", { textContent: t("plan.no_alerts") }))];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) {
      if (data.moved_in) parts.push(el("div", { className: "fe-msg ok", textContent: t("plan.moved_in") }));
      if (!data.can_edit) parts.push(sub(t("plan.view_only")));
      if (data.can_edit) parts.push(presetCard());
      parts.push(netCard(), rangeCard());
      if (data.can_edit) {
        const keep = button(t("plan.save"), save, "primary");
        keep.disabled = busy || !(dirty || data.moved_in);
        parts.push(el("div", { className: "mon-actions" }, keep, sub(dirty ? t("plan.unsaved") : "")));
      }
      if (data.alerts) parts.push(alertCard());
      parts.push(tryCard());
    }
    node.replaceChildren(...parts);
  }

  async function switchAlerts(on) {
    if (busy) return;
    busy = true;
    note = null;
    try {
      const reply = await global.apiPut("/api/v1/ip/plan/alerts", { on });
      if (dirty) data = { ...data, alerts: reply.data.alerts };      // keep what is being edited
      else take(reply);
    } catch (err) {
      fail(err);
    }
    busy = false;
    draw();
  }

  function alertCard() {
    const a = data.alerts;
    const parts = [el("h3", { textContent: t("plan.alerts") }),
      el("p", { textContent: t(a.on ? "plan.alerts_on" : "plan.alerts_off") }),
      sub(t("plan.alerts_how"))];
    if (!a.channel) parts.push(el("div", { className: "fe-msg bad", textContent: t("plan.alerts_no_channel") }));
    parts.push(sub(t("plan.alerts_now") + " " + a.problems.length));
    parts.push(...a.problems.slice(0, 100).map((p) => el("div", {
      textContent: [t("asset.p_" + p.code), p.ip, p.name, p.range, p.ticket ? t("plan.alerts_ticket") : ""].filter(Boolean).join(" · "),
    })));
    if (a.problems.length > 100) parts.push(sub("+" + (a.problems.length - 100)));
    if (a.can_switch) {
      const flip = a.on
        ? button(t("plan.alerts_stop"), () => switchAlerts(false))
        : button(t(sure === "alerts" ? "plan.alerts_sure" : "plan.alerts_start"), () => twice("alerts", () => switchAlerts(true)), "primary");
      flip.disabled = busy || (!a.on && !data.networks.length);
      parts.push(el("div", { className: "mon-actions" }, flip));
    } else parts.push(sub(t("plan.alerts_owner")));
    return card(...parts);
  }

  function show() {
    note = null;
    sure = "";
    if (dirty && data) { draw(); return; }        // keep what is being edited
    draw();
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.ipPlanViews = { show };
})(window);
