"""Run a list of tasks in a real Excel on this computer (worker.ps1) and read the answers back."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

WORKER = Path(__file__).with_name("worker.ps1")


def _excel_pids() -> set[int]:
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          "(Get-Process excel -ErrorAction SilentlyContinue).Id"],
                         capture_output=True, text=True, timeout=30).stdout
    return {int(x) for x in out.split() if x.isdigit()}


def run(tasks: list[dict], work: Path, *, timeout: float = 900) -> dict:
    """{task id: {ok, error?, dump?}}.  Only an Excel started by this call is ever stopped."""
    work.mkdir(parents=True, exist_ok=True)
    tasks_file, results_file = work / "tasks.json", work / "results.json"
    tasks_file.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
    results_file.unlink(missing_ok=True)
    before = _excel_pids()
    try:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(WORKER),
                        str(tasks_file), str(results_file)], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        pass
    finally:
        for pid in _excel_pids() - before:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=30)
    if not results_file.exists():
        return {t["id"]: {"ok": False, "error": "worker did not finish"} for t in tasks}
    return json.loads(results_file.read_text(encoding="utf-8-sig"))
