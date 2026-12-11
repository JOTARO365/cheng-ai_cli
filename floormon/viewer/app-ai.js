/**
 * app-ai.js — AI providers: one setting used by the whole system.
 *
 * API keys are typed here once, sent to the server and never shown again (only
 * their last 4 characters).  Local LLM servers are set by address.  The
 * subscription sign-ins are offered to the owner only (the server enforces it).
 * Security (D19): textContent / DOM APIs only; a key leaves its field right
 * after it is saved.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const GROUPS = ["local", "api", "subscription"];
  const CONFIRM_MS = 6000;
  const ASK_TIMEOUT_MS = 130000;

  const results = {};          // provider id -> {text(), bad}; text follows the language
  const found = {};            // provider id -> model names from the last test
  const levels = {};           // provider id -> {model: efforts}, where they differ by model
  let confirming = "";
  let confirmTimer = null;
  let providers = [];

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const tag = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const problem = (code) => {
    const key = "ai.err_" + code;
    return t(key) === key ? code : t(key);
  };
  const say = (id, text, bad) => { results[id] = { text, bad: Boolean(bad) }; draw(); };
  const fail = (id, err) => say(id, () => problem(err.code || err.message), true);

  // Typed but unsaved values survive a redraw.
  const drafts = {};
  const draft = (id) => (drafts[id] = drafts[id] || {});

  function field(row, name, label, props) {
    const input = el("input", Object.assign({ autocomplete: "off", spellcheck: false }, props));
    if (draft(row.id)[name] !== undefined) input.value = draft(row.id)[name];
    input.oninput = () => { draft(row.id)[name] = input.value; };
    input.dataset.field = row.id + "." + name;
    return el("label", { className: "ai-field" }, el("span", { textContent: label }), input);
  }

  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });

  async function post(path, body, options) {
    return (await global.apiPost("/api/v1/ai/" + path, body, options)).data;
  }

  // ── actions ───────────────────────────────────────────────────────────────

  function values(row) {
    const d = draft(row.id);
    return { id: row.id, api_key: (d.key || "").trim(), base_url: (d.url || "").trim(),
             model: (d.model || "").trim(), effort: d.effort || "" };
  }

  async function save(row, activate) {
    try {
      const done = await post("provider", { ...values(row), activate });
      delete drafts[row.id];                                   // the key does not stay in the page
      say(row.id, () => t(done.key_removed ? "ai.saved_key_removed" : activate ? "ai.activated" : "ai.saved"));
    } catch (err) {
      fail(row.id, err);
      return;
    }
    load();
  }

  async function test(row) {
    const v = values(row);
    try {
      if (v.api_key || v.base_url || v.model || v.effort) {
        await post("provider", { ...v, activate: false });     // test what is on screen
        delete drafts[row.id];
        if (v.model) draft(row.id).model = v.model;
      }
      results[row.id] = { text: () => t("ai.testing"), bad: false };
      draw();
      const data = await post("provider/test", { id: row.id }, { timeoutMs: ASK_TIMEOUT_MS });
      if (!data.ok) { say(row.id, () => problem(data.error_code), true); }
      else {
        if (Array.isArray(data.models)) keep(row, data);
        say(row.id, () => t("ai.test_ok")
          + (Array.isArray(data.models) ? " · " + t("ai.models_found") + " " + data.models.length : "")
          + " · " + data.latency_ms + " ms");
      }
    } catch (err) {
      fail(row.id, err);
      return;
    }
    load();
  }

  async function remove(row) {
    if (confirming !== row.id) {
      confirming = row.id;
      clearTimeout(confirmTimer);
      confirmTimer = setTimeout(() => { confirming = ""; draw(); }, CONFIRM_MS);
      draw();
      return;
    }
    confirming = "";
    try {
      await post("provider/remove", { id: row.id });
      delete drafts[row.id];
      say(row.id, () => t("ai.removed"));
    } catch (err) {
      fail(row.id, err);
      return;
    }
    load();
  }

  async function signInChatGPT(row) {
    try {
      const { data } = await global.apiFetch("/api/v1/ai/chatgpt/login/start");
      const target = new URL(data.authorize_url);
      if (target.protocol !== "https:" || target.hostname !== "auth.openai.com") throw new Error("bad_response");
      global.location.href = target.href;
    } catch (err) {
      fail(row.id, err);
    }
  }

  async function ask(event) {
    event.preventDefault();
    const out = $("aiAnswer");
    const send = $("aiSend");
    send.disabled = true;
    out.hidden = false;
    out.className = "fe-msg";
    out.textContent = t("ai.asking");
    try {
      const data = await post("ask", { prompt: $("aiPrompt").value }, { timeoutMs: ASK_TIMEOUT_MS });
      out.textContent = data.text;
      $("aiAnswerMeta").textContent = `${t("ai.name_" + data.provider)} · ${data.model} · ${data.latency_ms} ms · `
        + `${t("ai.tokens")} ${data.usage.in}/${data.usage.out}`;
    } catch (err) {
      out.className = "fe-msg bad";
      out.textContent = problem(err.code || err.message);
      $("aiAnswerMeta").textContent = "";
    }
    send.disabled = false;
  }

  // ── drawing ───────────────────────────────────────────────────────────────

  function card(row) {
    const head = el("div", { className: "ai-head" },
      el("b", { textContent: t("ai.name_" + row.id) }));
    if (row.active) head.append(tag(t("ai.in_use"), "ok"));
    else if (row.configured) head.append(tag(t("ai.ready"), "off"));
    head.append(tag(t(row.external ? "ai.external" : "ai.local"), row.external ? "warn" : "ok"));

    const body = el("div", { className: "ai-card", id: "ai-" + row.id }, head,
      el("div", { className: "sub", textContent: t("ai.about_" + row.id) }));
    if (row.data_residency_warning) {
      body.append(el("div", { className: "mon-warn", textContent: t("ai.residency") }));
    }
    if (!row.allowed) {
      body.append(el("div", { className: "sub", textContent: t("ai.owner_only") }));
      return body;
    }

    const actions = el("div", { className: "mon-actions" });
    if (row.kind === "subscription") {
      if (row.id === "chatgpt_siwc") {
        actions.append(button(t(row.configured ? "ai.sign_in_again" : "ai.sign_in"), () => signInChatGPT(row), "primary"));
      }
      actions.append(button(t("ai.check"), () => test(row)));
      if (row.can_ask) {                            // those that can be asked have models to choose
        body.append(el("div", { className: "ai-fields" }, ...modelChoices(row)));
        actions.append(button(t("ai.save"), () => save(row, false)));
      }
    } else {
      const fields = el("div", { className: "ai-fields" });
      if (row.kind === "local") {
        fields.append(field(row, "url", t("ai.url"), { type: "url", placeholder: row.base_url }));
      }
      if (row.key !== "none") {
        fields.append(field(row, "key", t(row.key === "optional" ? "ai.key_optional" : "ai.key"), {
          type: "password", autocomplete: "new-password",
          placeholder: row.key_hint ? t("ai.key_saved") + " " + row.key_hint : "" }));
      }
      fields.append(...modelChoices(row));
      body.append(fields);
      actions.append(button(t("ai.test"), () => test(row)), button(t("ai.save"), () => save(row, false)));
    }
    // Only providers the system can send questions to are offered for system-wide use.
    if (!row.active && row.can_ask) actions.append(button(t("ai.use"), () => save(row, true), "primary"));
    // The command line tools keep their own sign-in: there is nothing of ours to remove.
    if (row.id !== "codex_cli" && row.id !== "agy_cli" && (row.key_hint || (row.kind === "subscription" && row.configured))) {
      actions.append(button(t(confirming === row.id ? "ai.remove_confirm"
        : row.kind === "subscription" ? "ai.sign_out" : "ai.remove_key"), () => remove(row), "danger"));
    }
    body.append(actions);
    const result = results[row.id];
    if (result) {
      body.append(el("div", { className: "fe-msg" + (result.bad ? " bad" : ""), role: "status",
        textContent: result.text() }));
    }
    return body;
  }

  const asked = new Set();     // providers whose model list has been asked for on this page

  async function listModels(row) {
    try {
      const data = await post("provider/test", { id: row.id }, { timeoutMs: ASK_TIMEOUT_MS });
      if (!data.ok) say(row.id, () => problem(data.error_code), true);
      else if (Array.isArray(data.models)) { keep(row, data); draw(); }
    } catch (err) {
      fail(row.id, err);
    }
  }

  // agy names a model and its effort as one: "claude-opus-5-5-high".
  const EFFORTS = ["low", "medium", "high", "xhigh", "max"];

  function splitModel(name) {
    const at = name.lastIndexOf("-");
    return EFFORTS.includes(name.slice(at + 1)) ? [name.slice(0, at), name.slice(at + 1)] : [name, ""];
  }

  /** What a status check or test learned about the provider's models. */
  function keep(row, data) {
    found[row.id] = data.models;
    if (data.efforts) levels[row.id] = data.efforts;
  }

  function choice(row, name, label, values, chosen, pick, text) {
    const select = el("select", { disabled: values.length === 0 },
      ...(values.length ? values : [""]).map((v) => el("option", { value: v, textContent: text ? text(v) : v || "—" })));
    select.value = chosen;
    select.onchange = () => { pick(select.value); draw(); };
    select.dataset.field = row.id + "." + name;
    return el("label", { className: "ai-field" }, el("span", { textContent: label }), select);
  }

  /** Model and effort drop-downs for a provider that offers a fixed list of models. */
  function modelChoices(row) {
    if (row.configured && !found[row.id] && !asked.has(row.id)) {
      asked.add(row.id);
      listModels(row);
    }
    const current = draft(row.id).model || row.model;
    const model = (v) => { draft(row.id).model = v; };
    if (row.id !== "agy_cli") {
      const listed = found[row.id] || [];
      const names = listed.includes(current) ? listed : [current, ...listed];
      const efforts = (levels[row.id] || {})[current] || row.efforts || [];
      return [
        choice(row, "model", t("ai.model"), names, current, model,
          (v) => (v === "default" ? t("ai.effort_default") : v || t("ai.model_hint"))),
        choice(row, "effort", t("ai.effort"), efforts.length ? ["default", ...efforts] : [],
          efforts.length ? draft(row.id).effort || row.effort || "default" : "",
          (v) => { draft(row.id).effort = v; },
          (v) => (v === "default" ? t("ai.effort_default") : v || "—"))];
    }
    const names = (found[row.id] || []).includes(current) ? found[row.id] : [current, ...(found[row.id] || [])];
    const [base, effort] = splitModel(current);
    const effortsOf = (model) => EFFORTS.filter((e) => names.includes(model + "-" + e));
    const withEffort = (model) => {                       // keep the effort when the new model has it
      const offered = effortsOf(model);
      if (!offered.length) return model;
      return model + "-" + (offered.includes(effort) ? effort : offered.includes("medium") ? "medium" : offered[0]);
    };
    const bases = [...new Set(names.map((n) => splitModel(n)[0]))];
    return [choice(row, "model", t("ai.model"), bases, base, (v) => model(withEffort(v))),
      choice(row, "effort", t("ai.effort"), effortsOf(base), effort, (e) => model(base + "-" + e))];
  }

  function draw() {
    const list = $("aiList");
    if (!list) return;
    const focused = doc.activeElement && doc.activeElement.dataset ? doc.activeElement.dataset.field : "";
    list.replaceChildren(...GROUPS.flatMap((kind) => {
      const rows = providers.filter((p) => p.kind === kind);
      if (!rows.length) return [];
      return [el("h2", { className: "ai-group", textContent: t("ai.group_" + kind) }),
        el("div", { className: "ai-grid" }, ...rows.map(card))];
    }));
    if (focused) {
      const again = list.querySelector(`[data-field="${focused}"]`);
      if (again) again.focus();
    }
    const active = providers.find((p) => p.active);
    const note = $("aiActive");
    note.textContent = active
      ? t("ai.active_is") + " " + t("ai.name_" + active.id) + (active.model ? " · " + active.model : "")
      : t("ai.none_active");
    $("aiAskNote").textContent = !active ? "" : t(!active.can_ask ? "ai.err_ask_unsupported"
      : active.external ? "ai.leaves_machine" : "ai.stays_local");
    $("aiSend").disabled = !active || !active.can_ask || !active.allowed;
  }

  async function load() {
    const list = $("aiList");
    if (!list) return;
    try {
      const { data } = await global.apiFetch("/api/v1/ai/providers");
      providers = data.providers || [];
    } catch (err) {
      providers = [];
      list.replaceChildren(el("div", { className: "fe-msg bad", textContent: problem(err.code || err.message) }));
      $("aiActive").textContent = "";
      $("aiSend").disabled = true;
      return;
    }
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    draw();
  }

  if ($("aiAsk")) $("aiAsk").addEventListener("submit", ask);

  /** Back from OpenAI's sign-in page (?siwc_success / ?siwc_error): remember what
      happened and say whether the AI page should be shown. */
  function fromSignIn() {
    const query = new URLSearchParams(global.location.search);
    const failed = query.get("siwc_error");
    if (!failed && !query.has("siwc_success")) return false;
    const code = failed && /^[a-z0-9_]{1,60}$/.test(failed) ? failed : failed ? "error" : "";
    results.chatgpt_siwc = failed
      ? { bad: true, text: () => t("ai.signin_failed") + " " + problem(code) }
      : { bad: false, text: () => t("ai.signin_ok") };
    query.delete("siwc_error");
    query.delete("siwc_success");
    const rest = query.toString();
    global.history.replaceState(null, "", global.location.pathname + (rest ? "?" + rest : ""));
    return true;
  }

  global.aiViews = { providers: load, fromSignIn };
})(window);
