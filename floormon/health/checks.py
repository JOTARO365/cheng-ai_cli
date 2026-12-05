"""What the system can say about its own health, read only.

Each check answers ``{"id", "state", "value", "code"}`` where state is ``ok``, ``warn``, ``bad`` or
``unknown`` (it could not be looked at: never shown as fine).  The overall state is the worst one.
Thresholds are written here, in one place; they are a starting point to tune on a real machine, not
measured limits.

    disk      free space on each drive that holds the program, its data or the temp folder
    memory    free physical memory
    database  the store answers within a few seconds
    jobs      the background jobs that should be running still are
    switches  the kill switches that have been pulled (on purpose, but IT should know)
    backup    the last good backup against the RPO, the last restore test against the RTO (floormon/backup)
"""
from __future__ import annotations

import ctypes
import os
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

GB = 1024 ** 3
DISK_WARN_FRACTION, DISK_BAD_FRACTION = 0.10, 0.03
DISK_WARN_BYTES, DISK_BAD_BYTES = 2 * GB, 1 * GB
MEM_WARN_FRACTION, MEM_BAD_FRACTION = 0.15, 0.07
MEM_WARN_BYTES, MEM_BAD_BYTES = 1 * GB, 512 * 1024 ** 2
DB_SECONDS = 4.0
RANK = {"ok": 0, "unknown": 1, "warn": 2, "bad": 3}


def _result(check_id: str, state: str, code: str = "", **value: Any) -> dict:
    return {"id": check_id, "state": state, "code": code, "value": value}


def judge_space(free: int, total: int, warn_fraction: float, bad_fraction: float, warn_bytes: int, bad_bytes: int) -> str:
    """"bad" when free is below either bad limit, "warn" below either warn limit.  Pure."""
    if total <= 0:
        return "unknown"
    fraction = free / total
    if fraction < bad_fraction or free < bad_bytes:
        return "bad"
    if fraction < warn_fraction or free < warn_bytes:
        return "warn"
    return "ok"


def disks(paths: list[Path], usage: Callable[[str], Any] = shutil.disk_usage) -> list[dict]:
    """One check per distinct drive among *paths*."""
    seen: dict[str, None] = {}
    for path in paths:
        anchor = Path(os.path.abspath(path)).anchor or str(path)
        seen.setdefault(anchor, None)
    out = []
    for anchor in seen:
        try:
            total, _, free = usage(anchor)
        except OSError:
            out.append(_result(f"disk:{anchor}", "unknown", "cannot_read"))
            continue
        state = judge_space(free, total, DISK_WARN_FRACTION, DISK_BAD_FRACTION, DISK_WARN_BYTES, DISK_BAD_BYTES)
        out.append(_result(f"disk:{anchor}", state, "" if state == "ok" else "disk_low",
                           free_gb=round(free / GB, 2), total_gb=round(total / GB, 1), used_percent=round(100 * (1 - free / total), 1) if total else None))
    return out


class _Memory(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("avail", ctypes.c_ulonglong),
                ("total_page", ctypes.c_ulonglong), ("avail_page", ctypes.c_ulonglong), ("total_virtual", ctypes.c_ulonglong),
                ("avail_virtual", ctypes.c_ulonglong), ("avail_extended", ctypes.c_ulonglong)]


def read_memory() -> tuple[int, int] | None:
    """(total, available) physical bytes, or None when this computer will not say."""
    try:
        if os.name == "nt":
            status = _Memory()
            status.length = ctypes.sizeof(_Memory)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):    # type: ignore[attr-defined]
                return None
            return int(status.total), int(status.avail)
        with open("/proc/meminfo", encoding="ascii") as handle:
            rows = {line.split(":")[0]: int(line.split()[1]) * 1024 for line in handle if ":" in line}
        return rows["MemTotal"], rows["MemAvailable"]
    except (OSError, KeyError, ValueError, AttributeError):
        return None


def memory(read: Callable[[], tuple[int, int] | None] = read_memory) -> dict:
    found = read()
    if found is None:
        return _result("memory", "unknown", "cannot_read")
    total, free = found
    state = judge_space(free, total, MEM_WARN_FRACTION, MEM_BAD_FRACTION, MEM_WARN_BYTES, MEM_BAD_BYTES)
    return _result("memory", state, "" if state == "ok" else "memory_low", free_gb=round(free / GB, 2), total_gb=round(total / GB, 1))


def database(store: Any, seconds: float = DB_SECONDS) -> dict:
    """Ask the store something small; a store that does not answer in time is bad."""
    answer: list[Any] = []

    def ask() -> None:
        try:
            store.list_incidents(limit=1)
            answer.append(True)
        except Exception as exc:  # noqa: BLE001 - the kind of failure is all we keep
            answer.append(type(exc).__name__)

    worker = threading.Thread(target=ask, daemon=True)
    started = datetime.now(timezone.utc)
    worker.start()
    worker.join(seconds)
    if not answer:
        return _result("database", "bad", "no_answer_in_time", seconds=seconds)
    took = round((datetime.now(timezone.utc) - started).total_seconds(), 2)
    if answer[0] is True:
        return _result("database", "ok", seconds=took)
    return _result("database", "bad", "store_error", error=answer[0])


def jobs(tasks: list[Any]) -> dict:
    """The named background jobs.  One that has ended (it should run for as long as the server does) is bad."""
    ended = []
    for task in tasks:
        if task.done():
            name = task.get_name() if hasattr(task, "get_name") else "job"
            ended.append(f"{name}:{'cancelled' if task.cancelled() else (type(task.exception()).__name__ if task.exception() else 'finished')}")
    if ended:
        return _result("jobs", "bad", "job_ended", running=len(tasks) - len(ended), ended=ended[:10])
    return _result("jobs", "ok", running=len(tasks))


def switches(state: dict[str, str]) -> dict:
    off = sorted(name for name, value in state.items() if value == "off")
    return _result("switches", "warn" if off else "ok", "switch_off" if off else "", off=off)


def backups(judge: Callable[[], dict] | None) -> dict:
    """Backups not set up are 'unknown', never fine."""
    if judge is None:
        return _result("backup", "unknown", "not_set_up")
    try:
        verdict = judge()
    except Exception:  # noqa: BLE001 - the kind of failure is the answer, not its text
        return _result("backup", "unknown", "look_failed")
    problems = verdict.get("problems") or []
    state = verdict.get("state", "unknown")
    if state == "bad" and problems == ["no_backup"]:
        state = "unknown"                     # nothing was ever taken: the setup is not done, not a failure
    return _result("backup", state, problems[0] if problems else "", **{k: v for k, v in verdict.items() if k not in ("state", "problems", "policy")})


def run_all(*, paths: list[Path], store: Any, tasks: list[Any], switch_state: dict[str, str],
            backup_judge: Callable[[], dict] | None = None,
            clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> dict:
    found = [*disks(paths), memory(), database(store), jobs(tasks), switches(switch_state), backups(backup_judge)]
    worst = max((c["state"] for c in found), key=lambda s: RANK[s])
    return {"at": clock().isoformat(), "overall": worst, "checks": found}
