/**
 * app-files.js — the folders the AI may use: IT registers them, picks one file,
 * sees exactly what would be sent, asks, and applies a proposed change.
 *
 * Security (D19): file names, file text and everything the AI wrote are shown
 * with textContent only.  The server checks every path and every change.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const ASK_TIMEOUT_MS = 130000;

  let data = null;
  let note = null;               // {text(), bad}
  let busy = false;
  let sure = "";                 // the button that needs a second click
  const form = { name: "", path: "", mode: "read" };
  let open = null;               // {id, files, more} of the folder being browsed
  let chosen = null;             // {folder, path}
  let seen = null;               // the text that would be sent
  let answer = null;             // the AI's last answer
  let question = "";
  let addresses = false;
  let wantEdit = false;

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const pill = (text, look) => el("span", { className: "pill " + look, textContent: text });
  const sub = (text) => el("div", { className: "sub", textContent: text });
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick, disabled: busy });

  function problem(err) {
    const code = String(err.code || err.message || "");
    if (code.startsWith("timeout")) return t("ai.err_timeout");
    for (const prefix of ["files.err_", "work.err_", "ai.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code;
  }

  function when(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return "";
    const lang = typeof global.getLang === "function" && global.getLang() === "en" ? "en-GB" : "th-TH";
    return date.toLocaleString(lang, { dateStyle: "short", timeStyle: "short" });
  }

  /** One request at a time; a failure is shown at the top. */
  async function run(work) {
    if (busy) return;
    busy = true;
    note = null;
    draw();
    try {
      await work();
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    busy = false;
    draw();
  }

  function twice(key, work) {
    if (sure !== key) { sure = key; draw(); return; }
    sure = "";
    work();
  }

  async function load() {
    try {
      ({ data } = await global.apiFetch("/api/v1/files"));
    } catch (err) {
      note = { text: () => problem(err), bad: true };
    }
    draw();
  }

  function forget() { chosen = null; seen = null; answer = null; }

  // ── proposed changes ──────────────────────────────────────────────────────

  function diffBox(lines) {
    const box = el("pre", { className: "file-text" });
    for (const line of lines) {
      const look = line.startsWith("+") ? "diff-add" : line.startsWith("-") ? "diff-del" : line.startsWith("@@") ? "diff-at" : "";
      box.append(el("span", { className: look, textContent: line + "\n" }));
    }
    return box;
  }

  const decide = (change, decision) => run(async () => {
    ({ data } = await global.apiPost("/api/v1/files/changes/" + change.id, { decision }));
    const done = data.decided;
    const copy = data.copy;
    note = { text: () => t(done === "applied" ? "files.applied" : "files.rejected") + (copy ? " " + copy : ""), bad: false };
    seen = null;
  });

  function changeCard(change) {
    const box = el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, pill(t("files.waiting"), "warn"),
        el("b", { textContent: change.folder + " / " + change.path })),
      sub(change.by + " · " + when(change.at)),
      el("div", { className: "kb-text", textContent: change.explanation }), diffBox(change.diff));
    if (data.can_manage) {
      box.append(el("div", { className: "mon-actions" },
        button(t(sure === "apply" + change.id ? "files.apply_sure" : "files.apply"),
          () => twice("apply" + change.id, () => decide(change, "apply")), "primary"),
        button(t("files.reject"), () => decide(change, "reject"))));
    } else {
      box.append(sub(t("files.needs_admin")));
    }
    return box;
  }

  // ── folders ───────────────────────────────────────────────────────────────

  const browse = (folder) => run(async () => {
    forget();
    const reply = await global.apiFetch("/api/v1/files/folders/" + folder.id + "/files");
    open = { id: folder.id, files: reply.data.files, more: reply.data.more };
  });

  const removeFolder = (folder) => run(async () => {
    ({ data } = await global.apiPost("/api/v1/files/folders/" + folder.id + "/remove", {}));
    if (open && open.id === folder.id) { open = null; forget(); }
    note = { text: () => t("files.removed"), bad: false };
  });

  function folderCard(folder) {
    const mode = pill(t("files.mode_" + folder.mode), folder.mode === "edit" ? "warn" : "ok");
    const box = el("div", { className: "card job-card" },
      el("div", { className: "mon-actions" }, mode, el("b", { textContent: folder.name })),
      el("code", { className: "file-path", textContent: folder.path }),
      sub(t("files.added_by") + " " + folder.added_by + " · " + when(folder.added_at)));
    if (folder.problem) box.append(el("div", { className: "fe-msg bad", textContent: problem({ code: folder.problem }) }));
    const actions = el("div", { className: "mon-actions" });
    if (!folder.problem) actions.append(button(t("files.browse"), () => browse(folder), "primary"));
    if (data.can_manage) {
      actions.append(button(t(sure === "rm" + folder.id ? "files.remove_sure" : "files.remove"),
        () => twice("rm" + folder.id, () => removeFolder(folder)), "danger"));
    }
    box.append(actions);
    return box;
  }

  function addCard() {
    const field = (name, limit, hint) => {
      const input = el("input", { value: form[name], maxLength: limit, placeholder: hint });
      input.name = name;
      input.oninput = () => { form[name] = input.value; };
      return el("label", { className: "tri-part" }, el("b", { textContent: t("files.f_" + name) }), input);
    };
    const mode = el("select", { name: "mode" },
      el("option", { value: "read", textContent: t("files.mode_read") }),
      el("option", { value: "edit", textContent: t("files.mode_edit") }));
    mode.value = form.mode;
    mode.onchange = () => { form.mode = mode.value; };
    return el("div", { className: "card job-card kb-editor file-add" },
      el("b", { textContent: t("files.add_title") }), field("name", 80, t("files.name_hint")),
      field("path", 400, "D:\\Shared\\IT"),
      el("label", { className: "tri-part" }, el("b", { textContent: t("files.f_mode") }), mode),
      sub(t("files.add_note")),
      el("div", { className: "mon-actions" }, button(t("files.add"), () => run(async () => {
        ({ data } = await global.apiPost("/api/v1/files/folders", { ...form }));
        form.name = "";
        form.path = "";
        form.mode = "read";
        note = { text: () => t("files.added"), bad: false };
      }), "primary")));
  }

  // ── one file ──────────────────────────────────────────────────────────────

  function fileList(folder) {
    const box = el("div", { className: "card job-card" },
      el("b", { textContent: t("files.in_folder") + " " + folder.name }));
    if (!open.files.length) box.append(sub(t("files.none")));
    const list = el("div", { className: "file-list" });
    for (const file of open.files) {
      const mine = chosen && chosen.path === file.path;
      list.append(button(file.path + " (" + Math.max(1, Math.round(file.size / 1024)) + " KB)", () => {
        forget();
        chosen = { folder: folder.id, path: file.path };
        wantEdit = false;
        draw();
      }, mine ? "primary" : ""));
    }
    box.append(list);
    if (open.more) box.append(sub(t("files.more")));
    box.append(sub(t("files.types")));
    return box;
  }

  const look = () => run(async () => {
    answer = null;
    const reply = await global.apiPost("/api/v1/files/preview", { ...chosen, addresses });
    seen = reply.data;
  });

  const ask = () => run(async () => {
    answer = null;
    const reply = await global.apiPost("/api/v1/files/ask",
      { ...chosen, addresses, fingerprint: seen.fingerprint, question, edit: wantEdit },
      { timeoutMs: ASK_TIMEOUT_MS });
    answer = reply.data;
    if (answer.change) await load();
  });

  function tick(text, value, onchange) {
    const box = el("input", { type: "checkbox", checked: value });
    box.onchange = () => onchange(box.checked);
    return el("label", { className: "file-tick" }, box, el("span", { textContent: " " + text }));
  }

  function fileCard(folder) {
    const box = el("div", { className: "card job-card file-card" },
      el("b", { textContent: chosen.path }),
      tick(t("files.with_addresses"), addresses, (v) => { addresses = v; seen = null; draw(); }),
      el("div", { className: "mon-actions" }, button(t("files.preview"), look)));
    if (!seen) return box;
    box.append(el("b", { textContent: t("files.sends") }), el("pre", { className: "file-text file-sends", textContent: seen.text }));
    if (seen.hidden) box.append(sub(t("files.hidden") + " " + seen.hidden));
    const text = el("textarea", { rows: 3, maxLength: 1000, value: question, placeholder: t("files.question") });
    text.setAttribute("aria-label", t("files.question"));
    text.oninput = () => { question = text.value; };
    box.append(text);
    if (folder.mode === "edit") box.append(tick(t("files.want_edit"), wantEdit, (v) => { wantEdit = v; }));
    const provider = data.provider;
    if (provider.available) {
      box.append(sub(t(provider.external ? "files.goes_out" : "files.stays_here") + " " + provider.provider + " · " + provider.model),
        el("div", { className: "mon-actions" }, button(t(busy ? "files.asking" : "files.ask"), ask, "primary")));
    } else {
      box.append(el("div", { className: "fe-msg bad", textContent: problem({ code: provider.reason }) }));
    }
    if (answer) {
      box.append(el("b", { textContent: t("files.answer") }), el("div", { className: "kb-text file-answer", textContent: answer.answer }));
      if (wantEdit) box.append(sub(t(answer.change ? "files.change_above" : "files.no_change")));
    }
    return box;
  }

  function draw() {
    const node = $("fileCards");
    if (!node) return;
    const parts = [];
    if (note) parts.push(el("div", { className: "fe-msg " + (note.bad ? "bad" : "ok"), role: "status", textContent: note.text() }));
    if (data) {
      parts.push(sub(t("files.rules")));
      if (data.changes.length) parts.push(el("b", { textContent: t("files.changes") }), ...data.changes.map(changeCard));
      parts.push(el("b", { textContent: t("files.folders") }));
      parts.push(...(data.folders.length ? data.folders.map(folderCard) : [sub(t("files.no_folders"))]));
      const folder = open && data.folders.find((f) => f.id === open.id);
      if (folder) {
        parts.push(fileList(folder));
        if (chosen) parts.push(fileCard(folder));
      }
      parts.push(data.can_manage ? addCard() : sub(t("files.needs_admin")));
    }
    node.replaceChildren(...parts);
  }

  function show() {
    if (!$("fileCards")) return;
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    note = null;
    sure = "";
    load();
  }

  if (doc.addEventListener) doc.addEventListener("vissanic:langchange", draw);

  global.fileViews = { show };
})(window);
