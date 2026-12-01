/**
 * app-profile.js — what the system keeps about the person who reported a ticket,
 * so the AI need not be told again.  IT writes a note, leaves entries out or
 * switches it off here; the text that goes to the AI is shown by app-triage.js.
 * Security (D19): shown with textContent or as a field value, never as markup.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const button = (text, onclick, look) =>
    el("button", { className: "btn" + (look ? " " + look : ""), type: "button", textContent: text, onclick });

  function problem(err) {
    const code = String(err.code || err.message || "");
    for (const prefix of ["prof.err_", "work.err_"]) {
      if (t(prefix + code) !== prefix + code) return t(prefix + code);
    }
    return code;
  }

  /** The profile part of a ticket's window.  *changed* is called after a save. */
  function box(row, changed) {
    const url = "/api/v1/tickets/" + row.ticket_id + "/profile";
    const node = el("div", {});
    let data = null;
    let typed = null;              // the note as edited
    let failed = null;
    let busy = false;
    let open = false;
    let gone = false;

    async function save(change) {
      if (busy) return;
      busy = true;
      failed = null;
      redraw();
      try {
        ({ data } = await global.apiPost(url, change));
        if ("note" in change) typed = null;
      } catch (err) {
        failed = err;
      }
      busy = false;
      if (gone) return;
      redraw();
      if (!failed && changed) changed();
    }

    const done = (item) => [
      item.note ? t("prof.fix") + " " + item.note : "",
      item.sent ? t("prof.sent") + " " + item.sent : "",
      item.work.length ? t("prof.work") + " " + item.work.map((id) => t("tri.a_" + id)).join(", ") : "",
    ].filter(Boolean).join(" · ");

    function entry(item) {
      const toggle = button(t(item.hidden ? "prof.show" : "prof.hide"),
        () => save(item.hidden ? { show: item.ticket_id } : { hide: item.ticket_id }));
      toggle.disabled = busy;
      return el("li", { className: item.hidden ? "sub" : "" },
        el("span", { textContent: [item.closed, item.title, done(item)].filter(Boolean).join(" · ")
          + (item.hidden ? " (" + t("prof.left_out") + ")" : "") + " " }), toggle);
    }

    function redraw() {
      if (!data || !data.has) { node.replaceChildren(); return; }
      const inside = el("details", { className: "tri-box", open });
      inside.ontoggle = () => { open = inside.open; };
      inside.append(el("summary", { textContent: t("prof.title") + (data.use ? "" : " — " + t("prof.off")) }));
      if (data.damaged) {
        inside.append(el("div", { className: "fe-msg bad", textContent: t("prof.err_profile_damaged") }));
      }
      if (failed) inside.append(el("div", { className: "fe-msg bad", textContent: problem(failed) }));
      const use = el("input", { type: "checkbox", checked: data.use, disabled: busy || data.damaged });
      use.onchange = () => save({ use: use.checked });
      const note = el("textarea", { rows: 3, maxLength: 500, value: typed === null ? data.note : typed,
        placeholder: t("prof.note_hint") });
      note.oninput = () => { typed = note.value; };
      const keep = button(t("prof.save"), () => save({ note: note.value }));
      keep.disabled = busy || data.damaged;
      inside.append(el("div", { className: "sub", textContent: t("prof.about") }),
        el("label", { className: "wk-check" }, use, el("span", { textContent: t("prof.use") })),
        data.dept ? el("div", { textContent: t("prof.dept") + " " + data.dept }) : "",
        el("label", { className: "tri-part" }, el("b", { textContent: t("prof.note") }), note),
        el("div", { className: "mon-actions" }, keep),
        el("b", { textContent: t("prof.entries") }),
        data.entries.length ? el("ul", {}, ...data.entries.map(entry))
          : el("div", { className: "sub", textContent: t("prof.none") }));
      node.replaceChildren(inside);
    }

    async function load() {
      try {
        ({ data } = await global.apiFetch(url));
      } catch (err) {
        return;                    // no profiles here: the window works without them
      }
      if (!gone) redraw();
    }
    load();

    return { node, redraw, close: () => { gone = true; } };
  }

  global.profileViews = { box };
})(window);
