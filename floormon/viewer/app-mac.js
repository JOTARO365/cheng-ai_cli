/**
 * app-mac.js — IP and MAC of a device on the floor plan (T-90).
 *
 * Pointing at a marker (mouse, touch or Tab) shows a small card; choosing it opens a panel under the plan with the actions.
 * Actions are not in the card, so that a passing mouse cannot press them.  The server decides who may confirm or clear a MAC
 * (the owner, or an IT account the owner granted); the panel only offers what the server says is allowed.
 * Nothing shows for someone the server refuses (not IT).  Security (D19): textContent / DOM APIs only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const FRESH_MS = 15000;
  const HIDE_MS = 250;           // time to move the mouse from the marker into the card
  const ARM_MS = 6000;

  let data = null;               // {rows: Map(id -> device row), macs: {id: {...}}, canManage}
  let loadedAt = 0;
  let loading = null;
  let card = null;
  let hideTimer = null;
  let armTimer = null;
  let wanted = "";               // the marker the pointer is on now
  let picked = "";
  let armed = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }

  function when(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return "";
    const lang = typeof global.getLang === "function" && global.getLang() === "en" ? "en-GB" : "th-TH";
    return date.toLocaleString(lang, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  }

  async function load(force) {
    if (!force && data && Date.now() - loadedAt < FRESH_MS) return data;
    if (loading) return loading;
    loading = (async () => {
      try {
        const [devices, macs] = await Promise.all([global.apiFetch("/api/v1/devices"), global.apiFetch("/api/v1/devices/macs")]);
        data = {
          rows: new Map(devices.data.devices.map((d) => [d.id, d])),
          macs: macs.data.devices, canManage: Boolean(macs.data.can_manage),
        };
        loadedAt = Date.now();
      } catch (err) {
        data = null;               // not signed in as IT, or the server is away: no card
      }
      loading = null;
      return data;
    })();
    return loading;
  }

  function status(entry) {
    if (!entry || !entry.mac) return "none";
    if (entry.state === "ip_conflict") return "review";
    return entry.confirmed ? "confirmed" : "learned";
  }

  function facts(id) {
    const device = data.rows.get(id);
    const entry = data.macs[id] || { mac: "" };
    const kind = status(entry);
    const line = (label, value) => el("div", { className: "mac-line" },
      el("span", { textContent: label }), el("b", { textContent: value || "—" }));
    const parts = [
      el("div", { className: "mac-name", textContent: (device && device.name) || id }),
      line("IP", device && device.ip),
      line("MAC", entry.mac),
      el("span", { className: "mac-tag " + kind, textContent: t("mac.state_" + kind) }),
    ];
    if (entry.learned) parts.push(el("div", { className: "sub", textContent: t("mac.learned") + " " + when(entry.learned) }));
    if (entry.confirmed) parts.push(el("div", { className: "sub", textContent: t("mac.confirmed_by") + " " + entry.confirmed_by + " · " + when(entry.confirmed) }));
    if (!entry.mac) parts.push(el("div", { className: "sub", textContent: t("mac.none_why") }));
    return { parts, device, entry, kind };
  }

  function copyButton(label, value) {
    const button = el("button", { className: "btn", type: "button", textContent: label });
    button.onclick = async () => {
      try { await global.navigator.clipboard.writeText(value); button.textContent = t("mac.copied"); }
      catch (err) { button.textContent = value; }
    };
    return button;
  }

  // ── the card ──────────────────────────────────────────────────────────────

  function hide() { clearTimeout(hideTimer); wanted = ""; if (card) card.hidden = true; }
  function hideSoon() { clearTimeout(hideTimer); hideTimer = setTimeout(hide, HIDE_MS); }
  const stay = () => clearTimeout(hideTimer);

  async function show(id, marker) {
    stay();
    if (wanted === id && card && !card.hidden) return;
    wanted = id;
    const at = marker.getBoundingClientRect();          // before waiting: the plan may be drawn again meanwhile
    if (!await load(false) || wanted !== id || !data.rows.has(id)) return;
    const host = $("plan").parentElement;
    if (!card) {
      card = el("div", { className: "mac-card" });
      card.setAttribute("role", "tooltip");
      card.addEventListener("pointerenter", stay);
      card.addEventListener("pointerleave", hideSoon);
      card.addEventListener("focusin", stay);
      card.addEventListener("focusout", hideSoon);
    }
    if (card.parentElement !== host) host.append(card);
    const { parts, device, entry } = facts(id);
    const actions = el("div", { className: "mon-actions" });
    if (device.ip) actions.append(copyButton(t("mac.copy_ip"), device.ip));
    if (entry.mac) actions.append(copyButton(t("mac.copy_mac"), entry.mac));
    card.replaceChildren(...parts, actions);
    card.hidden = false;
    const box = host.getBoundingClientRect();
    const left = Math.max(0, Math.min(at.left - box.left, host.clientWidth - card.offsetWidth));
    let top = at.bottom - box.top + 4;
    if (top + card.offsetHeight > host.clientHeight) top = Math.max(0, at.top - box.top - card.offsetHeight - 4);
    card.style.left = left + "px";
    card.style.top = top + "px";
  }

  // ── the panel with the actions ────────────────────────────────────────────

  function disarm() { clearTimeout(armTimer); armed = false; }

  async function send(action, id, mac) {
    try {
      await global.apiPost("/api/v1/devices/" + encodeURIComponent(id) + "/mac/" + action, { mac });
    } catch (err) {
      await load(true);
      panel(t("msg.error_prefix") + err.message);
      return;
    }
    await load(true);
    panel(t(action === "clear" ? "mac.cleared" : "mac.saved"));
  }

  function panel(message) {
    const node = $("macPanel");
    if (!node) return;
    if (!picked || !data || !data.rows.has(picked)) { node.hidden = true; node.replaceChildren(); return; }
    const id = picked;
    const { parts, entry, kind } = facts(id);
    const actions = el("div", { className: "mon-actions" });
    if (entry.mac) {
      if (kind !== "review") {          // while another MAC answers, "confirm" would confirm the old card: only clear is offered
        const confirm = el("button", { className: "btn", type: "button", textContent: t("mac.confirm"), disabled: !data.canManage || kind === "confirmed" });
        confirm.onclick = () => { disarm(); send("confirm", id, entry.mac); };
        actions.append(confirm);
      }
      const clear = el("button", { className: "btn danger", type: "button", textContent: t(armed ? "mac.clear_again" : "mac.clear"), disabled: !data.canManage });
      clear.onclick = () => {
        if (armed) { disarm(); send("clear", id, entry.mac); return; }
        armed = true;
        armTimer = setTimeout(() => { armed = false; panel(); }, ARM_MS);
        panel();
      };
      actions.append(clear);
    }
    const close = el("button", { className: "btn", type: "button", textContent: t("mac.close") });
    close.onclick = () => { disarm(); picked = ""; panel(); };
    actions.append(close);
    const notes = [];
    if (armed) notes.push(el("div", { className: "fe-msg bad", textContent: t("mac.clear_warn") }));
    else if (kind === "review") notes.push(el("div", { className: "fe-msg bad", textContent: t("mac.review_help") }));
    if (entry.mac && !data.canManage) notes.push(el("div", { className: "sub", textContent: t("mac.no_right") }));
    if (message) notes.push(el("div", { className: "sub", textContent: message }));
    node.replaceChildren(...parts, ...notes, actions);
    node.setAttribute("role", "region");
    node.setAttribute("aria-label", t("mac.panel"));
    node.hidden = false;
  }

  async function pick(id) {
    disarm();
    picked = id;
    await load(true);
    panel();
  }

  // ── wiring: the plan is drawn again and again, so one listener on it ──────

  function start() {
    const plan = $("plan");
    if (!plan) return;
    const marker = (event) => (event.target && event.target.closest ? event.target.closest("[data-device]") : null);
    const over = (event) => {
      const node = marker(event);
      if (node) show(node.getAttribute("data-device"), node);
      else hideSoon();
    };
    plan.addEventListener("pointerover", over);
    plan.addEventListener("focusin", over);
    plan.addEventListener("pointerleave", hideSoon);
    plan.addEventListener("focusout", hideSoon);
    plan.addEventListener("click", (event) => { const node = marker(event); if (node) pick(node.getAttribute("data-device")); });
    plan.addEventListener("keydown", (event) => {
      const node = marker(event);
      if (node && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); pick(node.getAttribute("data-device")); }
    });
    doc.addEventListener("keydown", (event) => { if (event.key === "Escape") hide(); });
  }

  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", start);
  else start();
})(typeof window !== "undefined" ? window : globalThis);
