/**
 * T-76: what the service worker may keep.  Run: node --test tests/floormon/viewer/test_pwa.mjs
 */
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";

const require = createRequire(import.meta.url);
const { keepable, CACHE, SHELL, VERSION } = require("../../../floormon/viewer/pwa-rules.js");
const O = "http://127.0.0.1:8785";

test("static files of the viewer are kept", () => {
  for (const p of ["/viewer/app.css", "/viewer/app-main.js", "/viewer/fonts/ibm-plex-mono-latin-400.woff2", "/viewer/img/icon.svg",
                   "/viewer/manifest.webmanifest", "/viewer/app.html", "/viewer/login.html", "/viewer/i18n/th.json", "/viewer/i18n/en.json"]) {
    assert.equal(keepable(O + p, "GET", O), true, p);
  }
});

test("the API, approvals, sign-in, uploads and sockets are never kept", () => {
  for (const p of ["/api/v1/tickets", "/viewer/api/v1/auth/me", "/approve/abc", "/viewer/approve/abc", "/auth/login", "/ws", "/ingest/x", "/r/station1", "/loc/outlet",
                   "/floors/ground.json", "/viewer/floors/x.json", "/api/v1/approvals/abc.js", "/viewer/ws/app.js"]) {
    assert.equal(keepable(O + p, "GET", O), false, p);
  }
});

test("only a plain GET of our own origin without query or fragment", () => {
  assert.equal(keepable(O + "/viewer/app.css", "POST", O), false);
  assert.equal(keepable(O + "/viewer/app.css", "PUT", O), false);
  assert.equal(keepable(O + "/viewer/app.css?token=abc", "GET", O), false);
  assert.equal(keepable(O + "/viewer/app.css#x", "GET", O), false);
  assert.equal(keepable("https://evil.example/viewer/app.css", "GET", O), false);
  assert.equal(keepable("not a url", "GET", O), false);
  assert.equal(keepable(O + "/viewer/i18n/secret.json", "GET", O), false);
  assert.equal(keepable(O + "/other/app.css", "GET", O), false);
  assert.equal(keepable(O + "/viewer/data.json", "GET", O), false);
});

test("the cache name carries the version so a bump deletes the old copies", () => {
  assert.equal(CACHE, "vissanix-static-" + VERSION);
  const sw = readFileSync(new URL("../../../floormon/viewer/sw.js", import.meta.url), "utf8");
  assert.match(sw, /name\.startsWith\("vissanix-"\) && name !== CACHE/);
  assert.match(sw, /if \(!keepable\(/);                       // anything not allowed is left to the browser
});

test("the shell list names only files that exist and none of them is an API path", () => {
  for (const f of SHELL) {
    readFileSync(new URL("../../../floormon/viewer/" + f, import.meta.url));
    assert.equal(keepable(O + "/viewer/" + f, "GET", O), true, f);
  }
});

test("the page registers the worker only in a secure context and survives a failure", () => {
  const js = readFileSync(new URL("../../../floormon/viewer/pwa.js", import.meta.url), "utf8");
  assert.match(js, /isSecureContext/);
  assert.match(js, /\.catch\(/);
  assert.doesNotMatch(js, /innerHTML|eval\(|document\.write/);
});
