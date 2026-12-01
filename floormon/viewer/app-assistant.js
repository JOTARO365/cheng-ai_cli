/**
 * app-assistant.js — the AI assistant page.
 *
 * Questions go to the provider an administrator chose.  The person decides
 * whether the current system status is attached (on by default only for a local
 * model).  The conversation lives in this page only.
 * Security (D19): answers are shown with textContent — never as markup, and
 * nothing in them is ever run.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const ASK_TIMEOUT_MS = 130000;
  const SENT_MAX = 11;              // messages sent along (an odd number: user first and last)
  const MESSAGE_MAX = 4000;
  const TOTAL_MAX = 16000;

  const history = [];               // answered turns only: user, assistant, user, assistant ...
  let state = null;
  let chose = false;                // the person changed the checkbox: keep their choice
  let talkedTo = null;              // provider the conversation and that choice belong to
  let waiting = false;

  const problem = (code) => {
    const key = "ai.err_" + code;
    return t(key) === key ? code : t(key);
  };

  /** What to send: the newest turns that fit, ending with the new question. */
  function outgoing(question) {
    const all = history.map((m) => ({ role: m.role, content: m.content.slice(0, MESSAGE_MAX) }))
      .concat({ role: "user", content: question });
    let list = all.slice(-SENT_MAX);
    const size = (items) => items.reduce((n, m) => n + m.content.length, 0);
    while (list.length > 1 && size(list) > TOTAL_MAX) list = list.slice(2);
    return list;
  }

  function bubble(kind, text, note) {
    const box = doc.createElement("div");
    box.className = "msg" + (kind === "me" ? " me" : kind === "bad" ? " bad" : "");
    box.textContent = text;
    if (note) {
      const small = doc.createElement("div");
      small.className = "w";
      small.textContent = note;
      box.appendChild(small);
    }
    const list = $("chatMsgs");
    list.appendChild(box);
    list.scrollTop = list.scrollHeight;
    return box;
  }

  function draw() {
    const line = $("asState");
    const ready = Boolean(state && state.available);
    if (line) {
      line.textContent = !state ? "" : ready
        ? `${t("ai.name_" + state.provider)} · ${state.model} · ${t(state.external ? "assist.external" : "assist.local")}`
        : problem(state.reason);
      line.classList.toggle("mon-warn", Boolean(state && (!ready || state.external)));
    }
    $("chatSend").disabled = waiting || !ready;
    $("chatInput").disabled = !ready;
    $("asStatus").disabled = !ready;
  }

  function clear() {
    history.length = 0;
    $("chatMsgs").replaceChildren();
  }

  /** Ask the server who answers now.  A different provider starts afresh: neither
      the earlier conversation nor the choice to attach the status carries over. */
  async function refresh() {
    try {
      ({ data: state } = await global.apiFetch("/api/v1/assistant"));
    } catch (err) {
      state = { available: false, reason: err.code || err.message };
    }
    if (!state.available) return false;
    const who = `${state.provider} ${state.model} ${state.external}`;
    const changed = talkedTo !== null && talkedTo !== who;
    if (changed) {
      chose = false;
      if (history.length) {
        clear();
        bubble("ai", t("assist.new_provider"));
      }
    }
    talkedTo = who;
    if (!chose) $("asStatus").checked = !state.external;
    return changed;
  }

  async function show() {
    if (!$("chatMsgs")) return;
    await refresh();
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    draw();
  }

  async function send() {
    const input = $("chatInput");
    const question = input.value.trim();
    if (!question || waiting || !state || !state.available) return;
    waiting = true;
    draw();
    // The administrator may have switched providers since the page was opened.
    const changed = await refresh();
    if (changed || !state.available) {          // let the person see that before sending
      waiting = false;
      draw();
      return;
    }
    input.value = "";
    bubble("me", question);
    const pending = bubble("ai", t("ai.asking"));
    try {
      const { data } = await global.apiPost("/api/v1/assistant/ask",
        { messages: outgoing(question), include_status: $("asStatus").checked },
        { timeoutMs: ASK_TIMEOUT_MS });
      history.push({ role: "user", content: question }, { role: "assistant", content: data.text });
      pending.remove();
      bubble("ai", data.text, `${data.model} · ${data.latency_ms} ms`
        + (data.status_attached ? " · " + t("assist.with_status") : ""));
    } catch (err) {
      pending.remove();
      bubble("bad", t("msg.error_prefix") + problem(err.code || err.message));
      if (!input.value) input.value = question;          // let the person try again
    }
    waiting = false;
    draw();
    input.focus();
  }

  function wire() {
    if (!$("chatSend")) return;
    $("chatSend").addEventListener("click", send);
    $("chatInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) send();
    });
    $("asStatus").addEventListener("change", () => { chose = true; });
    $("asClear").addEventListener("click", clear);
  }
  wire();

  global.assistantView = { show };
})(window);
