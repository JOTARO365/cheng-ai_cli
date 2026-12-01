/**
 * app-main.js — Blueprint app UI controller (T-09c).
 *
 * Responsibilities:
 *   - Tab/view switching (feature bar + settings sidebar)
 *   - Load data for each view via app-api.js
 *   - Show "ข้อมูลตัวอย่าง" badge when source === "mock"
 *   - Show loading / error / empty states; never leave a card blank
 *   - Delegate map rendering to viewer.js via setStatuses (net.js drives WS)
 *
 * Security (D19): all data from the server is set via textContent only.
 * No innerHTML, no eval.
 *
 * @module app-main
 */

"use strict";

// ---------------------------------------------------------------------------
// View switching
// ---------------------------------------------------------------------------

/**
 * Show the given view section and hide all others.
 * @param {string} viewId  id of the <section> to show
 */
function showView(viewId) {
  document.querySelectorAll(".view").forEach(function (s) {
    s.hidden = s.id !== viewId;
  });

  // Update feature bar active state.
  document.querySelectorAll(".feat[data-view]").forEach(function (b) {
    b.classList.toggle("on", b.dataset.view === viewId);
  });

  // Update settings sidebar active state.
  document.querySelectorAll("aside a[data-view]").forEach(function (a) {
    a.classList.toggle("on", a.dataset.view === viewId);
  });

  // Load data for the newly shown view.
  _loadView(viewId);
}

// ---------------------------------------------------------------------------
// Mock badge
// ---------------------------------------------------------------------------

/**
 * Show or hide the global "ข้อมูลตัวอย่าง" (mock data) badge.
 * @param {boolean} visible
 */
function _setMockBadge(visible) {
  const el = document.getElementById("mockBadge");
  if (!el) return;
  el.hidden = !visible;
}

// ---------------------------------------------------------------------------
// Generic card state helpers — never leave a card blank (T-09c requirement)
// ---------------------------------------------------------------------------

function _setLoading(el) {
  if (!el) return;
  el.textContent = (typeof window.t === "function") ? window.t("msg.loading") : "Loading…";
}

function _setError(el, msg) {
  if (!el) return;
  var prefix = (typeof window.t === "function") ? window.t("msg.error_prefix") : "Error: ";
  el.textContent = prefix + msg;  // textContent only (D19)
}

function _setEmpty(el) {
  if (!el) return;
  el.textContent = (typeof window.t === "function") ? window.t("msg.no_data") : "No data";
}

// ---------------------------------------------------------------------------
// Users view
// ---------------------------------------------------------------------------

async function _loadUsers() {
  const tbody = document.getElementById("users");
  if (!tbody) return;
  _setLoading(tbody);
  try {
    const { source, data } = await window.apiFetch("/api/v1/users");
    _setMockBadge(source === "mock");
    const users = data.users || [];
    tbody.textContent = "";
    if (users.length === 0) { _setEmpty(tbody); return; }
    for (const u of users) {
      const tr = document.createElement("tr");
      const _t = (typeof window.t === "function") ? window.t : function (k) { return k; };
      const fields = [u.name, u.email, u.dept, u.role, u.active ? _t("status.ok") : _t("status.suspended")];
      for (const f of fields) {
        const td = document.createElement("td");
        td.textContent = f || "";  // textContent only (D19)
        tr.appendChild(td);
      }
      // Delete button
      const tdBtn = document.createElement("td");
      const btn = document.createElement("button");
      btn.className = "btn danger";
      btn.textContent = (typeof window.t === "function") ? window.t("btn.delete") : "Delete";
      btn.dataset.uid = u.id || "";
      btn.addEventListener("click", function () { _deleteUser(this.dataset.uid, tr); });
      tdBtn.appendChild(btn);
      tr.appendChild(tdBtn);
      tbody.appendChild(tr);
    }
  } catch (err) {
    _setError(tbody, err.message);
  }
}

async function _deleteUser(uid, row) {
  if (!uid) return;
  try {
    await window.apiDelete("/api/v1/users/" + encodeURIComponent(uid));
    row.remove();
  } catch (err) {
    alert(((typeof window.t === "function") ? window.t("msg.delete_failed") : "Delete failed: ") + err.message);
  }
}

function _wireAddUserForm() {
  const form = document.getElementById("addUser");
  if (!form) return;
  form.addEventListener("submit", async function (e) {
    e.preventDefault();
    const data = new FormData(form);
    try {
      await window.apiPost("/api/v1/users", {
        name:  data.get("name")  || "",
        email: data.get("email") || "",
        dept:  data.get("dept")  || "",
        role:  data.get("role")  || "",
      });
      form.reset();
      await _loadUsers();
    } catch (err) {
      alert(((typeof window.t === "function") ? window.t("msg.add_failed") : "Failed to add user: ") + err.message);
    }
  });
}

// ---------------------------------------------------------------------------
// Approvals view
// ---------------------------------------------------------------------------

async function _loadApprovals() {
  // apprMain is the approvals card in v-appr section.
  const el = document.getElementById("apprMain");
  if (!el) return;
  try {
    const { source, data } = await window.apiFetch("/api/v1/approvals");
    _setMockBadge(source === "mock");
    const appr = (data.approvals || []).filter(function (a) { return !a.decision; });
    if (appr.length === 0) {
      el.textContent = (typeof window.t === "function") ? window.t("msg.no_approvals") : "No pending approvals";
      return;
    }
    const a = appr[0];
    el.textContent = "";  // clear safely

    const h = document.createElement("div");
    h.className = "h";
    const pill = document.createElement("span");
    pill.className = "pill warn";
    pill.textContent = (typeof window.t === "function") ? window.t("status.pending") : "Pending";
    const title = document.createElement("span");
    title.textContent = " " + (a.summary || a.action || "");
    h.appendChild(pill);
    h.appendChild(title);

    const b = document.createElement("div");
    b.className = "b";
    const p = document.createElement("p");
    const _tt = (typeof window.t === "function") ? window.t : function (k) { return k; };
    p.textContent = _tt("msg.target") + (a.target || "") + " · " + _tt("msg.risk") + (a.risk || "") + " · " + _tt("msg.reversible") + (a.reversible ? _tt("status.yes") : _tt("status.no"));
    b.appendChild(p);

    const hash = document.createElement("p");
    hash.className = "mono";
    hash.style.color = "var(--ink)";
    hash.textContent = _tt("msg.hash") + (a.hash || "") + " · " + _tt("msg.expires_in") + (a.expires_in || "?");
    b.appendChild(hash);

    const btnGroup = document.createElement("div");
    btnGroup.style.display = "flex";
    btnGroup.style.gap = "8px";

    const btnAppr = document.createElement("button");
    btnAppr.className = "btn primary";
    btnAppr.textContent = (typeof window.t === "function") ? window.t("btn.approve") : "Approve";
    btnAppr.addEventListener("click", function () { _sendDecision(a.id, "approved", el); });

    const btnRej = document.createElement("button");
    btnRej.className = "btn danger";
    btnRej.textContent = (typeof window.t === "function") ? window.t("btn.reject") : "Reject";
    btnRej.addEventListener("click", function () { _sendDecision(a.id, "rejected", el); });

    btnGroup.appendChild(btnAppr);
    btnGroup.appendChild(btnRej);
    b.appendChild(btnGroup);

    el.appendChild(h);
    el.appendChild(b);
  } catch (err) {
    _setError(el, err.message);
  }
}

async function _sendDecision(apprId, decision, el) {
  try {
    await window.apiPost("/api/v1/approvals/" + encodeURIComponent(apprId) + "/decision",
                         { decision: decision });
    // Refresh the approvals view after decision.
    await _loadApprovals();
  } catch (err) {
    _setError(el, err.message);
  }
}

// ---------------------------------------------------------------------------
// Work orders view
// ---------------------------------------------------------------------------

async function _loadWorkorders() {
  const list = document.getElementById("woList");
  const countEl = document.getElementById("woCount");
  if (!list) return;
  _setLoading(list);
  try {
    const { source, data } = await window.apiFetch("/api/v1/workorders");
    _setMockBadge(source === "mock");
    const wos = data.workorders || [];
    if (countEl) countEl.textContent = wos.length + ((typeof window.t === "function") ? window.t("msg.items_count") : " items");
    list.textContent = "";
    if (wos.length === 0) { _setEmpty(list); return; }
    for (const w of wos) {
      const row = document.createElement("div");
      row.className = "row click";
      row.setAttribute("role", "button");
      row.setAttribute("tabindex", "0");

      const statusEl = document.createElement("span");
      statusEl.className = "pill info";
      statusEl.textContent = w.status || "";

      const grow = document.createElement("div");
      grow.className = "grow";

      const main = document.createElement("div");
      main.textContent = (w.id || "") + " " + (w.title || "");
      const sub = document.createElement("div");
      sub.className = "m";
      sub.textContent = (w.room || w.device || "");

      grow.appendChild(main);
      grow.appendChild(sub);
      row.appendChild(statusEl);
      row.appendChild(grow);
      list.appendChild(row);
    }
  } catch (err) {
    _setError(list, err.message);
  }
}

// ---------------------------------------------------------------------------
// Map view: initial alert feed from /api/v1/incidents
// ---------------------------------------------------------------------------

/*
 * Load recent incidents into alertRows as the initial feed.
 * WHY: alertRows is managed by viewer.js via WS for live updates,
 *      but on page load (before WS snapshot arrives) we pre-populate it
 *      from the REST endpoint so the feed is never blank.
 * viewer.js may overwrite these rows when the WS snapshot arrives.
 */
async function _loadMapFeed() {
  const tbody = document.getElementById("alertRows");
  const emptyEl = document.getElementById("alertEmpty");
  if (!tbody) return;
  try {
    const { source, data } = await window.apiFetch("/api/v1/incidents");
    _setMockBadge(source === "mock");
    const incs = (data.incidents || []).slice(0, 10);  // show latest 10
    tbody.textContent = "";
    if (incs.length === 0) {
      if (emptyEl) { emptyEl.textContent = (typeof window.t === "function") ? window.t("msg.no_alerts") : "No alerts"; emptyEl.hidden = false; }
      return;
    }
    if (emptyEl) emptyEl.hidden = true;
    for (const inc of incs) {
      const tr = document.createElement("tr");
      const statusTd = document.createElement("td");
      statusTd.textContent = (typeof window.t === "function" && inc.status)
        ? window.t("mon.state_" + inc.status) : (inc.status || "");
      const devTd = document.createElement("td");
      devTd.textContent = inc.root_device || "";
      const timeTd = document.createElement("td");
      const at = new Date(inc.opened_at);
      timeTd.textContent = Number.isNaN(at.getTime()) ? "" : at.toLocaleTimeString("en-GB");
      tr.appendChild(statusTd);
      tr.appendChild(devTd);
      tr.appendChild(timeTd);
      tbody.appendChild(tr);
    }
  } catch (err) {
    if (emptyEl) {
      emptyEl.textContent = ((typeof window.t === "function") ? window.t("msg.load_failed") : "Load failed: ") + err.message;
      emptyEl.hidden = false;
    }
  }
}

// ---------------------------------------------------------------------------
// Status: poll /api/v1/status and push to viewer.js
// ---------------------------------------------------------------------------

/*
 * Fetch current device statuses and call window.setStatuses(map).
 * WHY: viewer.js needs status data to colour rooms/devices.
 * WS provides live updates; this REST poll covers initial load and when
 * WS floor_id doesn't match (building mode has no ?floor= param).
 */
async function _loadStatus() {
  try {
    const { data } = await window.apiFetch("/api/v1/status");
    // /api/v1/status returns an array: [{device_id, status, since}, ...]
    // viewer.js setStatuses() expects: {device_id: "ok"|"down"|"warn"|...}
    // WHY lowercase: viewer.js uses toLowerCase() comparisons.
    const raw = Array.isArray(data.statuses) ? data.statuses : Object.values(data.statuses || {});
    const statusMap = {};
    for (const item of raw) {
      if (item && item.device_id) {
        statusMap[item.device_id] = (item.status || "unknown").toLowerCase();
      }
    }
    if (typeof window.setStatuses === "function") {
      window.setStatuses(statusMap);
    }
  } catch (_err) {
    // Status load failure is non-fatal; viewer shows unknown (grey) colours.
  }
}

// ---------------------------------------------------------------------------
// Departments
// ---------------------------------------------------------------------------

async function _loadDept() {
  const tbody = document.getElementById("deptRows");
  if (!tbody) return;
  _setLoading(tbody);
  try {
    const { source, data } = await window.apiFetch("/api/v1/departments");
    _setMockBadge(source === "mock");
    const depts = data.departments || [];
    tbody.textContent = "";
    if (depts.length === 0) { _setEmpty(tbody); return; }
    for (const d of depts) {
      const tr = document.createElement("tr");
      [d.name, d.code, String(d.members || 0), d.data_class || ""].forEach(function (text) {
        const td = document.createElement("td");
        td.textContent = text;  // textContent only (D19)
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    }
  } catch (err) {
    _setError(tbody, err.message);
  }
}

// ---------------------------------------------------------------------------
// Tickets
// ---------------------------------------------------------------------------

async function _loadTickets() {
  const tbody = document.getElementById("tktRows");
  if (!tbody) return;
  _setLoading(tbody);
  try {
    const { source, data } = await window.apiFetch("/api/v1/tickets");
    _setMockBadge(source === "mock");
    const tickets = data.tickets || [];
    tbody.textContent = "";
    if (tickets.length === 0) { _setEmpty(tbody); return; }
    for (const t of tickets) {
      const tr = document.createElement("tr");
      [t.id, t.subject || t.title || "", t.reporter || "", t.priority || "", t.status || ""].forEach(function (text) {
        const td = document.createElement("td");
        td.textContent = text;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    }
  } catch (err) {
    _setError(tbody, err.message);
  }
}

// ---------------------------------------------------------------------------
// File Doctor
// ---------------------------------------------------------------------------

async function _loadFiledoctor() {
  const tbody = document.getElementById("fdrRows");
  if (!tbody) return;
  _setLoading(tbody);
  try {
    const { source, data } = await window.apiFetch("/api/v1/filedoctor/reports");
    _setMockBadge(source === "mock");
    const reports = data.reports || [];
    tbody.textContent = "";
    if (reports.length === 0) { _setEmpty(tbody); return; }
    for (const r of reports) {
      const tr = document.createElement("tr");
      const _tFdr = (typeof window.t === "function") ? window.t : function (k) { return k; };
      [r.path || r.file || "", r.status || "", r.recoverable ? _tFdr("status.yes") : _tFdr("status.no")].forEach(function (text) {
        const td = document.createElement("td");
        td.textContent = text;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    }
  } catch (err) {
    _setError(tbody, err.message);
  }
}

// ---------------------------------------------------------------------------
// Device Audit
// ---------------------------------------------------------------------------

async function _loadDevAudit() {
  const tbody = document.getElementById("audRows");
  if (!tbody) return;
  _setLoading(tbody);
  try {
    const { source, data } = await window.apiFetch("/api/v1/audit/diff");
    _setMockBadge(source === "mock");
    const diffs = data.diffs || data.diff || [];
    tbody.textContent = "";
    if (diffs.length === 0) { _setEmpty(tbody); return; }
    for (const d of diffs) {
      const tr = document.createElement("tr");
      const _tAud = (typeof window.t === "function") ? window.t : function (k) { return k; };
      [d.kind || d.type || "", d.ip || "", d.registered ? _tAud("status.yes") : _tAud("status.no"), d.fingerprint || "", d.note || ""].forEach(function (text) {
        const td = document.createElement("td");
        td.textContent = text;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    }
  } catch (err) {
    _setError(tbody, err.message);
  }
}

// ---------------------------------------------------------------------------
// Backup / Cert (loads two endpoints)
// ---------------------------------------------------------------------------

async function _loadBackups() {
  const beatsEl = document.getElementById("bkpBeats");
  const expTbody = document.getElementById("bkpExp");

  if (beatsEl) {
    _setLoading(beatsEl);
    try {
      const { source, data } = await window.apiFetch("/api/v1/backups");
      _setMockBadge(source === "mock");
      const backups = data.backups || [];
      beatsEl.textContent = "";
      if (backups.length === 0) { _setEmpty(beatsEl); }
      else {
        for (const b of backups) {
          const row = document.createElement("div");
          row.className = "row";
          const main = document.createElement("span");
          main.textContent = (b.id || b.name || "") + "  " + (b.ts || "");
          const pill = document.createElement("span");
          pill.className = "pill " + (b.status === "ok" ? "ok" : "warn");
          pill.textContent = b.status || "";
          row.appendChild(main);
          row.appendChild(pill);
          beatsEl.appendChild(row);
        }
      }
    } catch (err) {
      _setError(beatsEl, err.message);
    }
  }

  if (expTbody) {
    _setLoading(expTbody);
    try {
      const { source, data } = await window.apiFetch("/api/v1/certs");
      _setMockBadge(source === "mock");
      const certs = data.certs || [];
      expTbody.textContent = "";
      if (certs.length === 0) { _setEmpty(expTbody); }
      else {
        for (const c of certs) {
          const tr = document.createElement("tr");
          [c.name || c.host || "", c.type || "", c.expires || c.date || "", c.status || ""].forEach(function (text) {
            const td = document.createElement("td");
            td.textContent = text;
            tr.appendChild(td);
          });
          expTbody.appendChild(tr);
        }
      }
    } catch (err) {
      _setError(expTbody, err.message);
    }
  }
}

// ---------------------------------------------------------------------------
// Knowledge Base
// ---------------------------------------------------------------------------

async function _loadKb(query) {
  const el = document.getElementById("kbCards");
  if (!el) return;
  _setLoading(el);
  const path = query ? "/api/v1/kb?q=" + encodeURIComponent(query) : "/api/v1/kb";
  try {
    const { source, data } = await window.apiFetch(path);
    _setMockBadge(source === "mock");
    const articles = data.articles || data.kb || [];
    el.textContent = "";
    if (articles.length === 0) { _setEmpty(el); return; }
    for (const a of articles) {
      const card = document.createElement("div");
      card.className = "card";
      card.style.marginBottom = "8px";
      const title = document.createElement("div");
      title.className = "h";
      title.textContent = a.title || a.id || "";
      const body = document.createElement("div");
      body.className = "b";
      body.textContent = a.body || a.content || a.summary || "";
      card.appendChild(title);
      card.appendChild(body);
      el.appendChild(card);
    }
  } catch (err) {
    _setError(el, err.message);
  }
}

function _wireKbSearch() {
  const input = document.getElementById("kbQ");
  if (!input) return;
  let _kbTimer;
  input.addEventListener("input", function () {
    clearTimeout(_kbTimer);
    const q = this.value.trim();
    _kbTimer = setTimeout(function () { _loadKb(q); }, 400);
  });
}

// ---------------------------------------------------------------------------
// LLM Policy
// ---------------------------------------------------------------------------

async function _loadLlmPolicy() {
  const el = document.getElementById("llmPolicy");
  if (!el) return;
  _setLoading(el);
  try {
    const { source, data } = await window.apiFetch("/api/v1/llm-policy");
    _setMockBadge(source === "mock");
    el.textContent = "";
    // Show key fields: provider, model, allowed_dept, block_external.
    const _tLlm = (typeof window.t === "function") ? window.t : function (k) { return k; };
    const fields = [
      ["provider", data.provider || ""],
      ["model",    data.model    || ""],
      ["allowed_dept", (data.allowed_dept || []).join(", ") || _tLlm("status.all")],
      ["block_external", data.block_external ? _tLlm("status.yes") : _tLlm("status.no")],
    ];
    for (const [k, v] of fields) {
      const row = document.createElement("div");
      row.style.marginBottom = "6px";
      const label = document.createElement("span");
      label.className = "mono";
      label.style.color = "var(--muted)";
      label.textContent = k + ": ";
      const val = document.createElement("span");
      val.textContent = v;  // textContent only (D19)
      row.appendChild(label);
      row.appendChild(val);
      el.appendChild(row);
    }
  } catch (err) {
    _setError(el, err.message);
  }
}

// ---------------------------------------------------------------------------
// Connectors
// ---------------------------------------------------------------------------

async function _loadConnectors() {
  const tbody = document.getElementById("conRows");
  if (!tbody) return;
  _setLoading(tbody);
  try {
    const { source, data } = await window.apiFetch("/api/v1/connectors");
    _setMockBadge(source === "mock");
    const cons = data.connectors || [];
    tbody.textContent = "";
    if (cons.length === 0) { _setEmpty(tbody); return; }
    for (const c of cons) {
      const tr = document.createElement("tr");
      [c.id, c.type, c.host, c.status || ""].forEach(function (text) {
        const td = document.createElement("td");
        td.textContent = text || "";
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    }
  } catch (err) {
    _setError(tbody, err.message);
  }
}

const _VIEW_LOADERS = {
  // Feature bar views
  "v-map":  function () { _loadMapFeed(); _loadStatus(); },
  "v-inc":  function () { if (window.monitorViews) window.monitorViews.incidents(); },
  "v-appr": _loadApprovals,
  "v-wo":   _loadWorkorders,
  "v-tkt":  _loadTickets,
  "v-fdr":  _loadFiledoctor,
  "v-aud":  _loadDevAudit,
  "v-bkp":  _loadBackups,
  "v-kb":   function () { _loadKb(""); },
  // Settings sidebar views
  "v-users":  function () {
    if (window.accountViews && window.accountViews.active()) window.accountViews.users();
    else _loadUsers();
  },
  "v-dept":   function () {
    if (window.accountViews && window.accountViews.active()) window.accountViews.departments();
    else _loadDept();
  },
  "v-dev":    function () { if (window.monitorViews) window.monitorViews.devices(); },
  "v-alr":    function () { if (window.monitorViews) window.monitorViews.notifications(); },
  "v-llm":    _loadLlmPolicy,
  "v-con":    _loadConnectors,
  "v-audlog": function () { if (window.monitorViews) window.monitorViews.auditlog(); },
  // Chat: no auto-load (driven by send button)
  "v-chat": function () {},
  // Stubs: server/wizard have no backend yet
  "v-server": function () {},
  "v-flr":    function () { if (window.floorEditor) window.floorEditor.show(); },
  "v-wiz":    function () {},
};

function _loadView(viewId) {
  const loader = _VIEW_LOADERS[viewId];
  if (loader) loader();
}

// ---------------------------------------------------------------------------
// Chat send
// ---------------------------------------------------------------------------

function _wireChatSend() {
  const btn = document.getElementById("chatSend");
  const input = document.getElementById("chatInput");
  const msgs = document.getElementById("chatMsgs");
  if (!btn || !input || !msgs) return;

  btn.addEventListener("click", async function () {
    const text = input.value.trim();
    if (!text) return;
    input.value = "";

    // Show user message bubble.
    const userMsg = document.createElement("div");
    userMsg.className = "msg me";
    userMsg.textContent = text;  // textContent only (D19)
    msgs.appendChild(userMsg);
    msgs.scrollTop = msgs.scrollHeight;

    try {
      const { data } = await window.apiPost("/api/v1/chat", { message: text });
      const aiMsg = document.createElement("div");
      aiMsg.className = "msg";
      aiMsg.textContent = data.reply || "…";  // textContent only (D19)
      msgs.appendChild(aiMsg);
    } catch (err) {
      const errMsg = document.createElement("div");
      errMsg.className = "msg";
      const prefix = (typeof window.t === "function") ? window.t("msg.error_prefix") : "Error: ";
      errMsg.textContent = prefix + err.message;
      msgs.appendChild(errMsg);
    }
    msgs.scrollTop = msgs.scrollHeight;
  });

  // Send on Enter key.
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter") btn.click();
  });
}

// ---------------------------------------------------------------------------
// Initialisation
// ---------------------------------------------------------------------------

function initApp() {
  // Wire feature bar.
  document.querySelectorAll(".feat[data-view]").forEach(function (btn) {
    btn.addEventListener("click", function () { showView(this.dataset.view); });
  });

  // Wire settings sidebar.
  document.querySelectorAll("aside a[data-view]").forEach(function (a) {
    a.addEventListener("click", function (e) {
      e.preventDefault();
      showView(this.dataset.view);
    });
  });

  // Wire goto buttons (e.g. "ไปหน้าอนุมัติ").
  document.querySelectorAll("[data-goto]").forEach(function (btn) {
    btn.addEventListener("click", function () { showView(this.dataset.goto); });
  });

  // Wire scroll arrows for feature bar.
  document.querySelectorAll(".arrow[data-dir]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const track = document.getElementById("track");
      if (!track) return;
      track.scrollBy({ left: parseInt(this.dataset.dir) * 200, behavior: "smooth" });
    });
  });

  _wireAddUserForm();
  _wireKbSearch();
  _wireChatSend();

  // Show default view (also triggers _loadMapFeed + _loadStatus via _loadView).
  showView("v-map");

  // Load incidents count for the badge in the feature bar.
  window.apiFetch("/api/v1/incidents").then(function (r) {
    const count = (r.data.incidents || []).length;
    const badge = document.querySelector('.feat[data-view="v-inc"] .n');
    if (badge) badge.textContent = count;
  }).catch(function () {});

  /*
   * Periodic status poll — covers the case where WS uses an empty floor_id
   * (building mode: URL has ?building=rpd but no ?floor=).
   * WHY 15 s: fast enough to notice changes without hammering the server.
   * viewer.js's WS still provides instant updates when WS works.
   */
  setInterval(function () {
    _loadStatus();
  }, 15000);
}

// Reload the visible view after a language switch so its cards redraw.
// The map view is left alone: viewer.js redraws it, and reloading the REST feed
// would overwrite the live alert rows.
if (typeof document.addEventListener === "function") {
  document.addEventListener("vissanic:langchange", function () {
    const view = document.querySelector(".view:not([hidden])");
    if (!view || view.id === "v-map") return;
    const q = view.id === "v-kb" ? document.getElementById("kbQ") : null;
    if (q && q.value.trim()) _loadKb(q.value.trim());
    else _loadView(view.id);
  });
}

// Auto-start on DOMContentLoaded.
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initApp);
} else {
  initApp();
}

window.showView = showView;
window.initApp  = initApp;
