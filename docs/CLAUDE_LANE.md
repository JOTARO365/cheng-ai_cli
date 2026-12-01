# CLAUDE_LANE — Design Note
Date: 2026-11-29 (T-80 / T-05) · Updated: 2026-11-30 (FX-86: job on stdin, `--exec`, setup steps)

## 1. Purpose

This lane runs the Claude CLI (`claude -p`) in an isolated WSL Linux user (`fm-claude`)
so that the Windows control-plane process never touches Claude credentials directly and
the CLI process cannot reach the CHENG database or action-executor socket.

**Trial-grade isolation note**: any process running as the same Windows user that
launched WSL can call `wsl -u root` (on this machine the default WSL user is already
root); this is OS-level trial isolation, not production hardening.  Full hardening
requires a separate Windows service account.

**Subscription login is for the owner's trial only.**  Company use needs an API key or a
local model (see `docs/CLAUDE_CLI_SPIKE.md`).

---

## 2. Data flow

```
Windows control-plane (Python, LaneRunner)
  │  asyncio.create_subprocess_exec (never shell)
  │  wsl.exe -d Ubuntu -u fm-claude --exec /usr/local/sbin/fm-lane-claude
  │  job JSON ──► stdin
  ▼
fm-lane-claude (WSL user fm-claude)
  │  private dir /srv/fm/lanes/claude/job.XXXXXXXX  (removed on exit)
  │  validates the job, writes prompt.txt / system.txt there
  │  ulimit + timeout (signals the CLI's whole process group)
  ▼
  claude [--bare] -p --output-format json --no-session-persistence
         --tools "" --disallowedTools "mcp__*" --max-turns 1
         --model <model> [--system-prompt-file system.txt]   < prompt.txt
  ▼
fm-lane-claude prints one JSON object on stdout
  ▼
LaneRunner parses it, fires the audit callback ──► ClaudeCliProvider ──► ChatResult
```

- `--exec` is required: `fm-claude` has a `nologin` shell, and `wsl.exe -u fm-claude -- cmd`
  runs the command through that shell ("This account is currently not available").
- Nothing is written to the Windows disk, so the lane keeps working after
  `wsl_mount_lockdown.sh` removes `fm-claude`'s access to `/mnt/c` and `/mnt/d`.
- The runner waits `timeout_sec` + 15 s, then kills `wsl.exe` as a backstop.

---

## 3. Job format (stdin of fm-lane-claude)

```json
{
  "job_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
  "kind": "claude",
  "template_id": "claude.analyze",
  "prompt": "…",
  "system_prompt": "…",
  "model": "claude-opus-4-5",
  "max_turns": 1,
  "timeout_sec": 60,
  "auth_mode": "subscription"
}
```

The wrapper rejects a job before starting the CLI when: stdin is not a UTF-8 JSON object
or is over 2 MB; `template_id` is not in its built-in registry; `kind` does not match the
template; `timeout_sec` is not an integer 1–300; `model` does not match
`[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,63}`; the prompt is empty.

**`auth_mode`** (`FM_CLAUDE_AUTH_MODE`):

| value          | wrapper behaviour                                              |
|----------------|----------------------------------------------------------------|
| `subscription` | No `--bare`; CLI reads the OAuth session from `~/.claude/.credentials.json`.  Default. |
| `api_key`      | Adds `--bare`; CLI reads `ANTHROPIC_API_KEY` from the lane user's environment.  The runner does not forward the key from Windows, and no step below sets it up yet. |

**Job kinds:**

| kind           | action                                                    |
|----------------|-----------------------------------------------------------|
| `claude`       | query via `claude -p`                                     |
| `health`       | `claude auth status --text` (exit 0 logged in, 1 not); returns `logged_in` |
| `login_start`  | returns `unverified` — log in from a terminal (§8 step 4) |
| `login_finish` | returns `unverified`                                      |

---

## 4. Result format (stdout of fm-lane-claude)

Always one JSON object.  CLI stderr stays inside the job directory.

```json
{"ok": true, "kind": "claude", "result": "…", "usage": {"in": 150, "out": 42, "cost_usd": 0.00123}, "exit_code": 0}
{"ok": true, "kind": "health", "logged_in": true, "plan_line": "Sign-in ends: 2026-12-15"}
{"ok": false, "kind": "claude", "error": "not_logged_in", "detail": "Not logged in · Please run /login"}
```

---

## 5. Error codes

A query succeeds only when the CLI exits 0 with a JSON `result` and no `is_error`.
The strings below are looked for **only in failed runs**, so a model reply that mentions
them is not misread.

| condition / substring (case-insensitive)                     | error code         |
|--------------------------------------------------------------|--------------------|
| `Not logged in`, `Please run /login`, `Login expired`, `authentication_failed`, `Failed to authenticate` | `not_logged_in` |
| `session limit`, `weekly limit`, `You've hit your`           | `limit`            |
| job timed out                                                | `timeout`          |
| output over `FM_LANE_MAX_OUTPUT_BYTES` (default 512 KB)      | `output_too_large` |
| no lane user, wrapper, job directory, or `claude` binary     | `not_installed`    |
| any other non-zero exit                                      | `error`            |

The provider raises `ProviderError` with the code; it **never** retries on `not_logged_in`
and **never** attempts an automatic re-login.

---

## 6. Security constraints

- `fm-lane-claude` is owned by root, mode 755.
- The job root `/srv/fm/lanes/claude` is owned by `fm-claude`, mode 700; job directories
  are created with umask 077 and deleted when the wrapper exits.
- Prompt text travels on stdin; it is **never** an argv element.
- The template registry is hard-coded in the root-owned wrapper.
- The wrapper sets a fixed `PATH` (the Windows `PATH` that WSL appends is dropped).
- `ulimit -v 1048576` (1 GB virtual memory) and `ulimit -t 300`; see §7.
- `fm-claude` has no sudo rights, no docker group, no login shell, locked password.
- Every run produces one audit record (default: `AUDIT claude_cli lane …` in the log).

---

## 7. Tests and unverified items

```powershell
cd D:\claude_workspace\ai-agent-cli
.\.venv\Scripts\python.exe -m pytest tests/floormon/test_lanes.py -q
.\.venv\Scripts\python.exe -m pytest tests/providers/test_claude_cli.py -q
wsl -d Ubuntu -u nobody --exec bash /mnt/d/claude_workspace/ai-agent-cli/tests/floormon/test_lane_wrapper.sh
```

The shell test uses a fake `claude`, needs no root, and installs nothing (run it before the
mount lockdown, or as root after it).

Not verified, because the real CLI is not installed yet:

- Whether the CLI starts under `ulimit -v 1048576` (§8 step 3 checks this).
- The JSON keys and the exit codes for auth and limit failures.
- The text of `claude auth status --text`.
- `ps -o user=` of a running `claude` process is `fm-claude` (FX-86 acceptance).
- Parallel call ceiling under one login; image input.

Still open from FX-86: the call budget counts only successful calls, lives in memory, and
has no daily limit.

---

## 8. Setup — the owner runs these, in order (PowerShell)

Stop at the first step that fails.

1. Create the lane user, job directory, and wrapper (root):
   ```powershell
   wsl -d Ubuntu -u root --exec bash /mnt/d/claude_workspace/ai-agent-cli/scripts/ops/users/provision_claude_lane.sh
   ```
2. Install the Claude CLI for `fm-claude` (official native installer; goes to `~/.local/bin/claude`):
   ```powershell
   wsl -d Ubuntu -u fm-claude --cd /home/fm-claude --exec bash -c "curl -fsSL https://claude.ai/install.sh | bash"
   ```
3. Check the CLI starts under the wrapper's memory cap.  Expected: a version number.
   If it fails, do not continue — the cap in the wrapper must change first.
   ```powershell
   wsl -d Ubuntu -u fm-claude --cd /home/fm-claude --exec bash -c "ulimit -v 1048576; ~/.local/bin/claude --version"
   ```
4. Sign in yourself (open the printed URL in the browser):
   ```powershell
   wsl -d Ubuntu -u fm-claude --cd /home/fm-claude --exec env SHELL=/bin/bash /home/fm-claude/.local/bin/claude auth login
   ```
5. Check from the app side.  Expected `state: connected`, then a short reply.  The second
   command uses a little of the plan quota; `sonnet` uses less than the default model.
   ```powershell
   cd D:\claude_workspace\ai-agent-cli
   .\.venv\Scripts\python.exe -c "from ai.providers.claude_cli import ClaudeCliProvider as P; print(P().health_detail())"
   $env:FM_CLAUDE_MODEL="sonnet"
   .\.venv\Scripts\python.exe -c "from ai.providers.claude_cli import ClaudeCliProvider as P; print(P().chat([{'role':'user','content':'Reply with ok'}]).text)"
   ```
6. Block Windows drives for other WSL users (root).
   **`wsl --shutdown` stops every WSL distro and Docker, including `xauusd_pg` and
   `cheng_pg`.**  Pick a moment when that is safe.
   ```powershell
   wsl -d Ubuntu -u root --exec bash /mnt/d/claude_workspace/ai-agent-cli/scripts/ops/users/wsl_mount_lockdown.sh
   wsl --shutdown
   ```
7. Verify isolation (root), then repeat the first command of step 5:
   ```powershell
   wsl -d Ubuntu -u root --exec bash /mnt/d/claude_workspace/ai-agent-cli/scripts/ops/users/fm-verify.sh
   ```
8. Turn the adapter on: choose "Claude (CLI lane)" in the app's provider setting
   (`POST /api/v1/ai/provider`), or set `FM_LLM_PROVIDER=claude_cli`.  A saved choice
   takes precedence over the variable.

Undo: `scripts/ops/users/deprovision_claude_lane.sh` (root); for step 6 remove the
`[automount]` block from `/etc/wsl.conf` and run `wsl --shutdown`.
