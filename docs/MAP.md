# MAP.md - ai-agent-cli (CHENG AI), draft 2026-11-26

Status: DRAFT built from file structure and README; owner has not reviewed it. Rule: a commit that adds or changes a feature also updates this file; read it before starting work. Existing docs: `docs/ARCHITECTURE*.md`, `HARNESS.md`, `GAPS.md`, `TASKS.md`; session context in `.claude/context/`.

## Overview
- Python, local-first terminal AI agent over Ollama (hybrid since 2026-06-14), also an IT monitor for Windows AD / Event Log. Entry: `cheng.py` (925 lines), `cheng_tui.py` (Textual TUI), `bin/*.cmd`.
- Monitor flow: Collector -> Rule Engine -> AI -> Alert. Phase 1 core is monitor and alert only, no auto-fix (do not change rule thresholds or AD logic without understanding the whole flow).
- Tests: `python -m pytest -q`, offline (Ollama/AD/network mocked). README says 153 tests; there are 40 `tests/test_*.py` files (count not re-run).

## Parts | files | tests
| Part | Files | Tests |
|---|---|---|
| Brain / agent loop | `ai/brain.py` (810), `prompts.py`, `parallel.py`, `escalate.py`, `pydantic_agent.py`, `langchain_adapter.py` | test_brain, test_brain_remote, test_router, test_parallel, test_pydantic_agent, test_retry |
| Tool belt | `ai/{fs_tools,excel_tools,code_tools,memory_tools,mcp_client,hooks,skills,auth}.py` | test_fs_tools, test_excel_tools, test_code_tools, test_memory, test_mcp_client, test_hooks, test_skills, test_auth, test_tool_gating |
| Monitor | `collectors/{eventlog,ping}.py`, `engine/{rules,thresholds}.py`, `alert/dispatch.py` | test_eventlog, test_rules |
| Storage | `storage/db.py` (498) | possibly via test_sessions / test_usage (not verified) |
| Tool server for Open WebUI | `webtools/server.py` | test_tool_server, test_web_tools |
| MCP servers | `mcp_servers/search_server.py` | test_search_mcp_server |
| TUI / commands | `cheng_tui.py`, `cheng.py` | test_tui, test_cli_commands, test_handle_command |
| Skills (runbooks) | `skills/*.md` | test_skills |

## Gaps visible from the structure (not decisions)
- `alert/dispatch.py` (the alert path) and `collectors/ping.py` have no test that names them. Write a characterization test before editing them.
- Windows-only collectors (AD / Event Log) are mocked, so real-environment behavior is untested by the suite.

## Rejected / not doing
- Phase 1: no auto-fix (per `.claude/CLAUDE.md`).

## Gotchas
(empty; add from `.claude/context/continue.md`)

## Floor Monitor (floormon/) — added 2026-11-29

| Part | Key files | Tests |
|---|---|---|
| Server routes | `floormon/server/app.py` (`_serve_building_path`, `/floors/{building_id}/building.json`, `/floors/{filename:path}`) | `tests/floormon/test_server.py` (56), `tests/floormon/test_building_route.py` (22) |
| REST API v1 | `floormon/server/api_v1.py` (`create_router`; GET `/api/v1/status`, `/api/v1/incidents`; mock routes guarded by `FM_MOCK_API=1`) | `tests/floormon/test_api_v1.py` (40) |
| Mock API store | `floormon/server/mock_api.py` (`MockStore`, `get_mock_store`, `mock_enabled`); seed data in `floormon/server/mock_data/*.json` (18 files) | `tests/floormon/test_api_v1.py` |
| Server entry point | `floormon/server/run.py` (`_merge_floors`, `FM_MONITOR_FLOORS`, `FM_MOCK_API` loopback guard) | included in `test_building_route.py`, `test_api_v1.py` |
| Blueprint app page | `floormon/viewer/app.html`, `app.css` (blueprint theme), `app-api.js` (fetch wrapper, 10 s timeout, `{source,data}` envelope), `app-main.js` (tab/view controller, mock badge, never-blank cards) | `tests/floormon/viewer/test_app_api.mjs` (12) |
| API contract | `docs/API_V1.md` (routes, envelope, error codes, sample requests/responses) | — |
| Viewer JS | `floormon/viewer/viewer.js` (`setStatuses`→`_updateRoomStatuses` §5.1, `_labelAnchor` widest-row for cells rooms, `_drawLabels`), `floormon/viewer/net.js` | `tests/floormon/viewer/test_net.mjs` (20), `test_room_status.mjs` (6), `test_room_label.mjs` (4), `test_parser.mjs` (749) |
| Floor validator | `floormon/floors/validator.py` (`validate_building`, `validate_floor`) | `tests/floormon/test_floor_validator.py` (308) |
| Analyzer | `floormon/analyzer/engine.py` | `tests/floormon/test_analyzer_fx74.py` (21), `test_analyzer.py` (15) |
| Lab / simulator | `floormon/lab/runner.py`, `floormon/runtime.py` | `tests/floormon/test_lab.py` (35), `test_e2e_gate_b.py` (11) |
| Field work orders (T-25/T-27) | `floormon/workorder/` (`service.py` sync + locked-step confirm, `impact.py` what a device cuts, `generate.py`), `floormon/server/fieldorder_api.py` (`/api/v1/fieldorders`; writes `fieldorder_locked_confirmed` to the audit trail), `floormon/viewer/app-fieldorder.js`; draft of the confirm button `docs/prototypes/workorder-confirm-locked.html` (not in the app yet) | `tests/floormon/test_workorder*.py`, `test_fieldorder_api.py`, `test_workorder_confirm.py` |
| Store | `floormon/store/pg_store.py`, `protocol.py` | `tests/floormon/test_store.py` (20) |

### viewer.js exports (for Node tests)
`setStatuses`, `setDeviceTypes`, `loadFloor`, `_statuses`, `_deviceTypes`, `_devices`, `_rooms`, `_labelAnchor`, `loadBuilding`, `switchFloor`, `BUILDING_ALLOWLIST`, `_buildingFloors`, `_floorStatusCache`

### Key env vars
- `FM_MONITOR_FLOORS` — comma-separated floor IDs (default `office1`)
- `FM_SERVER_PORT` — HTTP port (default 8765)
- `FM_PROBE_INTERVAL_S` — probe interval seconds (default 3)
- `FM_ALLOWED_ORIGINS` — extra WS origin allowlist (comma-separated)
- `FM_DEV_STUB_AUTH` — `1` to enable stub auth (loopback only)
- `FM_MOCK_API` — `1` to enable in-memory mock REST API (loopback only; refused on non-loopback host)

## Claude lane + AI provider management — added 2026-11-29

| Part | Key files | Tests |
|---|---|---|
| Lane runner (Python) | `floormon/lanes/runner.py` (`LaneRunner`, `LaneResult`, `LaneError`); `floormon/lanes/lane_templates.yaml` (5 templates); `floormon/lanes/__init__.py` | `tests/floormon/test_lanes.py` (14) |
| Wrapper (bash) | `deploy/ops/fm-lane-claude` (root:root 755; job kinds: health/claude/login_start/login_finish; `detect_failure`; ulimit; timeout) | `bash -n` syntax check |
| Ops scripts (bash) | `scripts/ops/users/provision_claude_lane.sh`, `deprovision_claude_lane.sh`, `wsl_mount_lockdown.sh`, `fm-verify.sh` — idempotent; run as root in WSL | `bash -n` syntax check |
| Claude CLI provider | `ai/providers/claude_cli.py` (`ClaudeCliProvider`; budget guard 20 calls/hr; `health_detail()`; failure string detection) | `tests/providers/test_claude_cli.py` (17) |
| Gemini provider | `ai/providers/gemini.py` (`GeminiProvider`; plain httpx; no SDK) | `tests/providers/test_contract.py` |
| Provider catalogue + secrets | `floormon/server/ai_config.py` (`PROVIDERS` 7 entries incl. gemini+deepseek+chatgpt_siwc; `set_api_key`/`get_api_key`; `list_providers` w/ `key_hint`+`icon`+`data_residency_warning`; secrets at `%LOCALAPPDATA%\vissanic\secrets\`) | `tests/floormon/test_api_v1_ai.py` |
| Status cache | `floormon/server/ai_status_cache.py` (60-s in-memory cache; `get_cached_status`; `invalidate`) | — |
| AI API routes (new) | `floormon/server/api_v1.py` — `GET /api/v1/ai/status` (public), `GET /api/v1/ai/providers` (it_admin), `POST /api/v1/ai/provider` (it_admin+Origin), `POST /api/v1/ai/provider/test`, `POST /api/v1/ai/claude/login/start`, `POST /api/v1/ai/claude/login/finish`, `GET /api/v1/ai/chatgpt/login/start` (loopback-only) | `tests/floormon/test_api_v1_ai.py` (18) |
| SIWC OAuth flow | `floormon/server/siwc.py` (PKCE S256, state/nonce, dynamic client registration, token exchange, refresh, credential storage; `SIWCError`; `create_callback_router()`) + `GET /auth/callback` (root-level, mounted via `app.py`) | `tests/floormon/test_siwc.py` (28) |
| ChatGPT SIWC adapter | `ai/providers/chatgpt_siwc.py` (`ChatGPTSIWCProvider`; bearer token from SIWC credentials; refresh near-expiry; retry once on token_expired; UNVERIFIED: exact Responses API base URL) | — |
| Design note | `docs/CLAUDE_LANE.md` (data flow, job file format, failure string table, security constraints, UNVERIFIED items) | — |
| Provider icons | `floormon/viewer/img/providers/{claude,anthropic,openai,googlegemini,ollama}.svg` (Simple Icons 13.21.0 CC0); DeepSeek has no icon (UI uses initials "DS") | — |

### Lane-specific env vars
- `FM_CLAUDE_MAX_CALLS_PER_HOUR` — budget cap for `ClaudeCliProvider` (default 20)
- `FM_SECRETS_DIR` — override secrets directory (default `%LOCALAPPDATA%\vissanic\secrets` on Windows)
- `FM_AI_STATUS_CACHE_TTL_S` — provider status cache TTL seconds (default 60)
- `FM_SERVER_PORT` — port for SIWC redirect_uri construction (default 8765)
- `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY` — provider API keys (or store via `POST /api/v1/ai/provider`)
- `OLLAMA_HOST` — Ollama base URL (default `http://127.0.0.1:11434`)
- SIWC credentials stored at `%LOCALAPPDATA%\vissanic\secrets\chatgpt_siwc.json` and `chatgpt_siwc_registration.json` (atomic write, never logged)

### Trial-grade isolation note
WSL lane isolation is trial-grade: any process running as the same Windows user can invoke `wsl -u root`. The fm-claude WSL user restricts blast radius within WSL but does not stop a Windows-level compromise. See `docs/CLAUDE_LANE.md` §Security for the full constraint list.
