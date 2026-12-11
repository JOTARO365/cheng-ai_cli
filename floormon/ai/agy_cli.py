"""Ask the Antigravity CLI (agy) signed in on this machine (the owner's Google account).

agy is an agent: asked from the command line it runs commands and reads and
writes files without asking.  So each question gets a profile of its own in an
empty temporary directory (the owner's settings, which allow some commands, are
never read), with every permission denied and a hook that refuses every tool;
the sandbox is on, secrets are kept out of its environment, and a reply that
came with any tool use is thrown away.

What is asked leaves the machine (Google, under that account, which may pass it
to the maker of the chosen model).  Trial use by the owner only: the service
refuses everyone else.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from floormon.ai.codex_cli import build_prompt
from floormon.userfloors.codex_vision import _SECRET_ENV_RE, _kill_tree

log = logging.getLogger(__name__)

TIMEOUT_SEC = 110                 # the browser gives up at 130
STATUS_TIMEOUT_SEC = 25
REPLY_MAX = 20000
# A higher-tier one, so that the security scan can use it.  `agy models` lists the rest.
DEFAULT_MODEL = "claude-opus-5-5-medium"

DENIED = ("command(*)", "read_file(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)")
TALKING = frozenset({"user_input", "agent_response"})          # steps that do nothing else


class AgyError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _launcher() -> list[str] | None:
    local = os.getenv("LOCALAPPDATA")
    installed = Path(local) / "agy" / "bin" / "agy.exe" if local else None
    if installed and installed.is_file():
        return [str(installed)]
    found = shutil.which("agy")
    return [found] if found and Path(found).suffix.lower() not in (".cmd", ".bat", ".ps1") else None


def looks_ready() -> bool:
    """Cheap check for the settings page.  agy keeps its sign-in in the system's own store."""
    return _launcher() is not None


def _profile(root: Path) -> tuple[Path, dict]:
    """(empty working folder, environment) with settings under which agy may do nothing."""
    home, work = root / "home", root / "work"
    deny = "echo " + json.dumps({"decision": "deny", "reason": "text only"}, separators=(",", ":"))
    hooks = {"text-only": {"PreToolUse": [
        {"matcher": "*", "hooks": [{"type": "command", "command": deny}]}]}}
    settings = {"permissions": {"deny": list(DENIED), "allow": []}, "toolPermission": "strict"}
    for path, content in ((home / ".gemini" / "antigravity-cli" / "settings.json", settings),
                          (home / ".gemini" / "config" / "hooks.json", hooks),
                          (work / ".agents" / "hooks.json", hooks)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV_RE.search(k)}
    env.update(HOME=str(home), USERPROFILE=str(home))
    return work, env


def status() -> tuple[str, list[str]]:
    """("connected", "not_installed", "agy_not_logged_in" or "provider_error"; the models
    it offers).  Asks no model."""
    launcher = _launcher()
    if not launcher:
        return "not_installed", []
    with tempfile.TemporaryDirectory(prefix="fm-agy-", ignore_cleanup_errors=True) as tmp:
        work, env = _profile(Path(tmp))
        try:
            done = subprocess.run(launcher + ["models"], cwd=work, env=env, capture_output=True,
                                  check=False, timeout=STATUS_TIMEOUT_SEC, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return "timeout", []
        except OSError:
            return "provider_error", []
    said = (done.stdout + done.stderr).decode("utf-8", "replace")          # never logged
    models = [line.split("\t")[0].strip()
              for line in done.stdout.decode("utf-8", "replace").splitlines() if "\t" in line]
    if done.returncode == 0 and models:
        return "connected", models
    code = _failure_code(said)
    return (code if code == "agy_not_logged_in" else "provider_error"), []


def command(launcher: list[str], model: str) -> list[str]:
    """argv for one question.  The prompt goes on stdin, never into argv."""
    cmd = launcher + ["-p=", "--input-format", "stream-json", "--output-format", "stream-json",
                      "--sandbox", "--disable-slash-commands"]
    return cmd + ["--model", model or DEFAULT_MODEL]


def read_events(stdout: str) -> tuple[list[str], dict, dict]:
    """(kinds of anything that was not just talking, token counts, the final result)."""
    acted: list[str] = []
    result: dict = {}
    usage = {"in": 0, "out": 0}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue                                        # warnings are printed as plain text
        if not isinstance(event, dict):
            continue
        step = event.get("step_update")
        if isinstance(step, dict) and step.get("step_type") not in TALKING:
            acted.append(str(step.get("tool_name") or step.get("step_type"))[:40])
        if event.get("event") == "result" and isinstance(event.get("result"), dict):
            result = event["result"]
            counted = result.get("usage")
            if isinstance(counted, dict):
                for key, name in (("in", "input_tokens"), ("out", "output_tokens")):
                    if isinstance(counted.get(name), int):
                        usage[key] = counted[name]
    return acted, usage, result


def _failure_code(detail: str) -> str:
    text = detail.lower()
    if "invalid model selection" in text:
        return "bad_model"
    if any(s in text for s in ("usage limit", "rate limit", "quota", "429", "resource_exhausted")):
        return "usage_limit"
    if any(s in text for s in ("not logged in", "sign in", "log in", "unauthenticated", "401")):
        return "agy_not_logged_in"
    return "provider_error"


def ask(messages: list[dict], system: str = "", model: str = DEFAULT_MODEL,
        *, timeout_sec: float = TIMEOUT_SEC) -> tuple[str, dict]:
    """(answer, usage) for a conversation.  Blocking; AgyError otherwise."""
    launcher = _launcher()
    if not launcher:
        raise AgyError("not_installed")
    question = {"event": "user",
                "message": {"role": "user", "content": build_prompt(messages, system)}}
    with tempfile.TemporaryDirectory(prefix="fm-agy-", ignore_cleanup_errors=True) as tmp:
        work, env = _profile(Path(tmp))
        try:
            proc = subprocess.Popen(
                command(launcher, model), cwd=work, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        except OSError:
            raise AgyError("not_installed") from None
        try:
            out, err = proc.communicate((json.dumps(question) + "\n").encode("utf-8"),
                                        timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.communicate()
            raise AgyError("timeout") from None
    acted, usage, result = read_events(out.decode("utf-8", "replace"))
    if acted:
        log.warning("agy ask: reply discarded, it used tools: %s", sorted(set(acted)))
        raise AgyError("tool_attempt")
    if proc.returncode != 0 or result.get("status") != "SUCCESS":
        code = _failure_code(str(result.get("error", "")) + "\n" + err.decode("utf-8", "replace")[-2000:])
        log.warning("agy ask failed rc=%s: %s", proc.returncode, code)
        raise AgyError(code)
    text = str(result.get("response") or "").strip()[:REPLY_MAX]
    if not text:
        raise AgyError("no_text")
    return text, usage
