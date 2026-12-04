"""The diagnostics bundle: what someone who has to help needs to see, and nothing that is a secret.

A zip with the health look, the versions of the program and its packages, which kill switches are
pulled, which FM_* settings exist (names only: never their values), the names and version numbers of the
saved configurations (never their values), and the last lines of the log with secrets, addresses and
e-mail addresses masked.  It never contains the database, the data folder, the secrets folder, files
that staff attached, or any environment value.  README.txt inside says so.
"""
from __future__ import annotations

import io
import json
import logging
import platform
import re
import sys
import zipfile
from collections import deque
from datetime import datetime, timezone
from importlib import metadata
from typing import Any, Callable

from floormon.hardening.redaction import scrub

LOG_LINES = 500
LINE_MAX = 400
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_EMAIL = re.compile(r"[^\s@<>()]+@[^\s@<>()]+\.[A-Za-z]{2,}")
_LONG_NUMBER = re.compile(r"(?<![\w-])\+?\d(?:[ -]?\d){7,}(?![\w-])")
README = """VISSANIC diagnostics bundle

Contains: health.json (disk, memory, database, background jobs), system.json (versions of the program,
Python and its packages), switches.json (which kill switches are pulled), settings.json (names of FM_*
settings that are set; their values are NOT included), configs.json (names and version numbers of saved
configurations; their values are NOT included), log_tail.txt (the last log lines, with secrets, IP
addresses, e-mail addresses and long numbers masked).

Does NOT contain: the database, the data or secrets folders, attached files, passwords, keys, tokens, or
any environment value.  Look through it before you send it.
"""


class RingLog(logging.Handler):
    """Keeps the last lines of the log in memory for the bundle."""

    def __init__(self, size: int = LOG_LINES) -> None:
        super().__init__(level=logging.INFO)
        self.lines: deque[str] = deque(maxlen=size)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(self.format(record)[: LINE_MAX * 3])
        except Exception:  # noqa: BLE001 - logging must never raise
            pass


def mask(line: str) -> str:
    text = scrub(line)
    return _LONG_NUMBER.sub("[number]", _IPV4.sub("[ip]", _EMAIL.sub("[email]", text)))[:LINE_MAX]


def _packages() -> dict[str, str]:
    found: dict[str, str] = {}
    for dist in metadata.distributions():
        name = dist.metadata["Name"] if dist.metadata else None
        if name:
            found[str(name)] = str(dist.version)
    return dict(sorted(found.items(), key=lambda kv: kv[0].lower()))


def build(*, health: dict, switch_state: dict[str, str], env_names: list[str], config_versions: dict[str, int | None],
          log_lines: list[str], version: str = "", now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> bytes:
    """The zip, as bytes."""
    system = {"made_at": now().isoformat(), "program": version or "unknown", "python": sys.version.split()[0],
              "platform": platform.platform(), "machine": platform.machine(), "packages": _packages()}
    files = {
        "README.txt": README,
        "health.json": json.dumps(health, indent=1, ensure_ascii=False),
        "system.json": json.dumps(system, indent=1, ensure_ascii=False),
        "switches.json": json.dumps(switch_state, indent=1),
        "settings.json": json.dumps({"set": sorted(name for name in env_names if re.fullmatch(r"FM_[A-Z0-9_]{1,60}", name))}, indent=1),
        "configs.json": json.dumps({name: {"latest_version": version_no} for name, version_no in sorted(config_versions.items())}, indent=1),
        "log_tail.txt": "\n".join(mask(line) for line in log_lines[-LOG_LINES:]) + "\n",
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return out.getvalue()


RING = RingLog()


def install_ring() -> None:
    """Start keeping the last log lines (once, however many times this is called)."""
    root = logging.getLogger()
    if RING not in root.handlers:
        root.addHandler(RING)
