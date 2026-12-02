/**
 * app-requests.js — requests for actions that need an approval (docs/APPROVALS.md), on the
 * approvals page: what is asked, how risky, who has agreed, and the buttons that are allowed.
 *
 * The words come from the action's own table (the argument values are shown as they are); the
 * approve button sends the hash that was shown, so a request changed after it was shown cannot be
 * approved.  Approving records agreement only: nothing is carried out from this page.
 *
 * Security (D19): textContent only.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const ARGS = ["account", "role", "dept", "device", "ticket", "to", "service", "host", "policy", "change", "file", "with"];
  const ACTIONS = ["accounts.unlock", "accounts.reset_password", "accounts.create", "accounts.suspend", "accounts.delete",
    "accounts.change_role", "policy.change", "workspace.restart_service", "workspace.share_outside",
    "offboarding.run", "probe.read_status", "ticket.reassign"];

  let note = null;                 // {text(), bad}
  let asking = null;               // the id whose password box is open
  let formOpen = false;            // the "ask for an action" form
  let formAction = "";
  let formValues = {};
  let busy = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const button = (text, onclick, look, off) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick, disabled: !!off || busy });

  function problem(err) {
    const code = String(err.code || err.message || "");
    return t("req.err_" + code) !== "req.err_" + code ? t("req.err_" + code) : code;
  }

  function sentence(card) {
    const key = "req.s_" + card.action.replace(".", "_");
    if (!ACTIONS.includes(card.action) || t(key) === key) return card.sentence;
    let text = t(key);
    for (const line of card.lines) text = text.split("{" + line.label + "}").join(line.value);
    return text;
  }

  const label = (name) => (ARGS.includes(name) && t("req.f_" + name) !== "req.f_" + name ? t("req.f_" + name) : name);

  function minutes(seconds) {
    return Math.max(1, Math.ceil(seconds / 60));
  }

  async function act(work) {
    if (busy) return;
    busy = true;
    try {
      await work();
      note = null;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    await approvals();
  }

  function need(card) {
    const parts = [];
    const approved = card.approvers.map((who) => who + (card.approver_roles[who] ? " (" + card.approver_roles[who] + ")" : ""));
    const done = (text) => el("span", { className: "done", textContent: text });
    const todo = (text) => el("span", { textContent: text });
    if (card.risk === "R1") {
      parts.push(approved.length ? done(t("req.need_admin") + ": " + approved.join(", ") + " ✓") : todo(t("req.need_admin")));
    } else if (card.risk === "R2") {
      parts.push(approved.length ? done(t("req.need_admin") + ": " + approved.join(", ") + " ✓") : todo(t("req.need_admin")),
        todo(t("req.need_step")), todo(t("req.owner_told")));
    } else if (card.asked_as === "human") {
      parts.push(done(t("req.asker") + ": " + card.asked_by + " ✓"),
        approved.length ? done(t("req.second") + ": " + approved.join(", ") + " ✓") : todo(t("req.second_wait")));
    } else {
      const roles = Object.values(card.approver_roles);
      parts.push(roles.includes("it_admin") ? done(t("req.need_admin") + " ✓") : todo(t("req.need_admin") + " — " + t("req.waiting")),
        roles.includes("owner") ? done(t("req.need_owner") + " ✓") : todo(t("req.need_owner") + " — " + t("req.waiting")));
    }
    return el("div", { className: "ap-need" }, ...parts);
  }

  function card(item) {
    const open = item.status === "open";
    const look = item.risk === "R3" ? "down" : item.risk === "R2" ? "warn" : "info";
    const box = el("div", { className: "card wk-card" });
    box.append(el("div", { className: "ap-head" },
      pill(open ? item.risk : t("req.st_" + item.status), open ? look : item.status === "used" ? "ok" : "off"),
      el("b", { textContent: sentence(item) }),
      el("span", { className: "ap-left", textContent: open ? t("req.left").replace("{n}", String(minutes(item.seconds_left)))
        : item.risk + (item.result ? " · " + t("req.res_" + item.result) : "") })));
    const facts = el("dl", { className: "ap-facts" });
    for (const line of item.lines) facts.append(el("dt", { textContent: label(line.label) }), el("dd", { textContent: line.value }));
    facts.append(el("dt", { textContent: t("req.asker") }), el("dd", {
      textContent: item.asked_as === "human" ? item.asked_by + (item.mine ? " · " + t("req.you") : "") : t("req.system") }));
    box.append(facts);
    if (!open) {
      if (item.status === "rejected") box.append(el("div", { className: "sub", textContent: t("req.rejected_by") + ": " + item.rejected_by }));
      if (item.approvers.length) box.append(el("div", { className: "sub", textContent: t("req.approved_by") + ": " + item.approvers.join(", ") }));
      return box;
    }
    box.append(need(item),
      el("div", { className: "ap-hash", textContent: t("req.hash") + " " + item.args_hash.slice(0, 4) + "…" + item.args_hash.slice(-4) + " · " + t("req.hash_note") }));
    const actions = el("div", { className: "mon-actions" });
    actions.style.marginTop = "8px";
    if (item.blocked) {
      actions.append(el("span", { className: "ap-block", textContent: t("req.blocked_" + item.blocked) }));
    } else {
      if (item.needs_step_up) {
        actions.append(button(t("req.step_up"), () => { asking = item.approval_id; approvals(); }));
      }
      actions.append(button(t("req.approve"), () => act(() => global.apiPost("/api/v1/approval-requests/" + item.approval_id + "/approve",
        { seen_hash: item.args_hash })), "primary", item.needs_step_up));
    }
    if (item.mine || !item.blocked || item.blocked === "self_approval" || item.blocked === "already_approved") {
      actions.append(button(item.mine ? t("req.withdraw") : t("req.reject"),
        () => act(() => global.apiPost("/api/v1/approval-requests/" + item.approval_id + "/reject", {})), "danger"));
    }
    box.append(actions);
    if (asking === item.approval_id) {
      const pass = el("input", { type: "password", maxLength: 200, autocomplete: "current-password" });
      pass.setAttribute("aria-label", t("req.password"));
      pass.placeholder = t("req.password");
      const go = () => act(async () => {
        const word = pass.value;
        pass.value = "";
        asking = null;
        await global.apiPost("/api/v1/approval-requests/step-up", { password: word });
      });
      pass.onkeydown = (event) => { if (event.key === "Enter") go(); };
      box.append(el("div", { className: "mon-actions" }, pass, button(t("req.confirm"), go, "primary")));
    }
    return box;
  }

  /** The form for asking: pick an action, fill in what it names.  What is typed for the target is
   *  turned into one known thing by the server; it is refused when it finds none or more than one. */
  function form(actions) {
    const box = el("div", { className: "card wk-card" });
    if (!formOpen) {
      box.append(button(t("req.new"), () => { formOpen = true; approvals(); }, "primary"));
      return box;
    }
    const chosen = actions.find((a) => a.action === formAction) || actions[0];
    formAction = chosen.action;
    const pick = el("select");
    pick.setAttribute("aria-label", t("req.pick"));
    for (const a of actions) {
      pick.append(el("option", { value: a.action, textContent: t("req.a_" + a.action.replace(".", "_")) + " · " + a.risk }));
    }
    pick.value = chosen.action;
    pick.onchange = () => { formAction = pick.value; formValues = {}; approvals(); };
    const rows = chosen.shown.map((name) => {
      const input = el("input", { maxLength: 500, value: formValues[name] || "" });
      input.setAttribute("aria-label", label(name));
      input.oninput = () => { formValues[name] = input.value; };
      return el("label", { className: "ap-field" }, el("span", { textContent: label(name) }), input);
    });
    const send = () => act(async () => {
      const args = {};
      for (const name of chosen.shown) args[name] = String(formValues[name] || "").trim();
      await global.apiPost("/api/v1/approval-requests", { action: chosen.action, args });
      formOpen = false;
      formValues = {};
    });
    box.append(el("b", { textContent: t("req.new") }), pick, ...rows,
      el("div", { className: "sub", textContent: t("req.form_note") }),
      el("div", { className: "mon-actions" }, button(t("req.submit"), send, "primary"),
        button(t("req.cancel"), () => { formOpen = false; approvals(); })));
    return box;
  }

  async function load() {
    try {
      const { data } = await global.apiFetch("/api/v1/approval-requests");
      return data;
    } catch (err) {
      return { error: err };
    }
  }

  /** Draws the requests; returns how many wait for this person to act. */
  async function approvals() {
    const list = $("opList");
    if (!list) return 0;
    const data = await load();
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg" + (note.bad ? " bad" : ""), textContent: note.text() }));
    if (data.error) {
      list.replaceChildren(el("div", { className: "fe-msg bad", textContent: problem(data.error) }));
      return 0;
    }
    if (!data.ready) {
      list.replaceChildren();
      return 0;
    }
    const open = data.requests.filter((r) => r.status === "open");
    const past = data.requests.filter((r) => r.status !== "open").slice(0, 20);
    parts.push(el("b", { textContent: t("req.title") + " · " + open.length }),
      el("div", { className: "sub", textContent: t("req.note") }));
    if (data.actions && data.actions.length) parts.push(form(data.actions));
    if (!open.length) parts.push(el("div", { className: "empty-msg", textContent: t("req.none") }));
    parts.push(...open.map(card));
    if (past.length) parts.push(el("b", { textContent: t("req.history") }), ...past.map(card));
    list.replaceChildren(...parts);
    return open.filter((r) => !r.blocked).length;
  }

  async function waiting() {
    const data = await load();
    return data.requests ? data.requests.filter((r) => r.status === "open" && !r.blocked).length : 0;
  }

  global.opRequests = { approvals, waiting };
})(window);
