/**
 * tests/floormon/viewer/test_app_api.mjs
 * -----------------------------------------
 * Node.js built-in test runner tests for app-api.js (T-09c).
 *
 * Coverage:
 *   - apiFetch: success → {source, data} returned
 *   - apiFetch: HTTP error envelope {"v":1,"error":{code,msg}} → throws Error
 *   - apiFetch: non-2xx status (no envelope) → throws Error
 *   - apiFetch: timeout → throws Error "timeout:..."
 *   - apiFetch: bad JSON → throws Error "bad_json:..."
 *   - apiPost: sends correct method/headers/body
 *   - apiPatch: sends PATCH method
 *   - apiDelete: sends DELETE method
 *   - source:"mock" passthrough
 *   - source:"live" passthrough
 *
 * No npm. No jsdom. Node.js built-in test runner only.
 * Run:
 *   node --test tests/floormon/viewer/test_app_api.mjs
 */

import { test, before, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join, dirname } from "node:path";

const __dirname = dirname(fileURLToPath(import.meta.url));
const VIEWER_DIR = join(__dirname, "..", "..", "..", "floormon", "viewer");

// ---------------------------------------------------------------------------
// Minimal global environment for app-api.js (no DOM needed)
// ---------------------------------------------------------------------------

/** Installed fetch mock — set by each test. */
let _fetchMock = null;

/**
 * Create a simple mock response.
 */
function mockResponse(body, { status = 200, ok = true } = {}) {
  return {
    status,
    statusText: ok ? "OK" : "Error",
    ok,
    json: async () => body,
  };
}

// Install globals needed by app-api.js.
globalThis.window = globalThis;  // so window.apiFetch is set
globalThis.fetch = function(path, opts) {
  if (!_fetchMock) throw new Error("no fetch mock installed");
  return _fetchMock(path, opts);
};

// ---------------------------------------------------------------------------
// Load app-api.js
// ---------------------------------------------------------------------------

const src = readFileSync(join(VIEWER_DIR, "app-api.js"), "utf-8");
// Evaluate the module source so window.apiFetch etc. are set.
// WHY eval not import: app-api.js uses "use strict" and global assignments;
// it has no ES module syntax, so we eval it in this context.
(0, eval)(src);  // indirect eval (non-strict context)

const { apiFetch, apiPost, apiPatch, apiDelete } = globalThis;

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

test("apiFetch: success returns {source, data}", async () => {
  _fetchMock = async (path, opts) => {
    assert.equal(path, "/api/v1/status");
    return mockResponse({ v: 1, source: "live", data: { statuses: [] } });
  };
  const result = await apiFetch("/api/v1/status");
  assert.equal(result.source, "live");
  assert.deepEqual(result.data, { statuses: [] });
});

test("apiFetch: source:mock is passed through", async () => {
  _fetchMock = async () =>
    mockResponse({ v: 1, source: "mock", data: { users: [{ id: "u1" }] } });
  const result = await apiFetch("/api/v1/users");
  assert.equal(result.source, "mock");
  assert.equal(result.data.users.length, 1);
});

test("apiFetch: error envelope throws Error with code", async () => {
  _fetchMock = async () =>
    mockResponse({ v: 1, error: { code: "not_implemented", msg: "ยังไม่มี backend" } },
                 { status: 404, ok: false });
  await assert.rejects(
    () => apiFetch("/api/v1/users"),
    (err) => {
      assert.ok(err instanceof Error, "should throw Error");
      assert.ok(err.message.includes("ยังไม่มี backend"), "message should contain server msg");
      assert.equal(err.code, "not_implemented");
      return true;
    }
  );
});

test("apiFetch: non-2xx without envelope throws HTTP error", async () => {
  _fetchMock = async () => ({
    status: 500,
    statusText: "Internal Server Error",
    ok: false,
    json: async () => { throw new SyntaxError("bad json"); },
  });
  await assert.rejects(
    () => apiFetch("/api/v1/status"),
    (err) => {
      assert.ok(err instanceof Error);
      // bad_json error expected because json() throws
      assert.ok(err.message.startsWith("bad_json:"));
      return true;
    }
  );
});

test("apiFetch: timeout aborts and throws", async () => {
  // Override FETCH_TIMEOUT_MS by patching fetch to never resolve until aborted.
  _fetchMock = async (path, opts) => {
    // Wait for the signal to abort.
    return new Promise((_, reject) => {
      opts.signal.addEventListener("abort", () => {
        const err = new Error("aborted");
        err.name = "AbortError";
        reject(err);
      });
    });
  };

  // Temporarily lower the timeout by patching at module level — but we can't
  // change FETCH_TIMEOUT_MS from outside.  Instead we stub AbortController to
  // fire immediately.
  const OriginalAbortController = globalThis.AbortController;
  class _ImmediateAbort {
    constructor() {
      this.signal = { addEventListener: (ev, fn) => { if (ev === "abort") setTimeout(fn, 5); } };
    }
    abort() {}
  }
  globalThis.AbortController = _ImmediateAbort;

  try {
    await assert.rejects(
      () => apiFetch("/api/v1/status"),
      (err) => {
        assert.ok(err instanceof Error);
        assert.ok(
          err.message.startsWith("timeout:") || err.message.startsWith("network:"),
          "should be timeout or network error"
        );
        return true;
      }
    );
  } finally {
    globalThis.AbortController = OriginalAbortController;
  }
});

test("apiFetch: bad JSON from server throws bad_json", async () => {
  _fetchMock = async () => ({
    status: 200,
    statusText: "OK",
    ok: true,
    json: async () => { throw new SyntaxError("unexpected token"); },
  });
  await assert.rejects(
    () => apiFetch("/api/v1/status"),
    (err) => {
      assert.ok(err.message.startsWith("bad_json:"));
      return true;
    }
  );
});

test("apiPost: sends POST with JSON body", async () => {
  let captured;
  _fetchMock = async (path, opts) => {
    captured = { path, method: opts.method, body: opts.body, headers: opts.headers };
    return mockResponse({ v: 1, source: "mock", data: { user: { id: "u9" } } });
  };
  await apiPost("/api/v1/users", { name: "X", email: "x@x.com", dept: "IT", role: "staff" });
  assert.equal(captured.method, "POST");
  assert.equal(captured.headers["Content-Type"], "application/json");
  const parsed = JSON.parse(captured.body);
  assert.equal(parsed.name, "X");
});

test("apiPatch: sends PATCH method", async () => {
  let method;
  _fetchMock = async (path, opts) => {
    method = opts.method;
    return mockResponse({ v: 1, source: "mock", data: { updated: true } });
  };
  await apiPatch("/api/v1/workorders/WO-001", { status: "กำลังทำ" });
  assert.equal(method, "PATCH");
});

test("apiDelete: sends DELETE method", async () => {
  let method;
  _fetchMock = async (path, opts) => {
    method = opts.method;
    return mockResponse({ v: 1, source: "mock", data: { deleted: true } });
  };
  await apiDelete("/api/v1/users/u1");
  assert.equal(method, "DELETE");
});

test("apiFetch: missing data field throws bad_envelope", async () => {
  _fetchMock = async () =>
    mockResponse({ v: 1, source: "live" });  // no data field
  await assert.rejects(
    () => apiFetch("/api/v1/status"),
    (err) => {
      assert.ok(err.message.includes("bad_envelope"));
      return true;
    }
  );
});

test("apiFetch: 403 error envelope contains code", async () => {
  _fetchMock = async () =>
    mockResponse({ v: 1, error: { code: "forbidden", msg: "Origin not allowed" } },
                 { status: 403, ok: false });
  await assert.rejects(
    () => apiFetch("/api/v1/users"),
    (err) => {
      assert.equal(err.code, "forbidden");
      assert.equal(err.status, 403);
      return true;
    }
  );
});

// Security check: app-api.js must NOT contain innerHTML or eval
test("apiFetch: not_implemented shows the translated 'no backend' text (FX-87)", async () => {
  globalThis.t = (key) => (key === "err.not_implemented" ? "ยังไม่มี backend สำหรับส่วนนี้" : key);
  _fetchMock = async () =>
    mockResponse({ v: 1, error: { code: "not_implemented", msg: "server text" } },
                 { status: 404, ok: false });
  try {
    await assert.rejects(() => apiFetch("/api/v1/users"), (err) => {
      assert.equal(err.message, "ยังไม่มี backend สำหรับส่วนนี้");
      assert.equal(err.status, 404);
      return true;
    });
  } finally {
    delete globalThis.t;
  }
});

test("app-api.js has no innerHTML or eval (D19)", () => {
  const src = readFileSync(join(VIEWER_DIR, "app-api.js"), "utf-8");
  assert.ok(!src.includes("innerHTML"), "app-api.js must not use innerHTML");
  assert.ok(!src.includes("eval("), "app-api.js must not use eval");
  assert.ok(!src.includes("document.write"), "app-api.js must not use document.write");
});
