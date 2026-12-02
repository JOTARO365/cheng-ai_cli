/**
 * app-triage.js — the AI's first look at a ticket.
 *
 * The person sees exactly what would be sent and presses the button; the answer
 * is a proposal.  Nothing reaches the staff member until it is approved here,
 * where the message can be changed first.
 * Security (D19): everything the AI or a person wrote is shown with textContent
 * or as a field value — never as markup, and nothing in it is ever run.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const ASK_TIMEOUT_MS = 130000;

  let ticket = null;               // {ticket_id, title} while the window is open
  let found = null;                // the server's latest answer about it
  let typed = null;                // the message as edited: {id, text}
  let note = null;                 // {key | text(), bad}
  let attach = false;
  let busy = false;
  let looked = null;               // {id, ok}: the links in the message were checked
  let linkAsked = 0;               // the proposal whose approval was refused for a link
  let jobs = null;                 // the computer work of this ticket (app-jobs.js)
  let printer = null;              // what the ticket's printer reports (app-printers.js)
  let profile = null;              // what is kept about the reporter (app-profile.js)
  let attached = null;             // the files of this ticket (app-attach.js)
  let added = "";                  // IT's note for the next round

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });

  function problem(err) {
    const code = String(err.code || err.message || "");
    if (code.startsWith("timeout")) return t("ai.err_timeout");
    for (const prefix of ["tri.err_", "work.err_", "ai.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code;
  }

  function when(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return "";
    const lang = typeof global.getLang === "function" && global.getLang() === "en" ? "en-GB" : "th-TH";
    return date.toLocaleString(lang, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  }

  /** The mark on a ticket row, or null when the AI has not looked at it. */
  function badge(looked) {
    if (!looked) return null;
    if (looked.status === "approved") return pill(t(looked.automatic ? "tri.badge_auto" : "tri.badge_approved"), "ok");
    if (looked.status === "rejected") return pill(t("tri.badge_rejected"), "off");
    return looked.verdict === "ai" ? pill(t("tri.badge_ai"), "warn") : pill(t("tri.badge_human"), "info");
  }

  function part(title, value) {
    if (!value || (Array.isArray(value) && !value.length)) return "";
    const content = Array.isArray(value)
      ? el("ol", {}, ...value.map((line) => el("li", { textContent: line })))
      : el("div", { textContent: value });
    return el("div", { className: "tri-part" }, el("b", { textContent: title }), content);
  }

  function proposalBox(row) {
    const body = row.body;
    const box = el("div", { className: "tri-box" });
    const marks = el("div", { className: "tri-marks" },
      pill(t(row.verdict === "ai" ? "tri.v_ai" : "tri.v_human"), row.verdict === "ai" ? "warn" : "info"));
    if (row.status !== "proposed") {
      marks.append(pill(t("tri.s_" + row.status), row.status === "approved" ? "ok" : "off"));
    }
    if (body.round) marks.append(pill(t("tri.round") + " " + body.round + "/" + found.rounds_max, "off"));
    box.append(marks);
    if (body.note) box.append(part(t("tri.note_was"), body.note));
    if (row.action) {
      box.append(part(t("tri.proposed_action"),
        t("tri.a_" + row.action) + (body.device ? " · " + body.device : "")));
      if (!row.runnable) box.append(el("div", { className: "mon-warn", textContent: t("tri.not_runnable") }));
    }
    box.append(part(t("tri.summary"), body.summary), part(t("tri.cause"), body.cause),
      part(t("tri.steps"), body.steps), part(t("tri.questions"), body.questions),
      part(t("tri.tools"), body.tools),
      el("div", { className: "sub", textContent: [t("tri.looked") + " " + t("ai.name_" + row.provider),
        row.model === "default" ? "" : row.model, when(row.created_at), row.requested_by]
        .filter(Boolean).join(" · ") }));
    if (row.status === "approved") {
      box.append(part(t("tri.sent"), row.reply));
    }
    if (row.status !== "proposed") {
      box.append(el("div", { className: "sub",
        textContent: t("tri.by") + " " + row.decided_by + " · " + when(row.decided_at) }));
    } else if (!found.ended) {
      if (!typed || typed.id !== row.triage_id) typed = { id: row.triage_id, text: body.draft };
      if (!looked || looked.id !== row.triage_id) looked = { id: row.triage_id, ok: false };
      const message = el("textarea", { id: "triReply", rows: 6, maxLength: 2000, value: typed.text });
      const checked = el("input", { type: "checkbox", id: "triLinks", checked: looked.ok, disabled: busy });
      checked.onchange = () => { looked.ok = checked.checked; };
      // A changed message has to be looked at again.
      message.oninput = () => { typed.text = message.value; looked.ok = checked.checked = false; };
      const approve = button(t("tri.approve"), () => decide(row.triage_id, "approve"), "primary");
      const reject = button(t("tri.reject"), () => decide(row.triage_id, "reject"));
      approve.disabled = reject.disabled = busy;
      box.append(el("label", { className: "tri-part" }, el("b", { textContent: t("tri.reply") }), message),
        el("div", { className: "mon-warn", textContent: t("tri.check") }),
        row.draft_link || linkAsked === row.triage_id
          ? el("div", { className: "tri-part" }, el("div", { className: "fe-msg bad", textContent: t("tri.link_warn") }),
            el("label", { className: "wk-check" }, checked, el("span", { textContent: t("tri.link_ok") })))
          : "",
        el("div", { className: "mon-actions" }, approve, reject));
    }
    return box;
  }

  function askBox() {
    if (found.rounds >= found.rounds_max) {
      return el("div", { className: "tri-box" }, el("div", { className: "mon-warn", textContent: t("tri.rounds_used") }));
    }
    const provider = found.provider || {};
    const who = provider.available
      ? [t("ai.name_" + provider.provider), provider.model,
        t(provider.external ? "assist.external" : "assist.local")].join(" · ")
      : problem({ code: provider.reason });
    const check = el("input", { type: "checkbox", checked: attach, disabled: busy });
    check.onchange = () => { attach = check.checked; load(); };
    const send = button(t(busy ? "tri.sending" : found.proposal ? "tri.send_again" : "tri.send"), ask,
      found.proposal ? "" : "primary");
    send.disabled = busy || !provider.available;
    const note = el("textarea", { id: "triNote", rows: 2, maxLength: 600, value: added, disabled: busy });
    note.oninput = () => { added = note.value; };
    const sends = [found.sends, attach ? found.status_text : ""].filter(Boolean).join("\n\n");
    return el("div", { className: "tri-box" },
      el("b", { textContent: t("tri.ask_title") + " — " + t("tri.round") + " " + (found.rounds + 1) + "/" + found.rounds_max }),
      el("div", { className: provider.available && !provider.external ? "sub" : "mon-warn", textContent: who }),
      el("div", { className: "sub", textContent: t("tri.sends") }),
      el("pre", { className: "tri-sends", textContent: sends }),
      el("label", { className: "wk-check" }, check, el("span", { textContent: t("tri.attach") })),
      el("label", { className: "tri-part" }, el("b", { textContent: t("tri.note") }), note),
      el("div", { className: "sub", textContent: t("tri.note_hint") }),
      el("div", { className: "mon-actions" }, send));
  }

  function draw() {
    if (!ticket) return;
    $("triTicket").textContent = "TKT-" + String(ticket.ticket_id).padStart(4, "0") + " " + ticket.title;
    const message = $("triMsg");
    message.hidden = !note;
    message.textContent = note ? note.text() : "";
    message.className = "fe-msg " + (note && !note.bad ? "ok" : "bad");
    const parts = [];
    if (printer) parts.push(printer.node);
    if (found) {
      if (found.proposal) parts.push(proposalBox(found.proposal));
      if (found.ready && !found.ended) parts.push(askBox());
    }
    if (jobs) parts.push(jobs.node);
    if (attached) parts.push(attached.node);
    if (profile) parts.push(profile.node);
    $("triBody").replaceChildren(...parts);
  }

  async function load() {
    const id = ticket && ticket.ticket_id;
    if (!id) return;
    let data;
    try {
      ({ data } = await global.apiFetch("/api/v1/tickets/" + id + "/triage" + (attach ? "?status=1" : "")));
    } catch (err) {
      if (ticket && ticket.ticket_id === id) {
        note = { text: () => problem(err), bad: true };
        draw();
      }
      return;
    }
    if (!ticket || ticket.ticket_id !== id) return;       // another window by now
    found = data;
    if (jobs) jobs.suggest(data.proposal);
    if (!data.ready) note = { text: () => t("tri.err_db_update_needed"), bad: true };
    draw();
  }

  /** One request at a time; the window may be closed or reused while it runs. */
  async function send(request, done) {
    if (busy || !ticket) return;
    busy = true;
    const id = ticket.ticket_id;
    note = null;
    draw();
    let failed = null;
    try {
      await request(id);
    } catch (err) {
      failed = err;
    }
    busy = false;
    if (global.workViews) global.workViews.tickets();
    if (!ticket || ticket.ticket_id !== id) { draw(); return; }
    note = failed ? { text: () => problem(failed), bad: true } : done;
    if (!failed) typed = null;
    await load();
  }

  const ask = () => send(async (id) => {
    await global.apiPost("/api/v1/tickets/" + id + "/triage",
      { include_status: attach, note: added, seen: found && found.seen }, { timeoutMs: ASK_TIMEOUT_MS });
    added = "";
  }, null);

  function decide(triageId, decision) {
    const reply = typed && typed.id === triageId ? typed.text : "";
    const links_ok = Boolean(looked && looked.id === triageId && looked.ok);
    return send(async (id) => {
      try {
        await global.apiPost("/api/v1/tickets/" + id + "/triage/" + triageId, { decision, reply, links_ok });
      } catch (err) {
        if (String(err.code || err.message).startsWith("has_link")) linkAsked = triageId;
        throw err;
      }
    }, decision === "approve" ? { text: () => t("tri.done_approved"), bad: false } : null);
  }

  function open(row) {
    ticket = { ticket_id: row.ticket_id, title: row.title };
    if (jobs) jobs.close();
    jobs = global.jobViews ? global.jobViews.box(row) : null;
    printer = global.printerViews && row.device_id ? global.printerViews.box(row.device_id) : null;
    if (profile) profile.close();
    profile = global.profileViews ? global.profileViews.box(row, load) : null;
    if (attached) attached.close();
    attached = global.attachViews ? global.attachViews.box(row, load) : null;
    added = "";
    found = null;
    typed = null;
    note = null;
    attach = false;
    draw();
    $("triDialog").showModal();
    load();
  }

  function wire() {
    if (!$("triDialog")) return;
    $("triClose").addEventListener("click", () => $("triDialog").close());
    $("triDialog").addEventListener("close", () => {
      ticket = null;
      found = null;
      typed = null;
      if (jobs) jobs.close();
      jobs = null;
      printer = null;
      if (profile) profile.close();
      profile = null;
      if (attached) attached.close();
      attached = null;
      added = "";
      $("triBody").replaceChildren();
    });
    doc.addEventListener("vissanic:langchange", () => {
      if (jobs) jobs.redraw();
      if (printer) printer.redraw();
      if (profile) profile.redraw();
      if (attached) attached.redraw();
      draw();
    });
  }
  wire();

  global.triageView = { open, badge };
})(window);
