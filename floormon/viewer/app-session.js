/**
 * app-session.js — sign-in guard, user menu and logout for app.html.
 *
 * The server says which sign-in it uses (GET /api/v1/auth/mode):
 *   password  the session is a cookie the server checks (GET /api/v1/auth/me);
 *             this file only shows who is signed in and sends others to login.html.
 *   demo      no real sign-in: login.html records the chosen role in
 *             sessionStorage (per tab) and this file checks for that record.
 */
(function () {
  "use strict";
  const KEY = "vissanic-demo-session";
  const LOGIN = "login.html";
  const IT_ROLES = ["owner", "it_admin", "it_staff"];

  function readRole() {
    try { return sessionStorage.getItem(KEY); } catch (e) { return null; }
  }

  const byId = (id) => document.getElementById(id);
  function setText(id, text) {
    const el = byId(id);
    if (el) el.textContent = text;                             // textContent only (D19)
  }

  function ready(fn) {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", fn);
    else fn();
  }

  // User menu: the chip toggles the card; Esc or a click outside closes it.
  function wireMenu() {
    const btn = byId("whoBtn");
    const panel = byId("whoPanel");
    const menu = byId("whoMenu");
    if (!btn || !panel) return;
    const setOpen = (open) => {
      panel.hidden = !open;
      btn.setAttribute("aria-expanded", String(open));
      if (open) { const out = byId("logoutBtn"); if (out && out.focus) out.focus(); }
    };
    btn.addEventListener("click", () => setOpen(panel.hidden));
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !panel.hidden) { setOpen(false); if (btn.focus) btn.focus(); }
    });
    document.addEventListener("click", (e) => {
      if (!panel.hidden && menu && !menu.contains(e.target)) setOpen(false);
    });
  }

  function wire(name, role, avatar, since, logout) {
    setText("whoName", name);
    setText("whoRole", role);
    setText("whoAvatar", avatar);
    setText("whoSince", String(since.getHours()).padStart(2, "0") + ":" +
      String(since.getMinutes()).padStart(2, "0"));
    const out = byId("logoutBtn");
    if (out) out.addEventListener("click", logout);
    wireMenu();
  }

  const initials = (role, name) => (role === "it_admin" ? "IT" : name.slice(0, 2).toUpperCase());

  // ── demo mode ─────────────────────────────────────────────────────────────

  function demo() {
    const role = readRole();
    if (!role) { location.replace(LOGIN); return; }
    const logout = () => {
      try { sessionStorage.removeItem(KEY); } catch (e) { /* storage blocked: still leave */ }
      location.replace(LOGIN);   // replace: the back button must not reopen the app
    };
    window.vissanicLogout = logout;
    ready(() => wire(role, role, initials(role, role), new Date(), logout));
  }

  // ── password mode ─────────────────────────────────────────────────────────

  async function password() {
    window.vissanicPasswordMode = true;
    let me = null;
    try {
      const reply = await fetch("/api/v1/auth/me", { cache: "no-store" });
      if (reply.ok) me = (await reply.json()).data;
    } catch (e) { /* server unreachable: treated as signed out */ }
    if (!me || me.must_change) {
      // A scanned QR code: remember which device it was, so signing in leads there (the address holds no data).
      const scan = /^#d=[A-Za-z0-9_.:-]{1,64}$/.exec(location.hash || "");
      try { if (scan) sessionStorage.setItem("vissanix-scan", scan[0]); } catch (e) { /* storage blocked: sign in leads to the map */ }
      location.replace(LOGIN);
      return;
    }

    const logout = async () => {
      try {
        await fetch("/api/v1/auth/logout", { method: "POST" });
      } finally {
        location.replace(LOGIN);
      }
    };
    window.vissanicLogout = logout;
    ready(() => {
      document.documentElement.dataset.role = me.role;     // app.css hides what the role cannot use
      wire(me.name, me.role, initials(me.role, me.name), new Date(me.since), logout);
      const t = (key) => (typeof window.t === "function" ? window.t(key) : key);
      const label = (id, key) => {
        const el = byId(id);
        if (!el) return;
        el.setAttribute("data-i18n", key);                  // follows a language switch
        el.textContent = t(key);
      };
      label("whoRole", "acc.role_" + me.role);
      label("whoKind", "acc.session");
      label("whoLogin", "acc.login_password");
      const change = byId("pwOpen");
      if (change) change.hidden = false;
      // Department staff get the page where they report problems; guests only chat.
      const none = byId("noAccess");
      if (none) none.hidden = me.role !== "guest";
      if (me.role === "dept_member" && window.showView) window.showView("v-my");
      if (window.accountViews) {
        const shown = document.querySelector(".view:not([hidden])");
        if (shown && shown.id === "v-users") window.accountViews.users();
        if (shown && shown.id === "v-dept") window.accountViews.departments();
      }
    });
  }

  if (typeof fetch !== "function") { demo(); return; }
  fetch("/api/v1/auth/mode", { cache: "no-store" })
    .then((reply) => (reply.ok ? reply.json() : null))
    .catch(() => null)
    .then((body) => (body && body.data && body.data.mode === "password" ? password() : demo()));
})();
