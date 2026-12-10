"""Read a floor picture with the Codex CLI signed in on this machine.

Codex is an agent: by default it can run shell commands and open files.  A floor
picture is untrusted input, so every such tool is switched off, the run happens
in an empty temporary directory, the owner's Codex settings are ignored (they
allow writing to the disk), and the reply is forced into the drawing-operation
schema.  Checked on codex-cli 0.166.0 (2026-11-30): with these settings a request
to read a local file produced no tool call and no file content.

The picture leaves this machine (OpenAI, under the owner's ChatGPT account).
Trial use by the owner only (docs/CLI_LANES_SPIKE.md).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

from floormon.hardening import switches
from floormon.userfloors.draft import OPS_SCHEMA, DraftError

log = logging.getLogger(__name__)

TIMEOUT_SEC = 180

DISABLED_FEATURES = (
    "shell_tool", "unified_exec", "view_image", "apps", "plugins", "remote_plugin",
    "browser_use", "browser_use_external", "in_app_browser", "computer_use",
    "image_generation", "multi_agent", "hooks", "goals", "tool_suggest", "skill_search",
    "skill_mcp_dependency_install", "workspace_dependencies", "shell_snapshot",
    "code_mode_host", "sleep_tool",
)
_SECRET_ENV_RE = re.compile(r"KEY|TOKEN|SECRET|PASS|CREDENTIAL|^FM_", re.IGNORECASE)


def _launcher() -> list[str] | None:
    """[node, codex.js] for the npm install, or the native binary.

    WHY not the .cmd shim: it runs through cmd.exe, which re-parses arguments.
    """
    found = shutil.which("codex")
    if not found:
        return None
    path = Path(found)
    script = path.parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
    node = shutil.which("node")
    if script.is_file() and node:
        return [node, str(script)]
    if path.suffix.lower() in (".cmd", ".bat", ".ps1"):
        return None
    return [str(path)]


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True, timeout=10, check=False)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.kill()


def _failure(output: str) -> DraftError:
    text = output.lower()
    if any(s in text for s in ("usage limit", "rate limit", "quota", "429")):
        return DraftError("the Codex usage limit is reached", "ai_limit")
    if any(s in text for s in ("not logged in", "codex login", "401 unauthorized", "sign in again")):
        return DraftError("Codex is not signed in: run 'codex login'", "ai_login")
    return DraftError("the Codex run failed", "draft_failed")


def _error_events(stdout: str) -> str:
    """Only Codex's own error messages, never the model's reply text."""
    messages = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        if event.get("type") in ("error", "turn.failed") or item.get("type") == "error":
            messages.append(json.dumps(event))
    return "\n".join(messages)


class CodexVision:
    name = "Codex CLI (OpenAI)"

    def __init__(self, launcher: list[str], *, model: str = "",
                 timeout_sec: float = TIMEOUT_SEC) -> None:
        self._launcher = launcher
        self._model = model
        self._timeout = timeout_sec

    @classmethod
    def find(cls) -> "CodexVision | None":
        launcher = _launcher()
        return cls(launcher, model=os.getenv("FM_CODEX_MODEL", "")) if launcher else None

    def command(self, work: Path, image: Path) -> list[str]:
        """argv for one run.  The prompt goes on stdin, never into argv."""
        cmd = self._launcher + [
            "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
            "--ignore-user-config", "--ignore-rules", "--color", "never", "--json",
            "-c", 'approval_policy="never"',
            "-c", 'web_search="disabled"',
            "-c", 'model_reasoning_effort="medium"',
            "-C", str(work),
            "--output-schema", str(work / "schema.json"),
            "-o", str(work / "reply.txt"),
        ]
        for feature in DISABLED_FEATURES:
            cmd += ["--disable", feature]
        if self._model:
            cmd += ["--model", self._model]
        return cmd + ["--image", str(image), "-"]

    def __call__(self, prompt: str, image: bytes, mime: str) -> str:
        if not switches.ai_on():          # kill switch FM_AI=off, again where it leaves
            raise DraftError("AI is switched off on this system", "ai_off")
        env = {k: v for k, v in os.environ.items() if not _SECRET_ENV_RE.search(k)}
        with tempfile.TemporaryDirectory(prefix="fm-codex-") as tmp:
            work = Path(tmp)
            picture = work / ("plan.png" if mime == "image/png" else "plan.jpg")
            picture.write_bytes(image)
            (work / "schema.json").write_text(json.dumps(OPS_SCHEMA), encoding="utf-8")
            try:
                proc = subprocess.Popen(
                    self.command(work, picture), cwd=work, env=env,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    start_new_session=True)
            except OSError as exc:
                raise DraftError("Codex could not be started", "ai_missing") from exc
            try:
                out, err = proc.communicate(prompt.encode("utf-8"), timeout=self._timeout)
            except subprocess.TimeoutExpired as exc:
                _kill_tree(proc)
                proc.communicate()
                raise DraftError("Codex took too long", "ai_timeout") from exc
            reply = work / "reply.txt"
            if proc.returncode == 0 and reply.is_file():
                return reply.read_text(encoding="utf-8", errors="replace")
            detail = _error_events(out.decode("utf-8", "replace")) + "\n" \
                + err.decode("utf-8", "replace")[-2000:]
            log.warning("codex run failed rc=%s: %s", proc.returncode, detail[-600:])
            raise _failure(detail)
