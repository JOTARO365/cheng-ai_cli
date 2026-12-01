/**
 * tests/floormon/viewer/test_i18n.mjs
 * ------------------------------------
 * Unit tests for floormon/viewer/i18n.js (T-09d).
 *
 * Coverage:
 *   - t() returns Thai string in default (th) mode
 *   - t() returns English string after setLang("en")
 *   - t() falls back to Thai when key missing in English + console.warn fired
 *   - t() returns raw key when key missing from ALL dicts
 *   - t() substitutes {vars} and HTML-escapes them (D19: no markup injection)
 *   - setLang() persists to localStorage (try/catch — blocked storage is safe)
 *   - getLang() returns current language
 *   - applyI18n() sets textContent on [data-i18n] elements (not innerHTML)
 *   - applyI18n() sets html[lang] attribute
 *   - applyI18n() updates placeholder attributes via [data-i18n-placeholder]
 *   - _i18nSetData() lets tests inject dictionaries
 *
 * Run:
 *   node --test tests/floormon/viewer/test_i18n.mjs
 */

import { test, describe } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join, dirname } from "node:path";
import vm from "node:vm";

const __dirname = dirname(fileURLToPath(import.meta.url));
const VIEWER_DIR = join(__dirname, "..", "..", "..", "floormon", "viewer");
const SRC = readFileSync(join(VIEWER_DIR, "i18n.js"), "utf8");

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/**
 * Run i18n.js in a fresh vm context with fake browser globals.
 * Returns the context (window-equivalent) so tests can call t(), setLang() etc.
 */
function makeCtx({ storedLang = null, blockStorage = false } = {}) {
  const store = new Map();
  if (storedLang) store.set("vissanic-lang", storedLang);

  const warned = [];
  const domEls = new Map();
  const htmlEl = { lang: "", setAttribute() {} };
  const ctx = {
    window: undefined,  // set below after vm.createContext
    document: {
      readyState: "complete",
      documentElement: htmlEl,
      querySelectorAll(sel) {
        const matches = [];
        for (const [, el] of domEls) {
          if (sel === "[data-i18n]" && el._i18n) matches.push(el);
          if (sel === "[data-i18n-placeholder]" && el._i18nPh) matches.push(el);
          if (sel === "[data-i18n-aria]" && el._i18nAr) matches.push(el);
        }
        return matches;
      },
      addEventListener(ev, fn) { if (ev === "DOMContentLoaded") fn(); },
    },
    localStorage: blockStorage
      ? { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } }
      : {
          getItem: k => store.get(k) ?? null,
          setItem: (k, v) => store.set(k, v),
        },
    console: { warn: (...a) => warned.push(a.join(" ")), log() {} },
  };
  ctx.window = ctx;  // window === globalThis in browser
  vm.runInNewContext(SRC, ctx);
  return { ctx, store, warned, domEls, htmlEl };
}

/**
 * Add a [data-i18n] element to domEls.
 */
function addEl(domEls, id, key) {
  domEls.set(id, {
    _i18n: true,
    textContent: "",
    getAttribute(a) { return a === "data-i18n" ? key : null; },
  });
}

/**
 * Add a [data-i18n-placeholder] element to domEls.
 */
function addPhEl(domEls, id, key) {
  const el = {
    _i18nPh: true,
    placeholder: "",
    getAttribute(a) { return a === "data-i18n-placeholder" ? key : null; },
    setAttribute(a, v) { if (a === "placeholder") el.placeholder = v; },
  };
  domEls.set(id, el);
  return el;
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("t() — basic lookups", () => {
  test("default language is Thai", () => {
    const { ctx } = makeCtx();
    assert.equal(ctx.getLang(), "th");
  });

  test("t() returns Thai value for default lang", () => {
    const { ctx } = makeCtx();
    ctx._i18nSetData({ "foo": "สวัสดี" }, { "foo": "Hello" });
    assert.equal(ctx.t("foo"), "สวัสดี");
  });

  test("t() returns English value after setLang('en')", () => {
    const { ctx } = makeCtx();
    ctx._i18nSetData({ "foo": "สวัสดี" }, { "foo": "Hello" });
    ctx.setLang("en");
    assert.equal(ctx.t("foo"), "Hello");
  });

  test("setLang rejects invalid value → stays Thai", () => {
    const { ctx } = makeCtx();
    ctx.setLang("fr");
    assert.equal(ctx.getLang(), "th");
  });
});

describe("t() — fallback behaviour", () => {
  test("missing EN key falls back to Thai value", () => {
    const { ctx } = makeCtx();
    ctx._i18nSetData({ "only.th": "ไทยเท่านั้น" }, {});
    ctx.setLang("en");
    assert.equal(ctx.t("only.th"), "ไทยเท่านั้น");
  });

  test("missing EN key fires console.warn", () => {
    const { ctx, warned } = makeCtx();
    ctx._i18nSetData({ "only.th": "ค่า" }, {});
    ctx.setLang("en");
    ctx.t("only.th");
    assert.ok(warned.some(w => w.includes("only.th")), "console.warn should include the missing key");
  });

  test("missing TH key does NOT warn (Thai is default)", () => {
    const { ctx, warned } = makeCtx();
    ctx._i18nSetData({ "foo": "bar" }, { "foo": "bar" });
    // Key "other" missing from both; calling in th mode
    ctx.t("other");
    assert.equal(warned.length, 0, "no warn for TH missing key");
  });

  test("key missing from all dicts returns the raw key", () => {
    const { ctx } = makeCtx();
    ctx._i18nSetData({}, {});
    assert.equal(ctx.t("not.found"), "not.found");
  });
});

describe("t() — variable substitution", () => {
  test("substitutes {var} placeholders", () => {
    const { ctx } = makeCtx();
    ctx._i18nSetData({ "msg": "Hello {name}" }, { "msg": "Hello {name}" });
    assert.equal(ctx.t("msg", { name: "World" }), "Hello World");
  });

  test("HTML-escapes < > & in substituted values (D19 — no markup injection)", () => {
    const { ctx } = makeCtx();
    ctx._i18nSetData({ "msg": "value: {v}" }, { "msg": "value: {v}" });
    const result = ctx.t("msg", { v: "<script>alert(1)</script>" });
    assert.ok(!result.includes("<script>"), "must not contain raw <script>");
    assert.ok(result.includes("&lt;script&gt;"), "must HTML-escape <>");
  });

  test("HTML-escapes & in substituted values", () => {
    const { ctx } = makeCtx();
    ctx._i18nSetData({ "msg": "{v}" }, { "msg": "{v}" });
    assert.equal(ctx.t("msg", { v: "a&b" }), "a&amp;b");
  });

  test("HTML-escapes quotes in substituted values", () => {
    const { ctx } = makeCtx();
    ctx._i18nSetData({ "msg": "{v}" }, { "msg": "{v}" });
    assert.ok(ctx.t("msg", { v: '"quoted"' }).includes("&quot;"));
  });

  test("missing var key in vars map replaced with empty string", () => {
    const { ctx } = makeCtx();
    ctx._i18nSetData({ "msg": "x {missing} y" }, {});
    // vars provided but does not contain 'missing' key → replaced with ""
    assert.equal(ctx.t("msg", {}), "x  y");
  });

  test("no vars argument leaves placeholders unchanged", () => {
    const { ctx } = makeCtx();
    ctx._i18nSetData({ "msg": "x {ph} y" }, {});
    // When vars not provided, placeholder stays as-is.
    assert.equal(ctx.t("msg"), "x {ph} y");
  });
});

describe("setLang() — localStorage persistence", () => {
  test("setLang('en') persists to localStorage", () => {
    const { ctx, store } = makeCtx();
    ctx.setLang("en");
    assert.equal(store.get("vissanic-lang"), "en");
  });

  test("setLang('th') persists to localStorage", () => {
    const { ctx, store } = makeCtx();
    ctx.setLang("en");
    ctx.setLang("th");
    assert.equal(store.get("vissanic-lang"), "th");
  });

  test("initialises to 'en' when localStorage has en", () => {
    const { ctx } = makeCtx({ storedLang: "en" });
    assert.equal(ctx.getLang(), "en");
  });

  test("initialises to 'th' when localStorage has th", () => {
    const { ctx } = makeCtx({ storedLang: "th" });
    assert.equal(ctx.getLang(), "th");
  });

  test("blocked localStorage does not throw on setLang()", () => {
    const { ctx } = makeCtx({ blockStorage: true });
    // Must not throw.
    ctx.setLang("en");
    assert.equal(ctx.getLang(), "en");
  });

  test("blocked localStorage does not throw on init", () => {
    // Should not throw even if localStorage.getItem throws.
    assert.doesNotThrow(() => makeCtx({ blockStorage: true }));
  });
});

describe("applyI18n() — DOM updates", () => {
  test("sets textContent (not innerHTML) on [data-i18n] elements", () => {
    const { ctx, domEls } = makeCtx();
    ctx._i18nSetData({ "foo": "สวัสดี" }, { "foo": "Hello" });
    addEl(domEls, "el1", "foo");
    ctx.applyI18n();
    assert.equal(domEls.get("el1").textContent, "สวัสดี");
    // innerHTML should NOT exist on the element (never set by applyI18n).
    assert.equal(domEls.get("el1").innerHTML, undefined);
  });

  test("updates html[lang] attribute to 'th'", () => {
    const { ctx, htmlEl } = makeCtx();
    ctx.setLang("th");
    assert.equal(htmlEl.lang, "th");
  });

  test("updates html[lang] attribute to 'en'", () => {
    const { ctx, htmlEl } = makeCtx();
    ctx.setLang("en");
    assert.equal(htmlEl.lang, "en");
  });

  test("updates placeholder on [data-i18n-placeholder] elements", () => {
    const { ctx, domEls } = makeCtx();
    ctx._i18nSetData({ "ph.key": "คำถาม…" }, { "ph.key": "Question…" });
    const el = addPhEl(domEls, "ph1", "ph.key");
    ctx.applyI18n();
    assert.equal(el.placeholder, "คำถาม…");
  });

  test("applyI18n() switches language on [data-i18n] elements", () => {
    const { ctx, domEls } = makeCtx();
    ctx._i18nSetData({ "foo": "ไทย" }, { "foo": "English" });
    addEl(domEls, "el1", "foo");
    ctx.setLang("th");
    assert.equal(domEls.get("el1").textContent, "ไทย");
    ctx.setLang("en");
    assert.equal(domEls.get("el1").textContent, "English");
  });
});
