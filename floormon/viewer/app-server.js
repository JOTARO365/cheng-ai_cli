/**
 * app-server.js — the "Server" page: opening the staff page on the local
 * network, choosing which parts staff may use, and what is still to be done on
 * the router, the firewall and the staff devices.
 *
 * Security (D19): textContent / DOM APIs only.  The server checks every change;
 * opening the door needs a recent sign-in.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const PARTS = ["report", "mine", "answers", "news", "guides", "tech", "files"];

  let state = null;
  let typed = null;            // what is in the form: {address, port, parts}
  let note = null;             // {key, bad}
  let busy = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const warn = (text) => el("div", { className: "mon-warn", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });
  const card = (title, ...kids) => el("div", { className: "card job-card" }, el("b", { textContent: title }), ...kids);

  function word(code) {
    for (const key of ["srv.err_" + code, "work.err_" + code]) {
      if (t(key) !== key) return t(key);
    }
    return code;
  }

  async function copy(field) {
    field.select();
    try {
      await global.navigator.clipboard.writeText(field.value);
      note = { key: "srv.copied", bad: false };
    } catch (e) {
      note = { key: "acc.invite_copy_by_hand", bad: true };
    }
    draw();
  }

  function copyable(value, label, rows) {
    const field = rows ? el("textarea", { readOnly: true, rows, value, spellcheck: false })
      : el("input", { readOnly: true, value, spellcheck: false });
    field.setAttribute("aria-label", label);
    return el("div", { className: "srv-copy" }, field, button(t("srv.copy"), () => copy(field)));
  }

  async function change(enabled) {
    if (busy) return;
    busy = true;
    note = null;
    draw();
    try {
      ({ data: state } = await global.apiPost("/api/v1/server/lan",
        { enabled, address: typed.address, port: Number(typed.port), parts: typed.parts },
        { timeoutMs: 30000 }));
      typed = null;
      note = { key: enabled ? "srv.saved_on" : "srv.saved_off", bad: false };
    } catch (err) {
      note = { key: String(err.code || err.message), bad: true, error: true };
    }
    busy = false;
    draw();
  }

  function settings() {
    const may = state.can_change && !busy;
    const address = el("select", { disabled: !may }, ...state.addresses.map((a, i) =>
      el("option", { value: a, textContent: a + (i === 0 ? " · " + t("srv.recommended") : "") })));
    if (!state.addresses.includes(typed.address) && typed.address) {
      address.append(el("option", { value: typed.address, textContent: typed.address }));
    }
    address.value = typed.address;
    address.onchange = () => { typed.address = address.value; };
    const port = el("input", { type: "number", min: 1024, max: 65535, value: String(typed.port), disabled: !may });
    port.oninput = () => { typed.port = port.value; };
    const parts = PARTS.map((name) => {
      const check = el("input", { type: "checkbox", checked: typed.parts[name],
        disabled: !may || (name === "answers" && !typed.parts.mine) });
      check.onchange = () => { typed.parts[name] = check.checked; draw(); };
      return el("label", { className: "wk-check" }, check, el("span", { textContent: t("srv.part_" + name) }));
    });
    const actions = el("div", { className: "mon-actions" });
    const save = button(t(busy ? "srv.working" : state.running ? "srv.save" : "srv.turn_on"),
      () => change(true), "primary");
    save.disabled = !may || !typed.address;
    actions.append(save);
    if (state.running || state.enabled) {
      const off = button(t("srv.turn_off"), () => change(false), "danger");
      off.disabled = !may;
      actions.append(off);
    }
    return card(t("srv.settings"),
      el("div", { className: "srv-fields" },
        el("label", { className: "tri-part" }, el("span", { textContent: t("srv.address") }), address),
        el("label", { className: "tri-part" }, el("span", { textContent: t("srv.port") }), port)),
      el("b", { textContent: t("srv.parts") }), ...parts, sub(t("srv.parts_note")),
      ...(state.can_change ? [] : [warn(t("srv.err_not_an_approver"))]),
      ...(state.running ? [sub(t("srv.off_note"))] : []), actions);
  }

  function steps() {
    const command = 'New-NetFirewallRule -DisplayName "VISSANIX staff" -Direction Inbound -Protocol TCP -LocalPort '
      + state.port + " -Profile Private -Action Allow";
    const download = el("a", { className: "btn", href: "/api/v1/server/lan/certificate",
      textContent: t("srv.download_ca") });
    download.setAttribute("download", "vissanix-ca.crt");
    const parts = [
      el("div", { className: "srv-step" }, el("b", { textContent: t("srv.step_ip") }), sub(t("srv.step_ip_how"))),
      el("div", { className: "srv-step" }, el("b", { textContent: t("srv.step_firewall") }),
        sub(t("srv.step_firewall_how")), copyable(command, t("srv.step_firewall"), 3)),
      el("div", { className: "srv-step" }, el("b", { textContent: t("srv.step_ca") }), sub(t("srv.step_ca_how")),
        ...(state.fingerprint ? [el("div", { className: "mon-actions" }, download),
          sub(t("srv.fingerprint")), el("div", { className: "mono srv-print", textContent: state.fingerprint })]
          : [sub(t("srv.ca_later"))])),
      el("div", { className: "srv-step" }, el("b", { textContent: t("srv.step_invite") }), sub(t("srv.step_invite_how")),
        el("div", { className: "mon-actions" }, button(t("nav.users"), () => {
          const tab = doc.querySelector('aside a[data-view="v-users"]');
          if (tab) tab.click();
        })))];
    if (state.agent_kit) parts.push(el("div", { className: "srv-step" }, el("b", { textContent: t("srv.agent_kit") }),
      el("div", { className: "mono srv-print", textContent: state.agent_kit })));
    return card(t("srv.to_do"), ...parts);
  }

  function draw() {
    const node = $("srvBody");
    if (!node) return;
    const parts = [];
    if (note) {
      parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status",
        textContent: note.error ? word(note.key) : t(note.key) }));
    }
    if (state && !state.available) {
      parts.push(warn(t("srv.unavailable")));
    } else if (state) {
      if (!typed) typed = { address: state.address, port: state.port, parts: { ...state.parts } };
      const status = card(t("srv.staff_page"),
        el("div", { className: "mon-actions" },
          pill(t(state.running ? "srv.on" : "srv.off"), state.running ? "ok" : "off")));
      if (state.error) status.append(warn(word(state.error)));
      if (state.running) status.append(sub(t("srv.send_this")), copyable(state.url, t("srv.staff_page")));
      if (state.from_command) status.append(sub(t("srv.from_command")));
      parts.push(status, settings(), steps());
    }
    node.replaceChildren(...parts);
  }

  /** Opening the page afresh forgets what was typed and not saved. */
  async function show() {
    if (!$("srvBody")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    typed = null;
    note = null;
    try {
      ({ data: state } = await global.apiFetch("/api/v1/server/lan"));
    } catch (err) {
      state = null;
      note = { key: String(err.code || err.message), bad: true, error: true };
    }
    draw();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.serverView = { show };
})(window);
