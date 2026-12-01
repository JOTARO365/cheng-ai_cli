/**
 * tests/floormon/viewer/test_app_session.mjs — demo sign-in guard + logout (app-session.js).
 * Run: node --test tests/floormon/viewer/test_app_session.mjs
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join, dirname } from "node:path";
import vm from "node:vm";

const SRC = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..",
  "floormon", "viewer", "app-session.js"), "utf8");

/** Run app-session.js in a fake browser; returns what it did. */
function run(storedRole) {
  const store = new Map(storedRole ? [["vissanic-demo-session", storedRole]] : []);
  const replaced = [];
  const els = {
    whoName: { textContent: "" }, whoAvatar: { textContent: "" },
    logoutBtn: { handlers: {}, addEventListener(ev, fn) { this.handlers[ev] = fn; } },
  };
  const ctx = {
    sessionStorage: { getItem: k => store.get(k) ?? null, removeItem: k => store.delete(k) },
    location: { replace: url => replaced.push(url) },
    document: { readyState: "complete", getElementById: id => els[id] || null, addEventListener() {} },
    window: {},
  };
  vm.runInNewContext(SRC, ctx);
  return { store, replaced, els, ctx };
}

test("no demo session → sent to login.html", () => {
  const r = run(null);
  assert.deepEqual(r.replaced, ["login.html"]);
});

test("with session → stays, shows role in header", () => {
  const r = run("it_admin");
  assert.deepEqual(r.replaced, []);
  assert.equal(r.els.whoName.textContent, "it_admin");
  assert.equal(r.els.whoAvatar.textContent, "IT");
});

test("logout button clears the session and returns to login (replace, not push)", () => {
  const r = run("staff");
  r.els.logoutBtn.handlers.click();
  assert.equal(r.store.has("vissanic-demo-session"), false);
  assert.deepEqual(r.replaced, ["login.html"]);
});

test("blocked storage behaves as signed out (no crash)", () => {
  const replaced = [];
  vm.runInNewContext(SRC, {
    sessionStorage: { getItem() { throw new Error("blocked"); } },
    location: { replace: u => replaced.push(u) },
    document: { readyState: "complete", getElementById: () => null, addEventListener() {} }, window: {},
  });
  assert.deepEqual(replaced, ["login.html"]);
});

test("user chip opens and closes the session card", () => {
  const store = new Map([["vissanic-demo-session", "it_admin"]]);
  const docHandlers = {};
  const panel = { hidden: true };
  const btn = { attrs: {}, h: {}, addEventListener(ev, fn) { this.h[ev] = fn; }, setAttribute(k, v) { this.attrs[k] = v; } };
  const els = { whoBtn: btn, whoPanel: panel, whoMenu: { contains: () => false },
                logoutBtn: { addEventListener() {} } };
  vm.runInNewContext(SRC, {
    sessionStorage: { getItem: k => store.get(k) ?? null, removeItem: k => store.delete(k) },
    location: { replace() {} },
    document: { readyState: "complete", getElementById: id => els[id] || null,
                addEventListener: (ev, fn) => { docHandlers[ev] = fn; } },
    window: {},
  });
  btn.h.click();
  assert.equal(panel.hidden, false); assert.equal(btn.attrs["aria-expanded"], "true");
  docHandlers.keydown({ key: "Escape" });
  assert.equal(panel.hidden, true); assert.equal(btn.attrs["aria-expanded"], "false");
  btn.h.click(); docHandlers.click({ target: {} });       // click outside the menu
  assert.equal(panel.hidden, true);
});
