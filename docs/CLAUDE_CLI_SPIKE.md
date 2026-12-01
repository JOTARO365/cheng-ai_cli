# Claude CLI spike (T-05 prerequisite) — research, 2026-11-29

Status: **research done, measurements NOT done** (need `fm-claude` user from T-74 first).
Source: official Anthropic / Claude Code docs read 2026-11-29 (URLs below). Items marked UNSETTLED must be measured.

## Verdict on the user's choice (subscription login)

Docs lean **against** powering an always-on, multi-user service with a personal Pro/Max login:
- Consumer Terms §3 forbid automated / non-human access "Except when you are accessing our Services via an Anthropic API Key or where we otherwise explicitly permit it." (https://www.anthropic.com/legal/consumer-terms)
- Consumer Terms §2: you may not make your account available to anyone else.
- Claude Code legal page: developers building services "should use API key authentication through Claude Console"; advertised plan limits "assume ordinary, individual usage". (https://code.claude.com/docs/en/legal-and-compliance)
- An internal, non-resold company tool is not named as an exception — UNSETTLED; would need written confirmation from Anthropic.

Recommendation: same `claude_cli` lane design, but authenticate `fm-claude` with a **Console API key** (`ANTHROPIC_API_KEY`, `--bare`), workspace spend limit in Console + `--max-budget-usd` per call. User decision pending.

## 1. Headless flags (https://code.claude.com/docs/en/headless, /cli-reference)
- Pure completion call: `claude --bare -p "<prompt>" --tools "" --disallowedTools "mcp__*" --max-turns 1 --output-format json --no-session-persistence --system-prompt-file <file> --model <model>`
- `--bare` skips hooks/skills/plugins/MCP/CLAUDE.md and reads **only** `ANTHROPIC_API_KEY`/`apiKeyHelper` (never OAuth / `CLAUDE_CODE_OAUTH_TOKEN`).
- `-p` with no `--permission-mode` starts in Manual mode (denies calls needing approval); `--permission-prompts none` denies instead of waiting.
- `--json-schema '<schema>'` adds `structured_output`; `--max-budget-usd N` stops at client-side spend estimate.
- JSON output documented fields: `result`, `session_id`, `total_cost_usd` (estimate), `usage`, `structured_output`, `permission_denials`; subtypes `success`, `error_during_execution`, `error_max_budget_usd`. `is_error`/`num_turns`/`duration_ms`: UNSETTLED (verify with `jq 'keys'`).
- Exit: non-zero on failure; auth/limit failures print in `result` on stdout; numeric codes UNSETTLED. SIGTERM → 143.

## 2. Image input
- Read tool returns PNG/JPEG/GIF/WebP as visual content (≤128 MB): `--allowedTools "Read"` + absolute path in prompt (https://code.claude.com/docs/en/tools-reference).
- Base64 image blocks via `--input-format stream-json` on raw stdin: UNSETTLED (documented only through the Agent SDK).

## 3. Sessions
- No persistent session needed; each `-p` call is independent. Use `--no-session-persistence`, never `--continue` (ambiguous with parallel runs); `--resume <session_id>` only if needed.

## 4. Auth for a separate Linux user (https://code.claude.com/docs/en/authentication)
- Credentials: `~/.claude/.credentials.json` mode 0600 (`CLAUDE_CONFIG_DIR` relocates).
- Login as that user: `claude auth login` (copy URL to a browser elsewhere on headless boxes) or `claude setup-token` → 1-year token in `CLAUDE_CODE_OAUTH_TOKEN` (not read in `--bare`).
- Precedence: cloud vars > `ANTHROPIC_AUTH_TOKEN` > `ANTHROPIC_API_KEY` > `apiKeyHelper` > `CLAUDE_CODE_OAUTH_TOKEN` > `/login`. If `ANTHROPIC_API_KEY` is set, `-p` always uses it.
- Detect failure strings: `Not logged in · Please run /login`, `Login expired · Please run /login`, `Failed to authenticate: OAuth session expired...` (code `authentication_failed`). `claude auth status --text` shows `Sign-in ends:`.

## 5. Limits
- Pro/Max: 5-hour session limit + weekly limit, shared with claude.ai and IDE use. Messages `You've hit your session limit · resets ...` / weekly variant block until reset. Shape in `-p` JSON: UNSETTLED.
- `API Error: Request rejected (429)` = API-key rate limit; server throttling retried automatically.

## 6. Concurrency
- No documented cap on parallel `claude -p` under one login; they share one usage pool and one credential file (refresh coordinated). Real ceiling: UNSETTLED — measure.

## Still to measure once `fm-claude` exists
latency per call, parallel ceiling, exact JSON keys, exit codes for auth/limit/budget failures, image via stream-json.

## Sources
headless, cli-reference, authentication, troubleshoot-install, errors, legal-and-compliance, costs, tools-reference, agent-sdk/streaming-vs-single-mode (all under https://code.claude.com/docs/en/), https://www.anthropic.com/legal/consumer-terms, https://support.claude.com/en/articles/11145838-using-claude-code-with-your-pro-or-max-plan
