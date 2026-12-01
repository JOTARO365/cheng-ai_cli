/**
 * app-api.js — Single fetch point for all /api/v1 calls (T-09c).
 *
 * Every card or section in the app goes through this module.
 * Returns {source, data} on success; throws an Error on failure.
 *
 * WHY single module: centralises timeout, error normalisation, and the
 * "source:mock" banner flag so individual cards need no fetch logic.
 *
 * Security (D19): all text received from the server must be inserted via
 * textContent only — this module does not touch the DOM; that is the
 * caller's responsibility.
 *
 * @module app-api
 */

"use strict";

/** Milliseconds before a fetch is aborted (D19: no hanging requests). */
const FETCH_TIMEOUT_MS = 10000;

/**
 * Translated text for an error code, or the fallback when i18n.js has no entry.
 * @param {string} code      error code, looked up as "err.<code>"
 * @param {string} fallback  used when there is no translation
 */
function _errText(code, fallback) {
  if (typeof window.t !== "function") return fallback;
  const key = "err." + code;
  const val = window.t(key);
  return val === key ? fallback : val;
}

/**
 * Fetch a JSON API endpoint and return {source, data}.
 *
 * @param {string} path   Absolute path, e.g. "/api/v1/status"
 * @param {object} [opts] fetch init options (method, body, headers, etc.),
 *                        plus timeoutMs for slow requests
 * @returns {Promise<{source: string, data: any}>}
 * @throws {Error} on network error, timeout, non-2xx status, or bad JSON
 */
async function apiFetch(path, opts = {}) {
  const controller = new AbortController();
  const { timeoutMs, ...init } = opts;
  const tid = setTimeout(() => controller.abort(), timeoutMs || FETCH_TIMEOUT_MS);

  let resp;
  try {
    resp = await fetch(path, { ...init, signal: controller.signal });
  } catch (err) {
    clearTimeout(tid);
    if (err && err.name === "AbortError") {
      throw new Error("timeout: " + _errText("timeout", "the server did not respond"));
    }
    throw new Error("network: " + _errText("network",
      err && err.message ? err.message : String(err)));
  }
  clearTimeout(tid);

  let body;
  try {
    body = await resp.json();
  } catch (_) {
    throw new Error("bad_json: " + _errText("bad_json", "the server sent invalid JSON")
      + " (HTTP " + resp.status + ")");
  }

  // Error envelope {"v":1,"error":{"code","msg"}}
  if (body && body.error) {
    const code = typeof body.error.code === "string" ? body.error.code : "error";
    const msg  = typeof body.error.msg  === "string" ? body.error.msg
      : _errText("generic", "Something went wrong");
    // Translate by code; the server's own message is the fallback for unknown codes.
    const err = new Error(_errText(code, msg));
    err.code = code;
    err.status = resp.status;
    if (Array.isArray(body.error.details)) err.details = body.error.details;
    // Real sign-in: the session ended, so go back to the sign-in page.
    if (resp.status === 401 && code === "unauthorized" && window.vissanicPasswordMode) {
      window.location.replace("login.html");
    }
    throw err;
  }

  if (!resp.ok) {
    const detail = body && body.detail;
    if (detail && typeof detail.code === "string") {
      const err = new Error(_errText(detail.code, String(detail.msg || detail.code)));
      err.code = detail.code;
      err.status = resp.status;
      throw err;
    }
    throw new Error("HTTP " + resp.status + ": " + resp.statusText);
  }

  if (!body || typeof body.data === "undefined") {
    throw new Error("bad_envelope: " + _errText("bad_envelope", "the server sent unexpected data"));
  }

  return { source: body.source || "live", data: body.data };
}

/**
 * Convenience wrapper for POST with a JSON body.
 * @param {string} path
 * @param {object} payload
 * @returns {Promise<{source: string, data: any}>}
 */
async function apiPost(path, payload, opts = {}) {
  return apiFetch(path, {
    ...opts,
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

/** PUT with a JSON body. */
async function apiPut(path, payload) {
  return apiFetch(path, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

/**
 * Convenience wrapper for PATCH with a JSON body.
 * @param {string} path
 * @param {object} payload
 * @returns {Promise<{source: string, data: any}>}
 */
async function apiPatch(path, payload) {
  return apiFetch(path, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

/**
 * Convenience wrapper for DELETE.
 * @param {string} path
 * @returns {Promise<{source: string, data: any}>}
 */
async function apiDelete(path) {
  return apiFetch(path, { method: "DELETE" });
}

// Expose for app-main.js and tests.
window.apiFetch  = apiFetch;
window.apiPost   = apiPost;
window.apiPut    = apiPut;
window.apiPatch  = apiPatch;
window.apiDelete = apiDelete;
