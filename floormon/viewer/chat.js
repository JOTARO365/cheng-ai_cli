/**
 * chat.js — team chat drawer (T-09): browser <-> WebSocket-IRC gateway, protocol v1.
 *
 * Frames (tests/fixtures/golden/protocol_v1.json):
 *   C->S  chat_send{channel, text}
 *   S->C  chat_ready{nick, name, channels}, chat_msg{channel, nick, name, text, ts},
 *         error{code, msg}
 * A message counts as sent only when the gateway echoes it back; until then the
 * text stays in the box.  Nothing is stored: only messages since the page opened.
 *
 * Two parts: createChatModel() (pure state, used by the tests) and the DOM and
 * socket wiring, which runs only when the drawer exists in the page.
 * Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const VERSION = 1;
  const MAX_PER_CHANNEL = 200;
  const BOT_NICK = "cheng-bot";               // gateway default (FM_IRC_NICK)
  // Bot sentences are localised on the server; "closed" starts with one of these.
  // The first is the Thai word for "closed" (escaped: no raw Thai in app scripts).
  const CLOSED_PREFIXES = ["\u0e1b\u0e34\u0e14\u0e41\u0e25\u0e49\u0e27", "Closed"];
  const HINT_CODES = ["approval_on_ui", "forbidden", "rate_limited", "bad_message"];

  /** "[INCIDENT <id>] text" posted to #alerts, or null. */
  function parseIncident(message) {
    if (message.channel !== "#alerts") return null;
    const match = /^\[INCIDENT ([0-9A-Za-z-]+)\] (.*)$/s.exec(message.text);
    if (!match) return null;
    return {
      id: match[1],
      text: match[2],
      closed: CLOSED_PREFIXES.some((p) => match[2].startsWith(p)),
    };
  }

  function createChatModel() {
    const s = {
      link: "wait",            // wait | on | down | version
      nick: "", name: "", channels: [], current: "#alerts",
      messages: {}, unread: {}, drafts: {}, open: false,
      pending: null,           // {channel, text} awaiting the echo
      hint: "",                // error code or "unconfirmed"
      seq: 0, wasReady: false,
      names: Object.create(null),   // nick -> verified display name
    };

    const channel = (name) => s.channels.find((c) => c.name === name) || null;
    const seen = () => { if (s.open && s.link === "on") s.unread[s.current] = 0; };

    function push(name, entry) {
      const list = s.messages[name] || (s.messages[name] = []);
      entry.seq = ++s.seq;
      list.push(entry);
      if (list.length > MAX_PER_CHANNEL) list.shift();
    }

    function ready(frame) {
      s.link = "on";
      s.nick = String(frame.nick || "");
      s.name = String(frame.name || "");
      if (s.name) s.names[s.nick] = s.name;
      s.channels = (Array.isArray(frame.channels) ? frame.channels : [])
        .filter((c) => c && typeof c.name === "string")
        .map((c) => ({ name: c.name, write: c.write === true }));
      if (!channel(s.current) && s.channels.length) s.current = s.channels[0].name;
      // After a drop, say that messages sent meanwhile are missing.
      if (s.wasReady) for (const c of s.channels) push(c.name, { gap: true });
      s.wasReady = true;
      s.hint = "";
      seen();
    }

    function message(frame) {
      const name = frame.channel;
      if (!channel(name) || typeof frame.text !== "string") return;
      const nick = String(frame.nick || "");
      const own = nick === s.nick;
      const sender = typeof frame.name === "string" ? frame.name : "";
      if (sender) s.names[nick] = sender;
      // The bot quotes web users by nick; show their names there too.
      const text = nick !== BOT_NICK ? frame.text
        : frame.text.replace(/\bw-[0-9A-Za-z-]+/g, (n) => s.names[n] || n);
      push(name, {
        channel: name, nick, own, text,
        name: sender,
        ts: String(frame.ts || ""),
      });
      if (own && s.pending && s.pending.channel === name) {
        if ((s.drafts[name] || "").trim() === s.pending.text) s.drafts[name] = "";
        s.pending = null;
        s.hint = "";
      }
      if (!own && !(s.open && s.current === name)) s.unread[name] = (s.unread[name] || 0) + 1;
    }

    function receive(frame) {
      if (!frame || typeof frame !== "object") return;
      if (frame.v !== VERSION) { s.link = "version"; s.pending = null; return; }
      if (frame.kind === "chat_ready") ready(frame);
      else if (frame.kind === "chat_msg") message(frame);
      else if (frame.kind === "error") {
        if (frame.code === "version_mismatch") s.link = "version";
        else if (frame.code === "irc_unavailable") s.link = "down";
        else if (HINT_CODES.includes(frame.code)) { s.hint = frame.code; s.pending = null; }
      }
    }

    function closed() {
      if (s.link !== "version") s.link = "down";
      if (s.pending) { s.pending = null; s.hint = "unconfirmed"; }
    }

    /** The frame to send for the current channel's draft, or null. */
    function send() {
      const target = channel(s.current);
      const text = (s.drafts[s.current] || "").trim();
      if (s.link !== "on" || !target || !target.write || s.pending || !text) return null;
      s.pending = { channel: s.current, text };
      s.hint = "";
      return { v: VERSION, kind: "chat_send", channel: s.current, text };
    }

    function unconfirmed(pending) {
      if (s.pending === pending) { s.pending = null; s.hint = "unconfirmed"; }
    }

    return {
      state: s, receive, closed, send, unconfirmed, channel,
      select(name) { if (channel(name)) { s.current = name; s.hint = ""; seen(); } },
      setOpen(open) { s.open = !!open; seen(); },
      connecting() { if (s.link !== "version") s.link = "wait"; },
      totalUnread: () => s.channels.reduce((n, c) => n + (s.unread[c.name] || 0), 0),
    };
  }

  global.vissanicChat = { createChatModel, parseIncident };

  // ---------------------------------------------------------------------------
  // DOM and socket
  // ---------------------------------------------------------------------------

  const doc = global.document;
  if (!doc || !doc.getElementById("chatDrawer")) return;

  const RETRY_MS = [3000, 6000, 12000, 24000, 48000, 60000];
  const ECHO_TIMEOUT_MS = 10000;
  const DEFAULT_PORT = 8766;

  const model = createChatModel();
  const s = model.state;
  let socket = null;
  let retryTimer = null;
  let echoTimer = null;
  let attempt = 0;
  let port = DEFAULT_PORT;
  let shown = { channel: "", lang: "" };

  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const lang = () => (typeof global.getLang === "function" ? global.getLang() : "th");
  const el = (tag, cls, text) => {
    const node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  function time(ts) {
    const date = new Date(ts);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleTimeString(lang() === "en" ? "en-GB" : "th-TH",
      { hour: "2-digit", minute: "2-digit" });
  }

  const DESCRIPTIONS = { "#alerts": "tchat.desc_alerts", "#it-help": "tchat.desc_help",
                         "#it-ops": "tchat.desc_ops" };
  const describe = (name) => (DESCRIPTIONS[name] ? t(DESCRIPTIONS[name]) : "");

  function senderLabel(m) {
    if (m.name) return m.name;
    if (m.nick === BOT_NICK) return t("tchat.bot_name");
    // No verified name: show the IRC nick and say that it is only a nick.
    return m.own ? m.nick : m.nick + " · IRC";
  }

  function messageNode(m) {
    if (m.gap) return el("div", "tc-since", t("tchat.gap"));
    const incident = parseIncident(m);
    if (incident) {
      const card = el("div", "tc-inc" + (incident.closed ? " closed" : ""));
      const head = el("div", "w");
      head.append(
        el("span", "pill " + (incident.closed ? "ok" : "down"),
           t(incident.closed ? "tchat.inc_closed" : "tchat.inc_label")),
        el("span", "", "INCIDENT " + incident.id.slice(0, 8)),
        el("span", "", time(m.ts)));
      const go = el("button", "btn", t("tchat.view_incident"));
      go.type = "button";
      go.addEventListener("click", showIncidents);
      card.append(head, el("div", "", incident.text), go);
      return card;
    }
    const box = el("div", "tc-msg" + (m.own ? " me" : m.nick === BOT_NICK ? " bot" : ""));
    const head = el("div", "w");
    const who = el("span", "", senderLabel(m));
    who.title = m.nick;
    head.append(who, el("span", "", time(m.ts)));
    box.append(head, el("div", "", m.text));
    return box;
  }

  function renderChannels() {
    const nav = $("chatChannels");
    const focused = nav.contains(doc.activeElement) ? doc.activeElement.dataset.channel : "";
    nav.replaceChildren(...s.channels.map((c) => {
      const button = el("button", "tc-chan" + (c.name === s.current ? " on" : ""));
      button.type = "button";
      button.dataset.channel = c.name;
      button.setAttribute("aria-pressed", String(c.name === s.current));
      button.append(el("span", "nm", c.name));
      if (s.unread[c.name]) button.append(el("span", "un", String(s.unread[c.name])));
      button.addEventListener("click", () => { model.select(c.name); render(); });
      return button;
    }));
    nav.hidden = !s.channels.length;
    // Rebuilding must not throw a keyboard user off the channel they were on.
    for (const button of nav.children) {
      if (button.dataset.channel === focused) button.focus();
    }
  }

  /** Append new messages only, so a screen reader announces each one once. */
  function renderList() {
    const list = $("chatList");
    const items = s.messages[s.current] || [];
    const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
    const rebuild = shown.channel !== s.current || shown.lang !== lang();
    if (rebuild) {
      list.replaceChildren(el("div", "tc-since", t("tchat.since")));
      shown = { channel: s.current, lang: lang() };
    }
    const first = items.length ? items[0].seq : 0;
    for (const node of [...list.children]) {
      if (node.dataset.seq && Number(node.dataset.seq) < first) node.remove();
    }
    const last = list.lastElementChild;
    const lastSeq = last && last.dataset.seq ? Number(last.dataset.seq) : 0;
    let added = false;
    for (const item of items) {
      if (item.seq <= lastSeq) continue;
      const node = messageNode(item);
      node.dataset.seq = String(item.seq);
      list.append(node);
      added = true;
    }
    if (rebuild || (added && atBottom)) list.scrollTop = list.scrollHeight;
  }

  function render() {
    const total = model.totalUnread();
    const badge = $("chatBadge");
    badge.textContent = total > 99 ? "99+" : String(total);
    badge.hidden = !total;
    if (!s.open) return;

    renderChannels();
    const current = model.channel(s.current);
    $("chatTitle").textContent = current ? current.name : "";
    $("chatDesc").textContent = current ? describe(current.name) : "";
    const pill = $("chatState");
    const look = { on: "ok", wait: "warn", down: "down", version: "down" }[s.link];
    pill.className = "pill st " + look;
    pill.textContent = t("tchat.state_" + s.link);
    const banner = $("chatBanner");
    banner.hidden = s.link === "on";
    banner.classList.toggle("wait", s.link === "wait");
    $("chatBannerText").textContent = t("tchat.banner_" + (s.link === "on" ? "wait" : s.link));
    $("chatRetry").hidden = s.link !== "down";

    renderList();

    const writable = !!current && current.write;
    $("chatReadonly").hidden = !current || writable;
    $("chatForm").hidden = !writable;
    const input = $("chatText");
    input.disabled = s.link !== "on";
    input.readOnly = !!s.pending;
    $("chatSubmit").disabled = s.link !== "on" || !!s.pending;
    const draft = s.drafts[s.current] || "";
    if (input.value !== draft) input.value = draft;
    input.placeholder = t(s.link === "on" ? "tchat.placeholder" : "tchat.placeholder_off");
    const hint = $("chatHint");
    hint.textContent = s.hint ? t("tchat.err_" + s.hint) : "";
    hint.hidden = !s.hint || !writable;
  }

  function connect() {
    clearTimeout(retryTimer);
    if (socket || s.link === "version") return;
    model.connecting();
    render();
    const scheme = global.location.protocol === "https:" ? "wss" : "ws";
    let ws;
    try {
      ws = new global.WebSocket(`${scheme}://${global.location.hostname}:${port}/`);
    } catch (_) {
      model.closed(); render(); scheduleRetry();
      return;
    }
    socket = ws;
    ws.addEventListener("message", (event) => {
      if (socket !== ws) return;
      let frame;
      try { frame = JSON.parse(event.data); } catch (_) { return; }
      model.receive(frame);
      if (s.link === "on") attempt = 0;
      if (!s.pending) clearTimeout(echoTimer);
      render();
      if (s.link === "version") ws.close();
    });
    ws.addEventListener("close", () => {
      if (socket !== ws) return;
      socket = null;
      clearTimeout(echoTimer);
      model.closed();
      render();
      scheduleRetry();
    });
  }

  function scheduleRetry() {
    if (s.link === "version") return;
    clearTimeout(retryTimer);
    retryTimer = setTimeout(connect, RETRY_MS[Math.min(attempt, RETRY_MS.length - 1)]);
    attempt += 1;
  }

  function submit(event) {
    event.preventDefault();
    if (!socket) return;
    const frame = model.send();
    if (!frame) return;
    socket.send(JSON.stringify(frame));
    const pending = s.pending;
    echoTimer = setTimeout(() => { model.unconfirmed(pending); render(); }, ECHO_TIMEOUT_MS);
    render();
  }

  function setOpen(open) {
    model.setOpen(open);
    $("chatDrawer").hidden = !open;
    $("chatBtn").setAttribute("aria-expanded", String(open));
    const work = doc.querySelector(".work");
    if (work) work.classList.toggle("with-chat", open);
    shown = { channel: "", lang: "" };
    render();
    // The leader lines follow the cards, which move when the drawer takes room.
    global.dispatchEvent(new global.Event("resize"));
    if (open) {
      const input = $("chatText");
      if (!input.disabled && !$("chatForm").hidden) input.focus();
      else $("chatClose").focus();
    } else {
      $("chatBtn").focus();
    }
  }

  function showIncidents() {
    const tab = doc.querySelector('.feat[data-view="v-inc"]');
    if (tab) tab.click();
    // On a narrow screen the drawer covers the page it points to.
    if (global.matchMedia && global.matchMedia("(max-width: 1099px)").matches) setOpen(false);
  }

  async function start() {
    $("chatBtn").addEventListener("click", () => setOpen(!s.open));
    $("chatClose").addEventListener("click", () => setOpen(false));
    $("chatRetry").addEventListener("click", () => { attempt = 0; connect(); });
    $("chatForm").addEventListener("submit", submit);
    $("chatText").addEventListener("input", (e) => { s.drafts[s.current] = e.target.value; });
    $("chatDrawer").addEventListener("keydown", (e) => {
      if (e.key === "Escape") setOpen(false);
    });
    doc.addEventListener("vissanic:langchange", render);
    try {
      const { data } = await global.apiFetch("/api/v1/teamchat");
      if (Number.isInteger(data.port) && data.port > 0 && data.port < 65536) port = data.port;
    } catch (_) { /* keep the default port; the socket reports the real state */ }
    connect();
  }

  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", start);
  else start();
})(typeof window !== "undefined" ? window : globalThis);
