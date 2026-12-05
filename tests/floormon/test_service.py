"""
tests/floormon/test_service.py
------------------------------
T-97 (the part that can be tried without installing anything): the supervisor that starts the system and
starts it again, the arguments it is allowed to use, the log that does not grow for ever, and a real
child that is really stopped.

Not tested, because it needs an elevated shell and changes this computer: installing the Windows service,
its account and file rights, the recovery actions, and starting at boot.  See docs/SERVICE.md.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_service.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from floormon.service import host
from floormon.service.supervisor import BACKOFF, Supervisor


class FakeStop:
    """An Event whose waiting only moves a pretend clock, and that sets itself after *limit* waits."""

    def __init__(self, clock, limit):
        self.clock, self.limit, self.waits, self.flag = clock, limit, [], False

    def is_set(self):
        return self.flag

    def set(self):
        self.flag = True

    def wait(self, timeout=None):
        self.waits.append(timeout)
        self.clock.now += timeout or 0
        if len(self.waits) >= self.limit:
            self.flag = True
        return self.flag


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Child:
    """Lives *life* seconds of pretend time, then has exited with *code*."""

    def __init__(self, clock, life, code=1):
        self.clock, self.end, self.code, self.stopped = clock, clock.now + life, code, None

    def poll(self):
        return self.code if self.clock.now >= self.end else None

    def stop(self, grace):
        self.stopped = grace


def supervise(lives, limit=400, codes=None, fail_spawn=()):
    clock = Clock()
    stop = FakeStop(clock, limit)
    said, children, calls = [], [], {"n": 0}

    def spawn():
        calls["n"] += 1
        if calls["n"] in fail_spawn:
            raise OSError("python.exe is missing")
        child = Child(clock, lives[min(len(children), len(lives) - 1)], (codes or {}).get(len(children), 1))
        children.append(child)
        return child

    sup = Supervisor(spawn, clock=clock, say=said.append, tick=1.0)
    sup.run(stop)
    return sup, stop, children, said


# ── restarting ──────────────────────────────────────────────────────────────

def test_it_starts_again_after_a_wait_that_grows_and_never_gives_up():
    sup, stop, children, said = supervise([3], limit=120)
    delays = [w for w in stop.waits if w != 1.0]                     # the waits between runs (the 1 s ones are polling)
    assert delays[:7] == [5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 300.0]
    assert sup.starts == len(children) >= 7 and all("python" not in line for line in said)
    assert any("starting again in 5 s" in line for line in said)


def test_a_long_run_starts_the_waits_over():
    # runs of 3 s, 3 s, then one of 200 s (past the 120 s that counts as healthy), then short again
    sup, stop, children, said = supervise([3, 3, 200, 3], limit=380)
    delays = [w for w in stop.waits if w != 1.0]
    assert delays[:4] == [5.0, 10.0, 5.0, 10.0]


def test_a_start_that_fails_is_tried_again_with_the_same_waits_and_says_only_the_kind_of_error():
    sup, stop, children, said = supervise([3], limit=60, fail_spawn=(1, 2))
    delays = [w for w in stop.waits if w != 1.0]
    assert delays[:2] == [5.0, 10.0]
    assert any("cannot start (OSError)" in line for line in said)
    assert not any("missing" in line for line in said)                # what the error said is not kept


def test_stop_stops_the_child_and_returns():
    clock = Clock()
    stop = threading.Event()
    child = Child(clock, 10 ** 9)
    ready = threading.Event()

    def spawn():
        ready.set()
        return child

    done = threading.Event()
    sup = Supervisor(spawn, clock=clock, tick=0.01, grace=7.0, say=lambda text: None)
    worker = threading.Thread(target=lambda: (sup.run(stop), done.set()))
    worker.start()
    assert ready.wait(2)
    stop.set()
    assert done.wait(2) and child.stopped == 7.0
    worker.join(2)


def test_a_stop_asked_for_while_waiting_to_restart_returns_without_starting_again():
    sup, stop, children, said = supervise([3], limit=2)               # the stop comes during the first wait
    assert len(children) == 1 and sup.starts == 1


def test_backoff_table_is_what_the_docs_say():
    assert BACKOFF == (5.0, 10.0, 30.0, 60.0, 120.0, 300.0)


# ── the arguments ───────────────────────────────────────────────────────────

def write(tmp_path, data):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")
    return path


def test_no_settings_file_means_no_arguments(tmp_path):
    assert host.read_args(tmp_path / "none.json") == []


@pytest.mark.parametrize("args", [[], ["--lan"], ["--lan", "192.168.1.5"], ["--lan", "--no-sample"], ["--port", "8785", "--chat-port", "8766"],
                                  ["--lan", "--lan-port", "8443", "--floor-ai"]])
def test_allowed_arguments_pass(tmp_path, args):
    assert host.read_args(write(tmp_path, {"args": args})) == args


@pytest.mark.parametrize("data", [{"args": ["--debug"]}, {"args": ["--port"]}, {"args": ["--port", "--lan"]}, {"args": ["; calc"]},
                                  {"args": [1]}, {"args": "--lan"}, {"nothing": 1}, [], "{not json", {"args": ["x" * 80]}, {"args": [""]}])
def test_anything_else_is_refused(tmp_path, data):
    with pytest.raises(ValueError):
        host.read_args(write(tmp_path, data))


def test_the_command_is_python_dash_m_and_nothing_a_shell_could_read():
    assert host.command("C:\\p\\python.exe", ["--lan"]) == ["C:\\p\\python.exe", "-m", "floormon.launch", "--lan"]


# ── the log ─────────────────────────────────────────────────────────────────

def test_the_log_is_rotated_and_only_the_newest_few_are_kept(tmp_path):
    log = tmp_path / "service.log"
    for generation in range(6):
        log.write_text(f"generation {generation} " + "x" * 200, encoding="utf-8")
        host.rotate(log, limit=100, keep=3)
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["service.log.1", "service.log.2", "service.log.3"]
    assert "generation 5" in (tmp_path / "service.log.1").read_text() and "generation 3" in (tmp_path / "service.log.3").read_text()
    log.write_text("small", encoding="utf-8")
    host.rotate(log, limit=100, keep=3)
    assert log.read_text() == "small"                                  # under the limit: left alone


# ── a real child ────────────────────────────────────────────────────────────

def test_a_real_child_runs_its_output_goes_to_the_log_and_it_is_really_stopped(tmp_path, monkeypatch):
    script = tmp_path / "fake_launch.py"
    script.write_text("import time, sys\nprint('hello from the child', flush=True)\nspawned = None\n"
                      "import subprocess\nsub = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                      "open(sys.argv[1], 'w').write(str(sub.pid))\ntime.sleep(60)\n", encoding="utf-8")
    pidfile = tmp_path / "grandchild.pid"
    monkeypatch.setattr(host, "command", lambda python, args: [python, str(script), str(pidfile)])
    child = host.LauncherChild([], log_path=tmp_path / "logs" / "service.log")
    try:
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text():
                break
            time.sleep(0.1)
        assert pidfile.exists() and child.poll() is None
        grandchild = int(pidfile.read_text())
    finally:
        child.stop(10)
    assert child.poll() is not None
    assert "hello from the child" in (tmp_path / "logs" / "service.log").read_text()
    time.sleep(0.5)
    if os.name == "nt":
        alive = subprocess.run(["tasklist", "/FI", f"PID eq {grandchild}", "/NH"], capture_output=True, text=True).stdout
        assert str(grandchild) not in alive.split()                    # the child's own child went too (the whole tree)
    else:
        with pytest.raises(OSError):
            os.kill(grandchild, 0)


def test_the_windows_service_module_loads_but_installs_nothing():
    if os.name != "nt":
        pytest.skip("Windows only")
    import importlib
    module = importlib.import_module("floormon.service.windows_service")
    assert module.VissanixService._svc_name_ == "VISSANIX" and module.NAME == "VISSANIX"
    source = Path(module.__file__).read_text(encoding="utf-8")
    assert "install" not in source.split("def SvcDoRun")[1].split("if __name__")[0].lower()      # nothing in the run path installs anything
