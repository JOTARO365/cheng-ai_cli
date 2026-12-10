/**
 * app-accounts.js — users, departments and passwords (real sign-in only).
 *
 * Does nothing in the demo mode: app-main.js then shows the sample pages.
 * The server decides what each person may do; hiding controls here is only so
 * that nobody is offered a button that will be refused.
 * Security (D19): textContent / DOM APIs only; passwords are never kept after
 * a request and never logged.
 */
(function (global) {
  "use strict";

  const doc = global.document;
  const $ = (id) => doc.getElementById(id);
  const t = (key) => (typeof global.t === "function" ? global.t(key) : key);
  const ADMIN = ["owner", "it_admin"];
  const CONFIRM_MS = 6000;
  const LETTERS = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789";

  let confirming = "";          // user name waiting for the second click on "disable"
  let confirmTimer = null;
  let resetFor = "";
  let emailFor = "";

  function el(tag, props, ...kids) {
    const node = Object.assign(doc.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }
  const cell = (...kids) => el("td", {}, ...kids);

  function when(iso) {
    const date = new Date(iso);
    if (!iso || Number.isNaN(date.getTime())) return "";
    const lang = typeof global.getLang === "function" && global.getLang() === "en" ? "en-GB" : "th-TH";
    return date.toLocaleString(lang,
      { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  }

  /** A readable random password (no look-alike letters). */
  function temporaryPassword() {
    const out = [];
    const limit = 256 - (256 % LETTERS.length);       // every letter equally likely
    while (out.length < 14) {
      for (const byte of global.crypto.getRandomValues(new Uint8Array(32))) {
        if (byte < limit && out.length < 14) out.push(LETTERS[byte % LETTERS.length]);
      }
    }
    return out.join("");
  }

  function say(id, text, bad) {
    const node = $(id);
    if (!node) return;
    node.textContent = text;
    node.hidden = !text;
    node.classList.toggle("bad", Boolean(bad));
  }

  const fail = (id, err) => say(id, t("msg.error_prefix") + err.message, true);

  function options(select, values, label, chosen) {
    // defaultSelected: a form reset comes back to this choice, not to the first one.
    select.replaceChildren(...values.map((value) => el("option", { value, textContent: label(value),
      defaultSelected: value === chosen, selected: value === chosen })));
  }
  const roleLabel = (role) => t("acc.role_" + role);
  const deptLabel = (dept) => (dept ? t("acc.dept_" + dept) : t("acc.no_dept"));

  const mayManage = (me, role) => me.role === "owner" || (me.role === "it_admin" && !ADMIN.includes(role));

  // ── users ─────────────────────────────────────────────────────────────────

  function row(user, data) {
    const me = data.me;
    const own = user.username === me.username;
    const managed = mayManage(me, user.role);
    const name = cell(el("div", { textContent: user.name }),
      el("div", { className: "sub mono", textContent: user.username }));
    if (data.google && user.email) {
      name.append(el("div", { className: "sub", textContent: user.email + " · "
        + t(user.google_linked ? "acc.google_linked" : "acc.google_waiting") }));
    }

    const role = el("select", { disabled: own || !managed });
    role.setAttribute("aria-label", t("table.role") + " " + user.username);
    options(role, data.roles.filter((r) => r === user.role || mayManage(me, r)), roleLabel, user.role);
    const dept = el("select", { disabled: !managed });
    dept.setAttribute("aria-label", t("table.dept") + " " + user.username);
    options(dept, ["", ...data.departments], deptLabel, user.dept);

    const save = el("button", { className: "btn", type: "button", textContent: t("acc.save"), hidden: true });
    const changed = () => { save.hidden = role.value === user.role && dept.value === user.dept; };
    role.onchange = changed;
    dept.onchange = changed;
    save.onclick = () => change(user.username, { role: role.value, dept: dept.value });

    const active = user.status === "active";
    const state = cell(el("span", { className: "pill " + (active ? "ok" : "off"),
      textContent: t(active ? "status.ok" : "status.suspended") }));
    if (user.must_change) state.append(el("div", { className: "sub", textContent: t("acc.temp_pending") }));

    const actions = el("div", { className: "mon-actions" }, save);
    if (managed && !own) {
      const asking = confirming === user.username;
      const toggle = el("button", { className: active ? "btn danger" : "btn", type: "button",
        textContent: t(!active ? "acc.enable" : asking ? "acc.disable_confirm" : "acc.disable") });
      toggle.onclick = () => {
        if (!active || asking) { change(user.username, { status: active ? "disabled" : "active" }); return; }
        confirming = user.username;
        clearTimeout(confirmTimer);
        confirmTimer = setTimeout(() => { confirming = ""; users(); }, CONFIRM_MS);
        users();
      };
      const reset = el("button", { className: "btn", type: "button", textContent: t("acc.reset") });
      reset.onclick = () => openReset(user.username);
      actions.append(toggle, reset);
    }
    if (data.lan && managed && active && user.role === "dept_member") {
      const invite = el("button", { className: "btn", type: "button", textContent: t("acc.invite") });
      invite.onclick = () => makeInvite(user.username);
      actions.append(invite);
    }
    // The right to confirm or clear device MACs: only the owner gives it, to IT accounts.
    if (data.macGrants && me.role === "owner" && ["it_admin", "it_staff"].includes(user.role)) {
      const has = user.username in data.macGrants;
      const grant = el("button", { className: "btn", type: "button", textContent: t(has ? "acc.mac_revoke" : "acc.mac_grant") });
      grant.onclick = () => grantRight("mac", user.username, !has);
      actions.append(grant);
    }
    // The same for the right to edit the IP plan: a right of its own.
    if (data.ipGrants && me.role === "owner" && ["it_admin", "it_staff"].includes(user.role)) {
      const has = user.username in data.ipGrants;
      const grant = el("button", { className: "btn", type: "button", textContent: t(has ? "acc.ip_revoke" : "acc.ip_grant") });
      grant.onclick = () => grantRight("ip", user.username, !has);
      actions.append(grant);
    }
    if (data.google && (managed || (own && me.role === "owner"))) {
      const google = el("button", { className: "btn", type: "button", textContent: t("acc.google_button") });
      google.onclick = () => openEmail(user);
      actions.append(google);
    }
    return el("tr", {}, name, cell(role), cell(dept), state,
      cell(when(user.last_login)), cell(actions));
  }

  async function change(username, changes) {
    confirming = "";
    say("accMsg", "");
    try {
      await global.apiFetch("/api/v1/users/" + encodeURIComponent(username), {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(changes),
      });
    } catch (err) {
      fail("accMsg", err);
    }
    users();
  }

  function fillForm(data) {
    const form = $("addAccount");
    const role = form.elements.role;
    const dept = form.elements.dept;
    const wantedRole = role.value || "it_staff";
    const wantedDept = dept.value || "it";
    options(role, data.roles.filter((r) => mayManage(data.me, r)), roleLabel, wantedRole);
    options(dept, ["", ...data.departments], deptLabel, wantedDept);
    form.elements.email.hidden = !data.google;
  }

  async function users() {
    const body = $("accRows");
    if (!body) return;
    $("usersDemo").hidden = true;
    $("usersReal").hidden = false;
    let data;
    try {
      ({ data } = await global.apiFetch("/api/v1/users"));
    } catch (err) {
      body.replaceChildren();
      fail("accMsg", err);
      return;
    }
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    fillForm(data);
    if (data.me.role === "owner") {
      try { data.macGrants = (await global.apiFetch("/api/v1/rights/mac")).data.granted; }
      catch (err) { data.macGrants = null; }                // no device table (not PostgreSQL): no button
      try { data.ipGrants = (await global.apiFetch("/api/v1/rights/ip")).data.granted; }
      catch (err) { data.ipGrants = null; }
    }
    body.replaceChildren(...data.users.map((u) => row(u, data)));
  }

  async function grantRight(what, username, granted) {
    say("accMsg", "");
    try {
      await global.apiPut("/api/v1/rights/" + what + "/" + encodeURIComponent(username), { granted });
    } catch (err) {
      fail("accMsg", err);
      return;
    }
    say("accMsg", t("acc." + what + (granted ? "_granted" : "_revoked")) + " " + username);
    users();
  }

  async function addUser(event) {
    event.preventDefault();
    const form = $("addAccount");
    const values = Object.fromEntries(["username", "name", "role", "dept", "password", "email"]
      .map((k) => [k, form.elements[k].value]));
    say("accMsg", "");
    try {
      await global.apiPost("/api/v1/users", values);
    } catch (err) {
      fail("accMsg", err);
      return;
    }
    form.reset();
    form.elements.role.value = "it_staff";               // never keep a high role by accident
    say("accMsg", t("acc.created") + " " + values.username.trim().toLowerCase());
    users();
  }

  // ── departments ───────────────────────────────────────────────────────────

  async function departments() {
    const body = $("deptRows");
    if (!body) return;
    let data;
    try {
      ({ data } = await global.apiFetch("/api/v1/departments"));
    } catch (err) {
      body.replaceChildren(el("tr", {}, cell(t("msg.error_prefix") + err.message)));
      return;
    }
    const badge = $("mockBadge");
    if (badge) badge.hidden = true;
    body.replaceChildren(...data.departments.map((d) => el("tr", {},
      cell(deptLabel(d.code)), cell(d.code), cell(String(d.members)), cell(""))));
  }

  // ── Google address ────────────────────────────────────────────────────────

  function openEmail(user) {
    emailFor = user.username;
    $("emailWho").textContent = user.username;
    $("emailForm").elements.email.value = user.email || "";
    say("emailMsg", "");
    $("emailDialog").showModal();
  }

  async function saveEmail(event) {
    event.preventDefault();
    try {
      await global.apiFetch("/api/v1/users/" + encodeURIComponent(emailFor), {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: $("emailForm").elements.email.value }),
      });
    } catch (err) {
      fail("emailMsg", err);
      return;
    }
    $("emailDialog").close();
    users();
  }

  // ── passwords ─────────────────────────────────────────────────────────────

  /** A one-time link for this person.  Shown once; making another cancels it. */
  async function makeInvite(username) {
    say("accMsg", "");
    let data;
    try {
      ({ data } = await global.apiPost("/api/v1/users/" + encodeURIComponent(username) + "/invite", {}));
    } catch (err) {
      const key = "acc.invite_err_" + err.code;
      say("accMsg", t(key) === key ? t("msg.error_prefix") + err.message : t(key), true);
      return;
    }
    $("inviteWho").textContent = username;
    $("inviteUrl").value = data.url;
    $("inviteUntil").textContent = t("acc.invite_until") + " " + when(data.expires_at);
    say("inviteMsg", "");
    $("inviteDialog").showModal();
    $("inviteUrl").select();
  }

  async function copyInvite() {
    $("inviteUrl").select();
    try {
      await global.navigator.clipboard.writeText($("inviteUrl").value);
      say("inviteMsg", t("acc.invite_copied"));
    } catch (e) {
      say("inviteMsg", t("acc.invite_copy_by_hand"), true);
    }
  }

  function openReset(username) {
    resetFor = username;
    $("resetWho").textContent = username;
    $("resetForm").reset();
    say("resetMsg", "");
    $("resetDialog").showModal();
  }

  async function sendReset(event) {
    event.preventDefault();
    const input = $("resetForm").elements.password;
    try {
      await global.apiPost("/api/v1/users/" + encodeURIComponent(resetFor) + "/password",
        { password: input.value });
    } catch (err) {
      fail("resetMsg", err);
      return;
    }
    $("resetForm").reset();
    $("resetDialog").close();
    say("accMsg", t("acc.reset_done") + " " + resetFor);
    users();
  }

  async function changeOwn(event) {
    event.preventDefault();
    const form = $("pwForm");
    const current = form.elements.current.value;
    const next = form.elements.next.value;
    if (next !== form.elements.again.value) { say("pwMsg", t("err.password_mismatch"), true); return; }
    try {
      await global.apiPost("/api/v1/auth/password", { current, new: next });
    } catch (err) {
      fail("pwMsg", err);
      return;
    }
    form.reset();
    say("pwMsg", t("acc.password_changed"));
  }

  // ── wiring ────────────────────────────────────────────────────────────────

  function wire() {
    const add = $("addAccount");
    if (!add) return;
    add.addEventListener("submit", addUser);
    $("accRandom").onclick = () => { add.elements.password.value = temporaryPassword(); };
    $("resetRandom").onclick = () => { $("resetForm").elements.password.value = temporaryPassword(); };
    $("resetForm").addEventListener("submit", sendReset);
    $("emailForm").addEventListener("submit", saveEmail);
    $("emailCancel").onclick = () => $("emailDialog").close();
    $("resetCancel").onclick = () => { $("resetForm").reset(); $("resetDialog").close(); };
    if ($("inviteDialog")) {
      $("inviteCopy").onclick = copyInvite;
      // The link must not stay in the page after the window is closed.
      $("inviteDialog").addEventListener("close", () => { $("inviteUrl").value = ""; });
      $("inviteClose").onclick = () => $("inviteDialog").close();
    }
    $("pwOpen").onclick = () => {
      $("pwForm").reset();
      say("pwMsg", "");
      $("whoPanel").hidden = true;
      $("pwDialog").showModal();
    };
    $("pwForm").addEventListener("submit", changeOwn);
    $("pwCancel").onclick = () => { $("pwForm").reset(); $("pwDialog").close(); };
  }
  wire();

  global.accountViews = {
    /** True once the server said that real sign-in is on. */
    active: () => Boolean(global.vissanicPasswordMode),
    users, departments, temporaryPassword,
  };
})(window);
