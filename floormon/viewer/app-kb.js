/**
 * app-kb.js — the knowledge page: finished tickets waiting for a note on what
 * fixed them, guides IT writes and reviews, and past cases.
 *
 * Security (D19): textContent / DOM APIs and field values only.  The server
 * checks every change.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const FIELDS = [["title", 1, 120], ["keywords", 1, 300], ["symptoms", 2, 600], ["steps", 7, 3000],
    ["staff_message", 4, 1500]];

  let data = null;
  let note = null;               // {text(), bad}
  let editing = null;            // {id (0 = new), values}
  const notes = {};              // unsaved case notes, by ticket
  let sure = 0;
  let timer = 0;
  let busy = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });
  const number = (value) => "TKT-" + String(value).padStart(4, "0");

  function problem(err) {
    const code = String(err.code || err.message || "");
    for (const key of ["kb.err_" + code, "work.err_" + code]) {
      if (t(key) !== key) return t(key);
    }
    return code;
  }

  function when(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return "";
    const lang = typeof global.getLang === "function" && global.getLang() === "en" ? "en-GB" : "th-TH";
    return date.toLocaleDateString(lang, { day: "2-digit", month: "2-digit", year: "numeric" });
  }

  const query = () => ($("kbQ") ? $("kbQ").value.trim() : "");

  async function load() {
    const asked = query();
    try {
      const reply = await global.apiFetch("/api/v1/knowledge?q=" + encodeURIComponent(asked));
      if (asked !== query()) return;               // typing moved on
      data = reply.data;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  async function send(path, body, done) {
    if (busy) return false;
    busy = true;
    let ok = false;
    try {
      ({ data } = await global.apiPost("/api/v1/knowledge" + path, body || {}));
      note = { text: () => t(done), bad: false };
      ok = true;
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
    return ok;
  }

  // ── tickets waiting for a note ────────────────────────────────────────────

  function waitingCard(row) {
    const kept = (notes[row.ticket_id] = notes[row.ticket_id] || { text: "", guide: "0" });
    const text = el("textarea", { rows: 3, maxLength: 1500, value: kept.text, placeholder: t("kb.fix_hint") });
    text.setAttribute("aria-label", t("kb.fix_hint"));
    text.oninput = () => { kept.text = text.value; };
    const used = el("select", {}, el("option", { value: "0", textContent: t("kb.no_guide") }),
      ...data.guides.map((g) => el("option", { value: String(g.id), textContent: g.title })));
    used.value = kept.guide;
    used.onchange = () => { kept.guide = used.value; };
    used.setAttribute("aria-label", t("kb.guide_used"));
    return el("div", { className: "card job-card" },
      el("b", { textContent: number(row.ticket_id) + " " + row.title }), sub(t("kb.closed") + " " + when(row.closed_at)),
      text, el("div", { className: "mon-actions" }, used, button(t("kb.save_fix"), async () => {
        const ok = await send("/cases", { ticket_id: row.ticket_id, resolution: kept.text, guide_id: Number(kept.guide) }, "kb.fix_saved");
        if (ok) delete notes[row.ticket_id];
      }, "primary")));
  }

  // ── guides ────────────────────────────────────────────────────────────────

  function edit(guide) {
    editing = { id: guide ? guide.id : 0, values: Object.fromEntries(FIELDS.map(([n]) => [n, guide ? guide[n] : ""])) };
    note = null;
    draw();
  }

  function editor() {
    const inputs = FIELDS.map(([name, rows, limit]) => {
      const input = rows === 1 ? el("input", { maxLength: limit, value: editing.values[name] })
        : el("textarea", { rows, maxLength: limit, value: editing.values[name] });
      input.name = name;
      input.oninput = () => { editing.values[name] = input.value; };
      return el("label", { className: "tri-part" }, el("b", { textContent: t("kb.f_" + name) }), input);
    });
    return el("div", { className: "card job-card kb-editor" },
      el("b", { textContent: t(editing.id ? "kb.edit_guide" : "kb.new_guide") }), ...inputs,
      sub(t("kb.edit_note")),
      el("div", { className: "mon-actions" }, button(t("work.save"), async () => {
        const ok = await send("/guides" + (editing.id ? "/" + editing.id : ""), editing.values, "kb.saved");
        if (ok) { editing = null; draw(); }
      }, "primary"), button(t("floor.cancel"), () => { editing = null; draw(); })));
  }

  function guideCard(guide) {
    const reviewed = guide.status === "reviewed";
    const box = el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, pill(t(reviewed ? "kb.reviewed" : "kb.draft"), reviewed ? "ok" : "warn"),
        el("b", { textContent: "#" + guide.id + " " + guide.title })));
    if (guide.symptoms) box.append(sub(guide.symptoms));
    const details = el("details", { className: "job-script" }, el("summary", { textContent: t("kb.f_steps") }),
      el("div", { className: "kb-text", textContent: guide.steps }));
    if (guide.staff_message) {
      details.append(el("b", { textContent: t("kb.f_staff_message") }),
        el("div", { className: "kb-text", textContent: guide.staff_message }));
    }
    if (!reviewed) details.open = true;
    box.append(details, sub(reviewed ? t("kb.reviewed_by") + " " + guide.reviewed_by + " · " + when(guide.reviewed_at)
      : t("kb.draft_note")));
    const actions = el("div", { className: "mon-actions" }, button(t("kb.edit"), () => edit(guide)));
    if (data.can_review) {
      if (!reviewed) {
        actions.append(button(t("kb.review"), () => send("/guides/" + guide.id + "/review",
          { edited_at: guide.edited_at }, "kb.review_saved"), "primary"));
      }
      actions.append(button(t(sure === guide.id ? "kb.retire_sure" : "kb.retire"), () => {
        if (sure !== guide.id) { sure = guide.id; draw(); return; }
        sure = 0;
        send("/guides/" + guide.id + "/retire", {}, "kb.retired");
      }, "danger"));
    }
    box.append(actions);
    return box;
  }

  function caseCard(row) {
    const used = row.status === "reviewed";
    const box = el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, pill(t(used ? "kb.reviewed" : "kb.draft"), used ? "ok" : "warn"),
        el("b", { textContent: number(row.ticket_id) + " " + row.title })),
      el("div", { className: "kb-text", textContent: row.resolution }),
      sub([row.by, when(row.at), row.minutes === null || row.minutes === undefined ? "" : t("kb.took") + " " + row.minutes + " " + t("kb.minutes"),
        row.guide_id ? t("kb.guide_used") + " #" + row.guide_id : ""].filter(Boolean).join(" · ")),
      sub(used ? t("kb.reviewed_by") + " " + row.reviewed_by : t("kb.case_draft_note")));
    if (data.can_review) {
      box.append(el("div", { className: "mon-actions" }, button(t(used ? "kb.case_withdraw" : "kb.case_review"),
        () => send("/cases/" + row.id + "/review", { use: !used }, used ? "kb.case_withdrawn" : "kb.case_reviewed"),
        used ? "" : "primary")));
    }
    return box;
  }

  function draw() {
    const node = $("kbCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (editing) parts.push(editor());
    if (data) {
      if (data.waiting.length) parts.push(el("b", { textContent: t("kb.waiting") }), ...data.waiting.map(waitingCard));
      parts.push(el("div", { className: "mon-actions" }, el("b", { textContent: t("kb.guides") }),
        button(t("kb.new_guide"), () => edit(null))));
      parts.push(...(data.guides.length ? data.guides.map(guideCard) : [sub(t("kb.no_guides"))]));
      parts.push(el("b", { textContent: t("kb.cases") }));
      parts.push(...(data.cases.length ? data.cases.map(caseCard) : [sub(t("kb.no_cases"))]));
    }
    node.replaceChildren(...parts);
  }

  function show() {
    if (!$("kbCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    sure = 0;
    load();
  }

  if ($("kbQ")) {
    $("kbQ").addEventListener("input", () => {
      global.clearTimeout(timer);
      timer = global.setTimeout(load, 400);
    });
  }
  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.kbViews = { show };
})(window);
