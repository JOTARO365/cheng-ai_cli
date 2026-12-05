"""The runbooks: every command the system can ever run on a staff computer.

Each is a file in ``runbooks/``, installed on the computers together with the
agent.  A job carries only the name and the SHA-256 of that text, so a computer
runs exactly what the approver read, and the server cannot send it anything
else.  They take no parameters.  Changing a file means installing the agents
again.
"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

FOLDER = Path(__file__).with_name("runbooks")
AGENT_FOLDER = Path(__file__).with_name("agent")

# id -> what running it disturbs: "nothing", "service" (briefly) or "work" (can be lost)
RUNBOOKS = {
    "win_check_basics": "nothing",
    "win_flush_dns": "nothing",
    "win_restart_spooler": "service",
    "win_clear_print_queue": "work",
    "win_restart_computer": "work",
}


def read(runbook_id: object) -> dict | None:
    """{"id", "script", "sha256", "disturbs"} of a listed runbook, or None."""
    if not isinstance(runbook_id, str) or runbook_id not in RUNBOOKS:
        return None
    try:
        raw = (FOLDER / f"{runbook_id}.ps1").read_bytes()
        script = raw.decode("ascii")
    except (OSError, UnicodeDecodeError):
        return None
    return {"id": runbook_id, "script": script, "sha256": hashlib.sha256(raw).hexdigest(),
            "disturbs": RUNBOOKS[runbook_id]}


def listed() -> list[dict]:
    return [found for found in (read(name) for name in RUNBOOKS) if found]


def build_kit(folder: Path, authority: Path) -> Path:
    """The folder IT copies to a staff computer: installer, agent, runbooks, certificate."""
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(AGENT_FOLDER, folder)
    shutil.copytree(FOLDER, folder / "runbooks")
    shutil.copy2(authority, folder / "vissanix-ca.crt")
    return folder
