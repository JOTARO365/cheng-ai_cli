/**
 * pwa-rules.js — what the service worker may keep.  Plain functions so a test can run them without a browser.
 *
 * The rule (SECURITY §3, T-76): only static files of the viewer are kept.  An answer of the API, the approval pages, the sign-in, anything with a
 * query string or a sign of a person's data, and anything that is not a GET of our own origin is never kept.  The one planned exception, the
 * work order of the signed-in person (T-26), is not built here.
 */
(function (root) {
  "use strict";

  const VERSION = "v1";                                      // bump it and the old copies are deleted when the new worker starts
  const CACHE = "vissanix-static-" + VERSION;
  const STATIC_EXT = /\.(?:js|css|woff2|svg|png|webmanifest)$/;
  const PAGES = /\/viewer\/(?:app|login|index)\.html$/;
  const NEVER = /\/(?:api|approve|auth|ws|ingest|r|loc|floors)(?:\/|$)/;
  const SHELL = ["app.html", "app.css", "viewer.css", "app-main.js", "app-api.js", "i18n.js", "app-session.js", "manifest.webmanifest", "img/icon.svg"];

  function keepable(url, method, origin) {
    if (method !== "GET") return false;
    let u;
    try { u = new URL(url, origin); } catch (e) { return false; }
    if (u.origin !== origin || u.search || u.hash) return false;
    if (!u.pathname.startsWith("/viewer/") || NEVER.test(u.pathname.slice("/viewer".length))) return false;
    return STATIC_EXT.test(u.pathname) || PAGES.test(u.pathname) || /\/viewer\/i18n\/(?:th|en)\.json$/.test(u.pathname);
  }

  const api = { VERSION, CACHE, SHELL, keepable };
  root.PwaRules = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof self !== "undefined" ? self : globalThis);
