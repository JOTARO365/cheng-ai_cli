/**
 * app-jobs.js — approved work on staff computers: asking for it on a ticket,
 * approving it, and the page of computers that can be worked on.
 *
 * The approver sees the computer, what it disturbs and the exact commands.
 * Security (D19): names, reasons, commands and output are shown with
 * textContent or as field values — never as markup.  The server checks every
 * request again.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const LOOK = { pending: "warn", approved: "info", running: "info", done: "ok", failed: "down",
    rejected: "off", cancelled: "off", expired: "off", unknown: "down" };
  const WATCH_MS = 5000;           // while something is on its way to a computer

  const notes = {};                // unsent decision notes, by job
  let approvalNote = null;
  let pcNote = null;
  let fresh = null;                // a registration code just made: shown until the page is left
  let sure = 0;                    // computer whose removal waits for a second click

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });
  const number = (value) => "TKT-" + String(value).padStart(4, "0");
  const line = (label, value) => el("div", { className: "sub", textContent: label + ": " + value });

  function problem(err) {
    const code = String(err.code || err.message || "");
    for (const prefix of ["job.err_", "tri.err_", "work.err_"]) {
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

  function commands(script, open) {
    return el("details", { className: "job-script", open },
      el("summary", { textContent: t("job.commands") }), el("pre", { className: "tri-sends", textContent: script }));
  }

  const disturbs = (kind) => el("div", { className: kind === "nothing" ? "sub" : "mon-warn",
    textContent: t("job.disturbs_" + kind) });

  /** One piece of work.  *after* redraws whatever shows it; *say* reports a refusal. */
  function card(job, after, say) {
    const box = el("div", { className: "card wk-card job-card" });
    box.append(el("div", { className: "mon-actions" }, pill(t("job.s_" + job.status), LOOK[job.status] || "off"),
      el("b", { textContent: t("job.rb_" + job.runbook) + " · " + job.computer })),
    line(t("job.ticket"), number(job.ticket_id) + " " + job.title),
    disturbs(job.disturbs),
    line(t("work.appr_reason"), job.reason || "-"),
    line(t("work.asked_by"), job.requested_by + " · " + when(job.created_at)));
    if (job.decided_by) {
      box.append(line(job.status === "rejected" ? t("work.rejected_by") : t("work.approved_by"),
        [job.decided_by, when(job.decided_at), job.self_approved ? t("work.self_mark") : "", job.decision_note]
          .filter(Boolean).join(" · ")));
    }
    box.append(commands(job.script, job.status === "pending"));
    if (job.status === "approved") {
      box.append(el("div", { className: "sub", textContent: t("job.waiting_pc") + " " + when(job.expires_at) }));
    }
    if (job.finished_at) {
      box.append(line(t("job.result"), when(job.finished_at) + " · exit " + job.exit_code),
        el("pre", { className: "tri-sends", textContent: job.output || "-" }));
    }
    if (job.status === "unknown") box.append(el("div", { className: "mon-warn", textContent: t("job.unknown_note") }));

    const decide = async (decision) => {
      try {
        await global.apiPost("/api/v1/jobs/" + job.job_id + "/decision",
          { decision, note: notes[job.job_id] || "" });
        delete notes[job.job_id];
        say(null);
      } catch (err) {
        say({ text: () => problem(err), bad: true });
      }
      await after();
      if (global.workViews) global.workViews.badge();
    };
    const actions = el("div", { className: "mon-actions" });
    if (job.status === "pending") {
      if (!job.blocked) {
        const text = el("input", { maxLength: 500, value: notes[job.job_id] || "", placeholder: t("work.note_hint") });
        text.setAttribute("aria-label", t("work.note_hint"));
        text.oninput = () => { notes[job.job_id] = text.value; };
        actions.append(text, button(t("work.approve"), () => decide("approve"), "primary"),
          button(t("work.reject"), () => decide("reject"), "danger"));
      } else {
        actions.append(el("span", { className: "mon-warn", textContent: t("work.err_" + job.blocked) }));
      }
    }
    if (job.status === "approved" || (job.status === "pending" && job.mine)) {
      actions.append(button(t("work.withdraw"), () => decide("cancel")));
    }
    if (actions.childNodes.length) box.append(actions);
    return box;
  }

  const message = (note) => el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status",
    textContent: note.text() });

  // ── on a ticket (inside the AI window) ────────────────────────────────────

  /** The part of the ticket window about computers.  Keeps what was typed. */
  function box(ticket) {
    const node = el("div", { className: "tri-box" });
    let data = null;
    let note = null;
    let suggestion = null;
    let timer = 0;
    let gone = false;
    let busy = false;
    const typed = { runbook: "", computer: "", reason: null };

    async function load() {
      try {
        const [computers, jobs] = await Promise.all([global.apiFetch("/api/v1/computers"),
          global.apiFetch("/api/v1/jobs?ticket=" + ticket.ticket_id)]);
        data = { ...computers.data, jobs: jobs.data.jobs || [] };
      } catch (err) {
        note = { text: () => problem(err), bad: true };
      }
      if (!gone) draw();
    }

    function form() {
      const books = data.runbooks || [];
      const ready = (data.computers || []).filter((c) => c.enrolled);
      if (!ready.length) return [el("div", { className: "sub", textContent: t("job.no_computers") })];
      const wanted = typed.runbook || (suggestion && books.some((b) => b.id === suggestion.action)
        ? suggestion.action : books[0].id);
      const pickBook = el("select", {}, ...books.map((b) => el("option", { value: b.id, textContent: t("job.rb_" + b.id) })));
      pickBook.value = wanted;
      pickBook.onchange = () => { typed.runbook = pickBook.value; draw(); };
      const pickPc = el("select", {}, el("option", { value: "", textContent: t("job.pick_pc") }),
        ...ready.map((c) => el("option", { value: String(c.computer_id),
          textContent: c.name + (c.online ? "" : " · " + t("job.offline")) })));
      pickPc.value = typed.computer;
      pickPc.onchange = () => { typed.computer = pickPc.value; };
      const reason = el("textarea", { rows: 2, maxLength: 500,
        value: typed.reason !== null ? typed.reason : (suggestion ? suggestion.body.summary : "") });
      reason.oninput = () => { typed.reason = reason.value; };
      const book = books.find((b) => b.id === wanted);
      const send = button(t("job.ask"), async () => {
        if (busy) return;
        if (!pickPc.value) { note = { text: () => t("job.pick_pc"), bad: true }; draw(); return; }
        busy = true;
        try {
          await global.apiPost("/api/v1/tickets/" + ticket.ticket_id + "/jobs",
            { computer_id: Number(pickPc.value), runbook: wanted, reason: reason.value });
          typed.reason = null;
          note = { text: () => t("job.asked"), bad: false };
        } catch (err) {
          note = { text: () => problem(err), bad: true };
        }
        busy = false;
        await load();
        if (global.workViews) global.workViews.badge();
      }, "primary");
      return [
        el("label", { className: "tri-part" }, el("b", { textContent: t("job.what") }), pickBook),
        el("label", { className: "tri-part" }, el("b", { textContent: t("job.computer") }), pickPc),
        disturbs(book.disturbs), commands(book.script, true),
        el("label", { className: "tri-part" }, el("b", { textContent: t("work.appr_reason") }), reason),
        el("div", { className: "mon-actions" }, send)];
    }

    function draw() {
      const parts = [el("b", { textContent: t("job.title") })];
      if (note) parts.push(message(note));
      if (data && !data.ready) {
        parts.push(el("div", { className: "mon-warn", textContent: t("job.err_db_update_needed") }));
      } else if (data) {
        parts.push(...data.jobs.map((job) => card(job, load, (said) => { note = said; })));
        const ended = ticket.status === "done" || ticket.status === "cancelled";
        if (!ended) parts.push(...form());
      }
      node.replaceChildren(...parts);
      global.clearTimeout(timer);
      if (data && data.jobs.some((j) => j.status === "approved" || j.status === "running")) {
        timer = global.setTimeout(load, WATCH_MS);
      }
    }

    load();
    return {
      node,
      redraw: draw,
      /** The AI's newest proposal, used to fill the form in. */
      suggest(proposal) {
        suggestion = proposal && proposal.kind === "windows" ? proposal : null;
        if (data) draw();
      },
      close() { gone = true; global.clearTimeout(timer); },
    };
  }

  // ── the approvals page ────────────────────────────────────────────────────

  async function waiting() {
    try {
      const { data } = await global.apiFetch("/api/v1/jobs");
      return (data.jobs || []).filter((j) => j.status === "pending").length;
    } catch (err) {
      return 0;
    }
  }

  /** Draws the computer work on the approvals page; returns how many wait. */
  async function approvals() {
    const list = $("jobList");
    if (!list) return 0;
    let data;
    try {
      ({ data } = await global.apiFetch("/api/v1/jobs"));
    } catch (err) {
      list.replaceChildren(message({ text: () => problem(err), bad: true }));
      return 0;
    }
    const rows = data.jobs || [];
    const open = rows.filter((j) => j.status === "pending");
    const parts = [];
    if (approvalNote) parts.push(message(approvalNote));
    approvalNote = null;
    const shown = [...open, ...rows.filter((j) => j.status !== "pending").slice(0, 10)];
    if (shown.length) {
      parts.push(el("b", { textContent: t("job.title") }),
        ...shown.map((job) => card(job, approvals, (said) => { approvalNote = said; })));
    }
    list.replaceChildren(...parts);
    return open.length;
  }

  // ── the computers page ────────────────────────────────────────────────────

  async function computerAction(path, payload, keep) {
    try {
      const { data } = await global.apiPost(path, payload);
      if (keep) fresh = data;
      pcNote = null;
    } catch (err) {
      pcNote = { text: () => problem(err), bad: true };
    }
    computers(true);
  }

  function codeCard() {
    const command = "powershell -ExecutionPolicy Bypass -File install.ps1 -Server " + fresh.server
      + " -Code " + fresh.code + " -CaFile vissanix-ca.crt";
    const field = el("textarea", { readOnly: true, rows: 3, value: command, spellcheck: false });
    field.setAttribute("aria-label", t("job.command"));
    return el("div", { className: "card wk-card job-card" },
      el("b", { textContent: t("job.install_title") + " " + fresh.computer.name }),
      el("div", { className: "sub", textContent: t("job.install_steps") }), field,
      el("div", { className: "mon-warn", textContent: t("job.code_once") }),
      el("div", { className: "mon-actions" }, button(t("job.done_copying"), () => { fresh = null; computers(true); })));
  }

  function computerRow(row, manage) {
    const state = !row.enrolled ? pill(t(row.code_waiting ? "job.pc_waiting" : "job.pc_no_code"), "warn")
      : pill(t(row.online ? "job.online" : "job.offline"), row.online ? "ok" : "off");
    const actions = el("div", { className: "mon-actions" });
    if (manage) {
      actions.append(button(t("job.new_code"),
        () => computerAction("/api/v1/computers/" + row.computer_id + "/code", {}, true)));
      actions.append(button(t(sure === row.computer_id ? "job.remove_sure" : "job.remove"), () => {
        if (sure !== row.computer_id) { sure = row.computer_id; computers(true); return; }
        sure = 0;
        computerAction("/api/v1/computers/" + row.computer_id + "/revoke", {}, false);
      }, "danger"));
    }
    return el("tr", {}, el("td", { textContent: row.name }), el("td", { textContent: row.hostname || "-" }),
      el("td", {}, state), el("td", { textContent: when(row.last_seen) || "-" }), el("td", {}, actions));
  }

  /** *again* keeps a code that is on screen; opening the page afresh drops it. */
  async function computers(again) {
    const body = $("pcRows");
    if (!body) return;
    if (!again) { fresh = null; sure = 0; pcNote = null; }
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    let data;
    try {
      ({ data } = await global.apiFetch("/api/v1/computers"));
    } catch (err) {
      $("pcExtra").replaceChildren(message({ text: () => problem(err), bad: true }));
      return;
    }
    const manage = data.manage && data.ready && Boolean(data.server);
    $("pcForm").hidden = !manage;
    const parts = [];
    if (!data.ready) parts.push(message({ text: () => t("job.err_db_update_needed"), bad: true }));
    else if (!data.server) parts.push(message({ text: () => t("job.err_lan_off"), bad: true }));
    if (pcNote) parts.push(message(pcNote));
    if (fresh) parts.push(codeCard());
    $("pcExtra").replaceChildren(...parts);
    const rows = data.computers || [];
    body.replaceChildren(...(rows.length ? rows.map((r) => computerRow(r, data.manage))
      : [el("tr", {}, el("td", { colSpan: 5, className: "empty-msg", textContent: t("job.none_yet") }))]));
    $("pcBooks").replaceChildren(el("b", { textContent: t("job.books") }),
      ...(data.runbooks || []).map((book) => el("div", { className: "card wk-card job-card" },
        el("b", { textContent: t("job.rb_" + book.id) }), disturbs(book.disturbs), commands(book.script, false))));
  }

  function wire() {
    if (!$("pcForm")) return;
    $("pcForm").addEventListener("submit", (event) => {
      event.preventDefault();
      const field = $("pcForm").elements.name;
      const name = field.value.trim();
      if (!name) return;
      field.value = "";
      computerAction("/api/v1/computers", { name }, true);
    });
  }
  wire();

  global.jobViews = { box, approvals, waiting, computers };
})(window);
