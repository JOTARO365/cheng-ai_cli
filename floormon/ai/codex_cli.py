"""Ask the Codex CLI signed in on this machine (the owner's ChatGPT account).

Codex is an agent: by default it can run shell commands and open files, and what
it is asked includes names typed by other people.  So every tool is switched
off, the sandbox is read-only, the run happens in an empty temporary directory,
the owner's Codex settings are ignored (they may allow more), secrets are kept
out of its environment, and a reply that came with any tool use is thrown away.

What is asked leaves the machine (OpenAI, under that ChatGPT account).  Trial use
by the owner only: the service refuses everyone else.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
from pathlib import Path

from floormon.userfloors.codex_vision import (
    DISABLED_FEATURES, _SECRET_ENV_RE, _error_events, _kill_tree, _launcher)

log = logging.getLogger(__name__)

TIMEOUT_SEC = 110                 # the browser gives up at 130
STATUS_TIMEOUT_SEC = 25
REPLY_MAX = 20000
DEFAULT_MODEL = "default"         # leave the choice to Codex

# Switched on by default in codex-cli 0.166.0 and able to act, beyond what the
# picture reader already turns off.
MORE_DISABLED = (
    "browser_use_full_cdp_access", "browser_annotation_api", "in_app_local_automation",
    "worktrees", "daemon_auto_start", "plugin_discovery_prefetch", "plugin_sharing",
)
# Things a turn may report that do nothing outside the reply.
HARMLESS_ITEMS = frozenset({"agent_message", "reasoning", "error", "todo_list"})


class CodexError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _environment() -> dict:
    return {k: v for k, v in os.environ.items() if not _SECRET_ENV_RE.search(k)}


def looks_ready() -> bool:
    """Cheap check for the settings page: installed and a sign-in file exists (never read)."""
    home = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
    return _launcher() is not None and (home / "auth.json").is_file()


def state() -> str:
    """"connected", "not_installed", "not_logged_in" or "provider_error".  Sends nothing."""
    launcher = _launcher()
    if not launcher:
        return "not_installed"
    try:
        done = subprocess.run(launcher + ["login", "status"], capture_output=True, check=False,
                              timeout=STATUS_TIMEOUT_SEC, env=_environment(),
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "provider_error"
    said = (done.stdout + done.stderr).decode("utf-8", "replace").lower()   # never logged
    if done.returncode == 0 and "logged in" in said and "not logged in" not in said:
        return "connected"
    return "not_logged_in"


def models() -> tuple[list[str], dict]:
    """(model names, {name: efforts}) from the list Codex keeps for itself; empty without it.

    "ultra" is left out: it hands work to other agents."""
    home = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
    names, efforts = [], {}
    try:
        listed = json.loads((home / "models_cache.json").read_text(encoding="utf-8"))["models"]
        for entry in listed:
            if entry.get("visibility") != "list":
                continue
            names.append(str(entry["slug"]))
            efforts[names[-1]] = [level["effort"] for level in entry.get("supported_reasoning_levels", [])
                                  if level.get("effort") != "ultra"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [], {}
    return names, efforts


def command(launcher: list[str], work: Path, model: str, effort: str = "") -> list[str]:
    """argv for one question.  The prompt goes on stdin, never into argv."""
    cmd = launcher + [
        "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
        "--ignore-user-config", "--ignore-rules", "--color", "never", "--json",
        "-c", 'approval_policy="never"',
        "-c", 'web_search="disabled"',
        "-c", f'model_reasoning_effort="{effort or "medium"}"',
        "-C", str(work),
        "-o", str(work / "reply.txt"),
    ]
    for feature in DISABLED_FEATURES + MORE_DISABLED:
        cmd += ["--disable", feature]
    if model and model != DEFAULT_MODEL:
        cmd += ["--model", model]
    return cmd + ["-"]


def build_prompt(messages: list[dict], system: str) -> str:
    return "\n\n".join(part for part in (
        system,
        "You are answering inside a web page: reply with text only and use no tools.\n"
        "The conversation so far, oldest first, as JSON. Reply to the last \"user\" message.",
        "<conversation>\n" + json.dumps(messages, ensure_ascii=False) + "\n</conversation>",
    ) if part)


def read_events(stdout: str) -> tuple[list[str], dict]:
    """(kinds of anything that was not just talking, {"in": tokens, "out": tokens})."""
    acted: list[str] = []
    usage = {"in": 0, "out": 0}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") not in HARMLESS_ITEMS:
            acted.append(str(item.get("type"))[:40])
        counted = event.get("usage")
        if event.get("type") == "turn.completed" and isinstance(counted, dict):
            for key, name in (("in", "input_tokens"), ("out", "output_tokens")):
                if isinstance(counted.get(name), int):
                    usage[key] += counted[name]
    return acted, usage


def _failure_code(detail: str) -> str:
    text = detail.lower()
    if any(s in text for s in ("usage limit", "rate limit", "quota", "429")):
        return "usage_limit"
    if any(s in text for s in ("not logged in", "codex login", "401 unauthorized", "sign in again")):
        return "not_logged_in"
    return "provider_error"


def ask(messages: list[dict], system: str = "", model: str = DEFAULT_MODEL,
        *, timeout_sec: float = TIMEOUT_SEC, effort: str = "") -> tuple[str, dict]:
    """(answer, usage) for a conversation.  Blocking; CodexError otherwise."""
    launcher = _launcher()
    if not launcher:
        raise CodexError("not_installed")
    with tempfile.TemporaryDirectory(prefix="fm-codex-ask-") as tmp:
        work = Path(tmp)
        try:
            proc = subprocess.Popen(
                command(launcher, work, model, effort), cwd=work, env=_environment(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True)
        except OSError:
            raise CodexError("not_installed") from None
        try:
            out, err = proc.communicate(build_prompt(messages, system).encode("utf-8"),
                                        timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.communicate()
            raise CodexError("timeout") from None
        stdout = out.decode("utf-8", "replace")
        acted, usage = read_events(stdout)
        if acted:
            log.warning("codex ask: reply discarded, it used tools: %s", sorted(set(acted)))
            raise CodexError("tool_attempt")
        reply = work / "reply.txt"
        if proc.returncode != 0 or not reply.is_file():
            detail = _error_events(stdout) + "\n" + err.decode("utf-8", "replace")[-2000:]
            code = _failure_code(detail)
            log.warning("codex ask failed rc=%s: %s", proc.returncode, code)
            raise CodexError(code)
        text = reply.read_text(encoding="utf-8", errors="replace").strip()[:REPLY_MAX]
    if not text:
        raise CodexError("no_text")
    return text, usage
