/**
 * pwa.js — registers the service worker and sets kiosk mode.  Both are optional: if either fails the page works as before.
 *   ?kiosk=1   hides the side menus (a wall display); the choice is kept in sessionStorage for this tab only.
 */
(function (global) {
  "use strict";
  const doc = global.document;

  function kiosk() {
    let on = false;
    try {
      const q = new URLSearchParams(global.location.search).get("kiosk");
      if (q === "1") global.sessionStorage.setItem("vissanix-kiosk", "1");
      if (q === "0") global.sessionStorage.removeItem("vissanix-kiosk");
      on = global.sessionStorage.getItem("vissanix-kiosk") === "1";
    } catch (e) { on = false; }
    if (on) doc.documentElement.dataset.kiosk = "1";
  }

  function register() {
    if (!("serviceWorker" in global.navigator) || !global.isSecureContext) return;       // http on another machine: no worker, the site still works
    global.addEventListener("load", () => {
      global.navigator.serviceWorker.register("sw.js", { scope: "./" }).catch(() => { /* the page works without it */ });
    });
  }

  function onLogout() {
    const out = doc.getElementById("logoutBtn");
    if (out) out.addEventListener("click", () => {
      const c = global.navigator.serviceWorker && global.navigator.serviceWorker.controller;
      if (c) c.postMessage("logout");
    });
  }

  kiosk();
  register();
  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", onLogout); else onLogout();
})(window);
