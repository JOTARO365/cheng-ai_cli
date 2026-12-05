"""The real child: ``python -m floormon.launch`` in the background, its output in data\\logs\\service.log.

The arguments come from a small file the installer writes (data\\service\\settings.json) and are checked
against a short list: a file that someone edited cannot add arguments the launcher does not have.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import IO

REPO = Path(__file__).resolve().parents[2]
SETTINGS = REPO / "data" / "service" / "settings.json"
LOG = REPO / "data" / "logs" / "service.log"
LOG_MAX = 5 * 1024 * 1024
LOG_KEEP = 3
FLAGS = {"--no-sample": 0, "--floor-ai": 0, "--lan": 1, "--lan-port": 1, "--port": 1, "--chat-port": 1}   # name: how many values (--lan: 0 or 1)


def read_args(path: Path = SETTINGS) -> list[str]:
    """The launcher arguments to use; [] when there is no file.  Anything not on the list is an error."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        raise ValueError("settings_unreadable") from None
    args = data.get("args") if isinstance(data, dict) else None
    if not isinstance(args, list) or not all(isinstance(a, str) and 0 < len(a) <= 64 for a in args):
        raise ValueError("settings_bad")
    i = 0
    while i < len(args):
        name = args[i]
        if name not in FLAGS:
            raise ValueError("settings_unknown_argument")
        i += 1
        if name == "--lan":
            if i < len(args) and not args[i].startswith("--"):
                i += 1
        elif FLAGS[name]:
            if i >= len(args) or args[i].startswith("--"):
                raise ValueError("settings_missing_value")
            i += 1
    return args


def command(python: str, args: list[str]) -> list[str]:
    return [python, "-m", "floormon.launch", *args]


def rotate(path: Path = LOG, limit: int = LOG_MAX, keep: int = LOG_KEEP) -> None:
    """Keep the log from growing for ever: service.log -> service.log.1 -> ... (the oldest is dropped)."""
    try:
        if not path.is_file() or path.stat().st_size < limit:
            return
        for n in range(keep - 1, 0, -1):                       # .2 -> .3, .1 -> .2 (the old .3 is replaced)
            older = path.with_name(f"{path.name}.{n}")
            if older.exists():
                os.replace(older, path.with_name(f"{path.name}.{n + 1}"))
        os.replace(path, path.with_name(path.name + ".1"))
    except OSError:
        pass


class LauncherChild:
    def __init__(self, args: list[str], python: str | None = None, log_path: Path = LOG) -> None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        rotate(log_path)
        self._log: IO[bytes] = open(log_path, "ab")
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW        # type: ignore[attr-defined]
        try:
            self._proc = subprocess.Popen(command(python or sys.executable, args), cwd=str(REPO), stdin=subprocess.DEVNULL,
                                          stdout=self._log, stderr=subprocess.STDOUT, creationflags=flags)
        except Exception:
            self._log.close()
            raise

    def poll(self) -> int | None:
        code = self._proc.poll()
        if code is not None and not self._log.closed:
            self._log.close()
        return code

    def stop(self, grace: float) -> None:
        """The launcher and everything it started.  A force kill of the whole tree, because the launcher's own
        children (web server, chat relay, gateway) would otherwise be left running."""
        if self._proc.poll() is None:
            if os.name == "nt":
                taskkill = os.path.expandvars(r"%SystemRoot%\System32\taskkill.exe")
                subprocess.run([taskkill, "/PID", str(self._proc.pid), "/T", "/F"], capture_output=True, timeout=max(grace, 5.0))
            else:
                self._proc.terminate()
            try:
                self._proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        if not self._log.closed:
            self._log.close()
