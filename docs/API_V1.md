# API V1 — CHENG Floor Monitor

Version: 1 · Date: 2026-11-29 · Author: worker (T-09c)

All routes are under `/api/v1` (prefix) and require the caller to have originated
from an allowed Origin (same loopback policy as the WebSocket hub).

---

## Envelope

**Success:**
```json
{"v": 1, "source": "live"|"mock", "data": <payload>}
```

**Error:**
```json
{"v": 1, "error": {"code": "<CODE>", "msg": "<human-readable>"}}
```

HTTP status for errors:
- `400` — bad request / malformed body (a body that is not a JSON object, or a
  text field that is not text)
- `401` — no session on a write route (`unauthorized`)
- `403` — forbidden (Origin mismatch, non-loopback for mock writes, mock disabled)
- `404` — not found / route not implemented (`not_implemented`)
- `422` — validation error (bad field value)
- `500` — internal server error

Every HTTP error of the app uses this envelope, including unknown paths and
methods (`not_found`, `method_not_allowed`); other codes: `forbidden`,
`too_large`, `invalid`, `rate_limited`, `server_error`.

`source` is `"live"` on routes backed by real data and `"mock"` on mock routes.

---

## Live routes (always available)

### GET /health
No authentication required. Returns server liveness.

**Request:** `GET /health`

**Response (200):**
```json
{"ok": true, "v": 1}
```

---

### GET /api/v1/status
Returns current device statuses from the store (same data as the WS snapshot).

**Request:** `GET /api/v1/status`

**Response (200):**
```json
{
  "v": 1,
  "source": "live",
  "data": {
    "statuses": [
      {"device_id": "sw-core", "status": "down", "since": "2026-11-29T07:41:12+00:00"},
      {"device_id": "pc-acc1", "status": "warn", "since": "2026-11-29T07:39:02+00:00"}
    ]
  }
}
```

---

### GET /api/v1/incidents
Returns active incidents (status `open` or `acknowledged`; each row has `acknowledged_at`).

**Request:** `GET /api/v1/incidents`

**Response (200):**
```json
{
  "v": 1,
  "source": "live",
  "data": {
    "incidents": [
      {
        "incident_id": "a1b2c3d4-...",
        "root_device": "sw-core",
        "affected": ["sw-core", "pc-acc2"],
        "status": "open",
        "summary": "sw-core ล่ม",
        "opened_at": "2026-11-29T07:41:12+00:00"
      }
    ]
  }
}
```

---

## Sign-in (added 2026-12-01; docs/ACCOUNTS.md)
`GET /api/v1/auth/mode` → `{mode: demo|password, google: bool}` (google only in password mode). Google sign-in: `GET /auth/google/start` → Google → `GET /auth/google/callback` → app, or back to `login.html?error=google_*`; users take an optional `email` (docs/ACCOUNTS.md). In password mode every HTTP path needs a signed-in IT role (401 `unauthorized` / 403 `forbidden`) except `/health`, `/viewer/*`, `/api/v1/ai/status`, `/ingest/events`, `/auth/callback`, `/api/v1/auth/*`; `/api/v1/teamchat` is open to any signed-in user. The `/ws` socket needs an IT session and is re-checked every 30 s. Sign-in routes work only from a browser on the server machine; POST/PATCH need an allowed `Origin`.

| Route | Who | Body → reply |
|---|---|---|
| `POST /api/v1/auth/login` | anyone | `{username, password}` → user + `must_change`; sets cookie `fm_session`. 401 `invalid_login`, 429 `too_many_attempts` |
| `POST /api/v1/auth/logout` | signed in | → `{signed_out}` |
| `GET /api/v1/auth/me` | signed in | `{username, name, role, dept, must_change, since, session_id}` |
| `POST /api/v1/auth/password` | signed in | `{current, new}` → user; new cookie, other sessions end |
| `GET /api/v1/users` | owner, it_admin | `{users, roles, departments, me}` |
| `POST /api/v1/users` | owner, it_admin | `{username, name, role, dept, password}` (temporary) → 201 |
| `PATCH /api/v1/users/{username}` | owner, it_admin | `{name?, role?, dept?, status?}` |
| `POST /api/v1/users/{username}/password` | owner, it_admin | `{password}` (temporary) |
| `GET /api/v1/departments` | IT roles | `{departments: [{code, members}]}` |

In demo mode these routes (except `/mode`) do not exist and the sample `/users`, `/departments` below answer.

## Monitoring routes (live; added 2026-12-01)
The running server (`floormon.server.run`) mounts these. All need a signed-in IT role (`admin`, `it_admin`, `it_staff`, `owner`) and a direct browser on this machine; POST also needs an allowed `Origin`. Refusals are 403.

### GET /api/v1/devices
Every monitored device: `id, name, kind, ip, room, floor, floor_id, source` (`user` = a plan the user made, `lab` = shipped sample floors), `critical, sleeps, status` (`OK|WARN|DOWN|UNKNOWN`), `since, incident_id` (active incident or `""`).

### GET /api/v1/incidents/history?limit=50
Incidents of every state, newest first (limit 1-200; `state=active` = only `open` and `acknowledged`): the `/incidents` fields plus `probable_cause, closed_at, down` (affected devices that are DOWN now).

### POST /api/v1/incidents/{id}/ack
`open` → `acknowledged`. Publishes `incident_updated`. 404 unknown id, 409 wrong state.

### POST /api/v1/incidents/{id}/close
`open`/`acknowledged` → `closed` by hand. Publishes `incident_closed` (summary names the user). Devices that are still DOWN raise no new alert until they recover and fail again; another device failing afterwards does.

### GET /api/v1/notifications
`email {configured, problem, recipients, pending, last_sent, last_error}` (no password, no addresses), `irc {configured, connected, pending}` and `chat_gateway {port, listening}`.

### POST /api/v1/notifications/email/test
Sends a test message now: `{sent, error}`; error is `auth_failed|connect_failed|tls_failed|not_supported|refused|send_failed|config_invalid|not_configured|too_soon`. 409 if the server has no mailer. Setup: docs/EMAIL_SETUP.md.

### GET /api/v1/auditlog?limit=100
`{entries[{ts, user, action, target, detail}], storage: database|memory, chain: ok|broken|not_checked, failures}`, newest first (limit 1-200). Recorded: incident ack/close, test e-mail, floor plan create/update/delete, picture sent to the AI, network search, AI provider change, Claude sign-in steps. A failed audit write does not block the action; it is logged and counted in `failures`.

## Mock routes (only when FM_MOCK_API=1 and server is on loopback)

Mock routes return `source: "mock"`. When `FM_MOCK_API` is not set to exactly `"1"`,
all mock routes return `404` with `error.code = "not_implemented"`.

Mock writes (POST/PATCH/DELETE) are stored in process memory only — data resets on
restart. Approvals never trigger real actions.

Write routes require the request Origin to be in the allowed-origin allowlist (same
as the WS endpoint). An invalid Origin on a write returns `403`. Writes also
require a session from the same verifier as the WS endpoint; without one they
return `401`.

---

### GET /api/v1/users
Returns user list.

**Request:** `GET /api/v1/users`

**Response (200):**
```json
{
  "v": 1,
  "source": "mock",
  "data": {
    "users": [
      {"id": "u1", "name": "วิภา ศรีสุข", "email": "vipa@example.com", "dept": "IT", "role": "it_admin", "active": true}
    ]
  }
}
```

---

### POST /api/v1/users
Add a user (mock memory only).

**Request body:**
```json
{"name": "...", "email": "...", "dept": "...", "role": "..."}
```

**Response (201):**
```json
{"v": 1, "source": "mock", "data": {"user": {"id": "u7", "name": "...", ...}}}
```

**Error (400):** missing required field.

---

### DELETE /api/v1/users/{id}
Remove a user from mock memory.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"deleted": true}}
```

**Error (404):** user not found.

---

### GET /api/v1/departments
Returns departments list.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"departments": [{"id": "d1", "name": "IT", "code": "IT", "members": 3, "data_class": "internal"}]}}
```

---

### GET /api/v1/roles
Returns role permission matrix.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"roles": [{"role": "it_admin", "perms": ["view_map","manage_devices","approve_actions"]}]}}
```

---

### GET /api/v1/devices
(Only without the monitoring routes, e.g. tests of the mock router; the running server answers with the live route above.)
Returns device list.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"devices": [{"id": "sw-core", "room": "supply", "kind": "switch", "critical": true}]}}
```

---

### GET /api/v1/approvals
Returns pending approval requests.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"approvals": [{"id": "apr-001", "action": "restart_port", "target": "sw-core Gi0/1", "incident_id": "INC-0042", "risk": "low", "reversible": true, "hash": "9f2c...e1a0"}]}}
```

---

### POST /api/v1/approvals/{id}/decision
Record an approval decision (approved/rejected). **Never triggers any real action.**

**Request body:**
```json
{"decision": "approved"|"rejected"}
```

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"recorded": true, "decision": "approved"}}
```

---

### GET /api/v1/chat
Returns recent chat messages.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"messages": [{"id": "m1", "from": "assistant", "text": "sw-core ล่ม 07:41 — กระทบ Supply Room", "ts": "07:41:12"}]}}
```

---

### POST /api/v1/chat
Send a chat message (returns a canned reply).

**Request body:**
```json
{"text": "..."}
```

**Response (201):**
```json
{"v": 1, "source": "mock", "data": {"reply": {"from": "assistant", "text": "รับทราบค่ะ กำลังตรวจสอบ", "ts": "07:51:00"}}}
```

---

### GET /api/v1/workorders
Returns work orders.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"workorders": [{"id": "WO-001", "title": "ตรวจ sw-core", "status": "เปิด", "device": "sw-core"}]}}
```

---

### PATCH /api/v1/workorders/{id}
Update work order status.

**Request body:**
```json
{"status": "กำลังทำ"}
```

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"updated": true}}
```

---

### GET /api/v1/tickets
Returns tickets.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"tickets": [{"id": "TKT-001", "title": "ปริ้นเตอร์ชั้น 2 ใช้ไม่ได้", "priority": "P2", "status": "เปิด"}]}}
```

---

### GET /api/v1/filedoctor/reports
Returns File Doctor reports.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"reports": [{"id": "r1", "file": "ยอดขาย.xlsx", "status": "ok", "recovered": 3}]}}
```

---

### GET /api/v1/audit/diff
Returns Device Audit diff (found vs registry).

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"diff": [{"type": "new", "ip": "192.168.10.55", "fingerprint": "switch"}]}}
```

---

### GET /api/v1/backups
Returns backup beats.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"beats": [{"date": "2026-11-29", "ok": true}]}}
```

---

### GET /api/v1/certs
Returns certificate expiry list.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"certs": [{"name": "srv-01 TLS", "type": "cert", "expires": "2027-02-15", "status": "ok"}]}}
```

---

### GET /api/v1/kb
Returns knowledge base articles.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"articles": [{"id": "kb-001", "title": "แก้ sw-core ล่ม", "status": "approved"}]}}
```

---

### GET /api/v1/alert-channels
(The viewer's alerts page now uses `/api/v1/notifications`; this mock is unused by it.)
Returns alert channel configuration.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"channels": [{"id": "ch1", "type": "irc", "target": "#it-ops", "enabled": true}]}}
```

---

### GET /api/v1/llm-policy
Returns LLM model policy.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"policy": {"provider": "ollama", "model": "llama3.2", "max_tokens": 2048}}}
```

---

### GET /api/v1/connectors
Returns connector list.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"connectors": [{"id": "con1", "type": "snmp", "enabled": true}]}}
```

---

### GET /api/v1/auditlog
(Shadowed on the running server by the live route above.)
Returns audit log entries.

**Response (200):**
```json
{"v": 1, "source": "mock", "data": {"entries": [{"id": "al1", "ts": "2026-11-29T07:41:12+00:00", "user": "it_admin", "action": "approve", "target": "sw-core"}]}}
```

---

## Security notes

- All mock write routes check the Origin header using the same allowlist as the WS endpoint. A request with an invalid or missing Origin returns `403`.
- Mock data is stored in process memory only. Approvals never trigger real actions. Text returned from mock data is passed through `textContent` on the client side.
- If `FM_MOCK_API=1` and the server is bound to a non-loopback address, the server refuses to start.

---

## Tickets and work orders (added 2026-12-01; docs/TICKETS.md)
IT roles, this machine; writes need an allowed `Origin`. Replace the mock routes.
- `GET /api/v1/tickets[?closed=1]` -> `{ready, tickets, people, devices, sla_hours}`; `ready:false` until migration 202612010004.
- `POST /api/v1/tickets` `{title, detail?, reporter?, priority?, assignee?, device_id?}` or `{incident_id}` -> 201 `{ticket, created:true}`; 200 with the existing ticket for an incident that has one.
- `POST /api/v1/tickets/{id}` `{status?, priority?, assignee?}`.
- `GET /api/v1/workorders`, `GET /api/v1/workorders/{id}`, `POST /api/v1/workorders` `{ticket_id}`.
- `POST /api/v1/workorders/{id}` `{version, one of: step:{index,done} | add_step | report | status, confirm?}`; 409 `changed`, `approval_needed`, `steps_left`, `device_not_ok`, `report_needed`.

## File Doctor, field page and QR (added 2026-12-01; docs/FILE_DOCTOR.md)
- `GET /api/v1/filedoctor`; `POST /api/v1/filedoctor/check` (body: the file; `X-File-Name`) -> findings
- `GET /api/v1/qr`, `/qr/order/{wo_id}.svg`, `/qr/device/{device_id}.svg` (409 `door_shut`|`part_off`)
- Staff door: `/tech`, `/api/tech/login|logout|me|orders|orders/{id}|orders/{id}/approval|devices/{id}` (part `tech`, off until chosen)
- Staff door: `POST /api/ask {text}` -> `{kind: urgent|it|known|advice|report, topic, news, advice}`

## Announced moves (added 2026-12-01; docs/ASSETS.md)
- `GET /api/v1/moves`; `POST /api/v1/moves {device_id, to_room, to_dept, hours}`; `POST /api/v1/moves/{id} {action: arrived|confirm|cancel}` (writes: owner/IT admin)

## Announcements to staff (added 2026-12-01; docs/LAN.md)
- `GET /api/v1/board`; `POST /api/v1/board {text, level: problem|info, hours: 1..168}`; `POST /api/v1/board/{id}/end`
- Staff page: `GET /api/news`, `GET /api/guides` (members; 403 `part_off`); server parts now `report, mine, answers, news, guides` (`guides` off until chosen)

## Assets, address ranges and setup (added 2026-12-01; docs/ASSETS.md)
- `GET /api/v1/assets`; `POST /api/v1/assets {key, fields}`; `/remove {key}`, `/import {csv, apply}`, `GET /export.csv` (the last three owner/IT admin)
- `POST /api/v1/assets/ranges {name, addresses, dept, kinds, reserved}`, `/ranges/{id}/remove`, `/ranges/{id}/suggest`
- `GET /api/v1/setup` -> `{steps: [{id, view, needed, done: true|false|null}]}`

## Summary and trends (added 2026-12-01; docs/INSIGHT.md)
- `GET /api/v1/insight?days=7|30|90` -> `{digest, signals, report, rules, truncated, settings, provider, can_change}`
- `POST /api/v1/insight/settings {digest_on, hour}` (owner/IT admin)
- `GET /api/v1/insight/figures?days=` and `POST /api/v1/insight/explain {days}` -> `{answer, unchecked}`

## Folders for the AI (added 2026-12-01; docs/AI_FILES.md)
- `GET /api/v1/files` -> `{folders, changes, provider, can_manage}`
- `POST /api/v1/files/folders {name, path, mode: read|edit}`, `/folders/{id}/remove` (owner/IT admin); `GET /folders/{id}/files`
- `POST /api/v1/files/preview {folder, path, addresses}` -> the text that would be sent, with `fingerprint`
- `POST /api/v1/files/ask {folder, path, addresses, fingerprint, question, edit}` -> `{answer, change}`
- `POST /api/v1/files/changes/{id} {decision: apply|reject}` (owner/IT admin; apply needs a recent sign-in)

## Automatic approval (added 2026-12-01; docs/AUTO_APPROVAL.md)
- `GET /api/v1/auto`; `POST /api/v1/auto/level {level: 0..3, auto_look}` (raising: owner, recent sign-in; lowering: owner/IT admin)
- `POST /api/v1/auto/computers {computer_id, username}`
- `POST /api/v1/tickets/{id}/triage` now also returns `auto: {done, why}`; ticket badges carry `automatic`

## Knowledge: guides and case notes (added 2026-12-01; docs/KNOWLEDGE.md)
- `GET /api/v1/knowledge[?q=]` -> `{guides, cases, waiting, can_review}`
- `POST /api/v1/knowledge/guides` and `/guides/{id}` {title, keywords, symptoms, steps, staff_message} (a draft)
- `/guides/{id}/review {edited_at}` and `/retire` (owner/IT admin; 409 `changed`)
- `POST /api/v1/knowledge/cases {ticket_id, resolution, guide_id}` (409 `ticket_not_done`)
- `POST /api/v1/knowledge/cases/{id}/review {use}` (owner/IT admin): only reviewed cases go to the AI
- `POST /api/v1/tickets/{id}/triage/{triage_id}` refuses a message with a link (409 `has_link`) unless `links_ok`; proposals carry `draft_link`
- The ticket AI view's `sends` now includes matching reviewed guides and past cases. The sample route `/api/v1/kb` is unused.

## Backups and expiry dates (added 2026-12-01; docs/WATCH.md)
- `GET /api/v1/watch` -> `{items:[{id,kind,name,...settings,result:{state,codes,...},checked_at}], can_edit}`
- `POST /api/v1/watch {kind: backup|cert|port|dns|date, name, ...}` and `/{id}/remove` (owner/IT admin; 400 `bad_<field>`, 409 `too_many`)
- `POST /api/v1/watch/check`, `/{id}/restored` (IT; 429 `busy`)
- The sample routes `/api/v1/backups` and `/certs` are no longer used by the page.

## Device addresses (added 2026-12-01; docs/ADDRESSES.md)
- `GET /api/v1/addresses` -> `{devices:[{device_id,name,room,floor,ip,mac,since,accepted_by,state,finding}], checked_at, can_accept}`
- `POST /api/v1/addresses/check`, `/find` (429 `busy`, 503 `scan_unavailable`) -> the same plus `new`
- `POST /api/v1/addresses/{device_id}/accept {mac}` (owner/IT admin; 409 `changed`, `nothing_to_accept`)

## The Server page (added 2026-12-01; docs/LAN.md)
- `GET /api/v1/server/lan` -> `{available, can_change, running, enabled, address, port, addresses, parts:{report,mine,answers}, url, error, from_command, fingerprint, agent_kit}`
- `POST /api/v1/server/lan {enabled, address, port, parts}` (owner/IT admin; 403 `sign_in_again` to open or move; 400 `bad_address`, `bad_port`; 409 `port_busy`)
- `GET /api/v1/server/lan/certificate` -> the CA certificate file
- Staff door: `/api/me` and sign-in replies carry `parts`; a switched-off part answers 403 `part_off`.

## Printer reports (added 2026-12-01; docs/PRINTERS.md)
- `GET /api/v1/printers[?device=ID][&again=1]` (IT, this machine) -> `{printers:[{device_id,name,room,floor,ip,online,askable,checked_at,report:{via,model,state,problems:[{code,severity,text}],supplies:[{name,percent}],jobs,pages,panel}|null}]}`. Read only.

## Approved work on computers (added 2026-12-01; docs/AGENT.md)
- `GET /api/v1/computers` -> `{ready, computers, runbooks:[{id,script,sha256,disturbs}], server, manage}`
- `POST /api/v1/computers {name}`, `/computers/{id}/code`, `/computers/{id}/revoke` (approver roles; 409 `lan_off`, `name_taken`)
- `GET /api/v1/jobs[?ticket=]`; `POST /api/v1/tickets/{id}/jobs {computer_id, runbook, reason}`; `POST /api/v1/jobs/{id}/decision {decision: approve|reject|cancel, note}` (403 `not_an_approver`, `self_not_allowed`, `sign_in_again`; 409 `expired`, `already_decided`, `runbook_changed`)
- Staff door only, bearer key, no Origin or cookie: `POST /agent/enroll {code, hostname}`, `POST /agent/next`, `POST /agent/result {job_id, exit_code, output, refused}`

## AI first look at a ticket (added 2026-12-01; docs/TICKETS.md)
- `GET /api/v1/tickets/{id}/triage[?status=1]` -> `{ready, ended, sends, status_text, provider, proposal}`; sends nothing.
- `POST /api/v1/tickets/{id}/triage {include_status}` -> 201 `{proposal}`; 409 `ticket_ended`, 429 `busy`, 502 `bad_answer` or a provider code, 403 `owner_only` for a subscription, 503 `db_update_needed`.
- `POST /api/v1/tickets/{id}/triage/{triage_id} {decision: approve|reject, reply}` -> `{proposal}`; 409 `changed`.
- Ticket rows carry `triage`; `my/tickets` (and the staff door's `/api/tickets`) carry `reply`, `replied_at`.

## Invitation links and the staff door (added 2026-12-01; docs/LAN.md)
- Main server: `POST /api/v1/users/{username}/invite` (admin, this machine) -> 201 `{url, expires_at}`; 409 `lan_off`, `invite_staff_only`, `user_disabled`; 503 `db_update_needed`. `GET /api/v1/users` carries `lan`.
- Staff door (separate HTTPS app, only with `--lan`): `/`, `/join#token`, `POST /api/invite/check|accept`, `POST /api/login|logout|password`, `GET /api/me`, `GET|POST /api/tickets`. Nothing else exists there.

## Approvals and staff reports (added 2026-12-01; docs/TICKETS.md)
- `POST /api/v1/workorders/{id}/approval` `{step_index, reason?}` -> 201 `{approval}`; 409 `already_requested`, `step_done`.
- `GET /api/v1/approvals` -> `{ready, approvals}`; pending rows carry `blocked` ("" | `not_an_approver` | `self_not_allowed` | `sign_in_again`) and `mine`.
- `POST /api/v1/approvals/{id}/decision` `{decision: approve|reject|cancel, note?}`; `cancel` is for the person who asked.
- `GET /api/v1/my/tickets`, `POST /api/v1/my/tickets` `{title, place?, detail?, urgent?}`: any signed-in non-guest user, own tickets only; 429 `too_many`.

## AI assistant (added 2026-12-01)
IT roles, this machine; POST needs an allowed `Origin`.
- `GET /api/v1/assistant` → `{available, reason}` or `{available, provider, model, external}`.
- `POST /api/v1/assistant/ask` `{messages: [{role: user|assistant, content}] (odd count, <=12, user first), include_status: bool}` → `{text, provider, model, external, usage, latency_ms, status_attached}`. 429 `busy` / `too_many_questions`. The older mock `/api/v1/chat` is unused by the page.

## AI providers (changed 2026-12-01; docs/AI_PROVIDERS.md)
Owner / it_admin; subscription providers (`chatgpt_siwc`, `claude_cli`) owner only (403 `owner_only`).
- `GET /api/v1/ai/providers` rows also carry `kind (api|local|subscription), external, key (required|optional|none), can_ask, allowed, model, base_url` (never a key).
- `POST /api/v1/ai/provider` `{id, api_key?, base_url? (local only), model?, activate? (default true)}`.
- `POST /api/v1/ai/provider/remove` `{id}` — forget key or sign-in, deactivate.
- `POST /api/v1/ai/provider/test` `{id}` → `{ok, latency_ms, error_code, models?}` (lists models).
- `POST /api/v1/ai/ask` `{id?, prompt? (<=2000)}` → `{provider, model, text, usage{in,out}, external, latency_ms}`; one at a time (429 `busy`).
Provider ids now include `openai_local`. The older description below is partly superseded.

## AI provider management routes (added 2026-11-29, T-80)

These are live routes (not mock-gated) that manage the active LLM provider.
API keys are stored to `%LOCALAPPDATA%\vissanic\secrets\<provider>.key` (Windows) or
`~/.config/vissanic/secrets/<provider>.key` (Linux). Keys are **never** returned or logged.

---

### GET /api/v1/ai/status

Public. Returns the active provider ID and its connection state. No credentials in response.

**Response (200):**
```json
{
  "v": 1, "source": "live",
  "data": {
    "provider": "claude_cli",
    "state": "connected"
  }
}
```
`state` values: `connected`, `not_connected`, `limit`, `not_installed`, `unavailable`, `not_configured`.
`provider` is `null` when no active provider is set.

---

### GET /api/v1/ai/providers

Requires `it_admin` role. Lists all 6 providers with metadata. Keys are **never** returned.

**Response (200):**
```json
{
  "v": 1, "source": "live",
  "data": {
    "providers": [
      {
        "id": "claude_cli",
        "label": "Claude (CLI lane)",
        "kind": "external",
        "configured": true,
        "active": true,
        "key_hint": null,
        "data_residency_warning": false,
        "icon": "claude.svg"
      },
      {
        "id": "deepseek",
        "label": "DeepSeek",
        "kind": "external",
        "configured": false,
        "active": false,
        "key_hint": null,
        "data_residency_warning": true,
        "icon": null
      }
    ]
  }
}
```
`icon` is a filename in `floormon/viewer/img/providers/`, or `null` (use initials in UI).
`data_residency_warning: true` on DeepSeek — UI should show PDPA notice.

---

### POST /api/v1/ai/provider

Requires `it_admin` + valid Origin. Sets the active provider and optionally stores an API key.

**Request:**
```json
{"id": "anthropic", "api_key": "sk-...", "base_url": null, "model": null}
```
- `api_key` is optional (omit to keep existing key)
- `base_url` for ollama only; must be loopback or RFC-1918 private address
- Key is stored to secrets file, **never returned, never logged**

**Response (200):**
```json
{"v": 1, "source": "live", "data": {"set": "anthropic"}}
```

**Errors:** `400 bad_request` (unknown id or unsafe base_url), `403` (not it_admin or bad Origin)

---

### POST /api/v1/ai/provider/test

Requires `it_admin` + valid Origin. Tests connectivity/auth for a provider.

**Request:**
```json
{"id": "ollama"}
```

**Response (200):**
```json
{
  "v": 1, "source": "live",
  "data": {"ok": true, "latency_ms": 42, "error_code": "", "models": ["qwen2.5:3b"]}
}
```
`models` only present for ollama. `error_code`: `no_key`, `unreachable`, `error`, or `""` on success.

---

### POST /api/v1/ai/claude/login/start

Requires `it_admin` + valid Origin. Starts the Claude CLI OAuth flow via the WSL lane.
Returns the browser URL to open. The URL is **never** logged.

**UNVERIFIED** — Claude CLI not yet installed in WSL; this will return `503 not_installed` until provisioned.

**Response (200):**
```json
{"v": 1, "source": "live", "data": {"url": "https://claude.ai/login?..."}}
```

**Error (503):** `{"error": {"code": "not_installed", "msg": "..."}}`

---

### POST /api/v1/ai/claude/login/finish

Requires `it_admin` + valid Origin. Completes the Claude CLI OAuth flow with the pasted code.
The code is **never** logged.

**UNVERIFIED** — same as login/start.

**Request:**
```json
{"code": "<pasted-oauth-code>"}
```

**Response (200):**
```json
{"v": 1, "source": "live", "data": {"logged_in": true}}
```

---

### GET /api/v1/ai/chatgpt/login/start

Requires `it_admin`. **Loopback-only** — returns `local_only` (403) if the request comes through the reverse proxy (`X-CHENG-Proxy` header present) or is not from 127.x.
WHY: the OAuth callback is `http://127.0.0.1:<port>/auth/callback`; the browser must be on the same machine.

**Response (200):**
```json
{
  "v": 1,
  "source": "live",
  "data": {
    "authorize_url": "https://auth.openai.com/api/accounts/authorize?client_id=...&code_challenge=...&...",
    "redirect_uri": "http://127.0.0.1:8765/auth/callback"
  }
}
```

**Error (403):** `{"error": {"code": "local_only", "msg": "SIWC login must be initiated from the local machine"}}`

---

### GET /auth/callback

OAuth callback endpoint (not under `/api/v1/`). Registered as `redirect_uri` in the SIWC authorization request.
Validates state/nonce, exchanges the code, persists credentials, then redirects the browser.

- Success: `302 → /viewer/app.html?siwc_success=1`
- Error: `302 → /viewer/app.html?siwc_error=<code>`

Error codes: `missing_state`, `invalid_state`, `access_denied`, `registration_incomplete`, `invalid_id_token`, plus any OAuth error from the authorization server.

Tokens are **never** included in the redirect or any response body.

**UNVERIFIED** — id_token RS256 signature verification not yet implemented (JWKS fetch TODO).

## GET /api/v1/teamchat (live)

Port of the WebSocket-IRC gateway on the same host (a separate process; `FM_GW_PORT`, default 8766).

```json
{"v":1,"source":"live","data":{"port":8766}}
```

The chat frames themselves are in `tests/fixtures/golden/protocol_v1.json`.
