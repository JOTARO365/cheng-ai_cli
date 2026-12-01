"""CollectorRuntime with a persistent store: restart recovery and store failures.

No database needed: the in-memory lab store stands in for PostgreSQL (the same
scenario runs against PostgreSQL in test_store.py).

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_runtime_restore.py -v
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from floormon.bus import Bus
from floormon.probes.base import ProbeResult
from floormon.runtime import CollectorRuntime
from floormon.server.run import _LabStore, _make_store

UTC = timezone.utc

FLOOR = {
    "devices": [{"id": "sw", "room": "srv"}, {"id": "pc", "room": "lab"}],
    "links": [{"from": "sw", "to": "pc"}],
}


class _Probe:
    def __init__(self) -> None:
        self.down: set[str] = set()

    def check(self, device_id: str) -> ProbeResult:
        ok = device_id not in self.down
        return ProbeResult(ok=ok, detail="up" if ok else "timeout", ts=datetime.now(UTC))


class _FlakyStore(_LabStore):
    """Raises from the named methods while they are listed in .broken."""

    def __init__(self) -> None:
        super().__init__()
        self.broken: set[str] = set()

    def _maybe_fail(self, name: str) -> None:
        if name in self.broken:
            raise ConnectionError("database unreachable")

    def open_incident(self, *args, **kwargs):
        self._maybe_fail("open_incident")
        return super().open_incident(*args, **kwargs)

    def get_incident(self, incident_id):
        self._maybe_fail("get_incident")
        return super().get_incident(incident_id)

    def upsert_device_status(self, *args, **kwargs):
        self._maybe_fail("upsert_device_status")
        return super().upsert_device_status(*args, **kwargs)

    def list_incidents(self, *args, **kwargs):
        self._maybe_fail("list_incidents")
        return super().list_incidents(*args, **kwargs)


def _runtime(store, probe, window: float = 0.0) -> tuple[CollectorRuntime, asyncio.Queue]:
    bus = Bus()
    queue = bus.subscribe()
    runtime = CollectorRuntime(probe=probe, device_ids=["sw", "pc"], floor_data=FLOOR,
                               store=store, bus=bus, correlation_window_sec=window)
    return runtime, queue


def _drain(queue: asyncio.Queue) -> list[str]:
    kinds = []
    while not queue.empty():
        kinds.append(queue.get_nowait().kind)
    return kinds


async def _cycles(runtime: CollectorRuntime, count: int = 2) -> None:
    for _ in range(count):
        await runtime.run_once()


def _statuses(store) -> dict[str, str]:
    return {row.device_id: row.status for row in store.list_device_statuses()}


def _open(store) -> list:
    return store.list_incidents(status="open")


@pytest.mark.parametrize("down", [{"sw"}, {"pc"}, {"sw", "pc"}])
def test_restart_while_down_keeps_one_incident(down):
    async def _t():
        store, probe = _LabStore(), _Probe()
        first, _ = _runtime(store, probe)
        await _cycles(first, 1)
        probe.down = set(down)
        await _cycles(first)
        before = [i.incident_id for i in _open(store)]
        assert len(before) == 1

        second, events = _runtime(store, probe)       # the restart
        second.restore()
        await _cycles(second, 4)
        assert [i.incident_id for i in _open(store)] == before
        assert _drain(events) == [], "nothing changed, so nothing is announced"

        probe.down = set()
        await _cycles(second, 1)
        assert _open(store) == []
        assert _drain(events).count("incident_closed") == 1

    asyncio.run(_t())


def test_recovered_while_the_server_was_off():
    async def _t():
        store, probe = _LabStore(), _Probe()
        first, _ = _runtime(store, probe)
        probe.down = {"pc"}
        await _cycles(first)
        probe.down = set()
        second, events = _runtime(store, probe)
        second.restore()
        await _cycles(second, 1)
        assert _open(store) == []
        assert "incident_closed" in _drain(events)

    asyncio.run(_t())


def test_downstream_device_still_down_keeps_incident_open_after_restart():
    async def _t():
        store, probe = _LabStore(), _Probe()
        first, _ = _runtime(store, probe)
        probe.down = {"sw", "pc"}
        await _cycles(first)
        second, _events = _runtime(store, probe)
        second.restore()
        probe.down = {"pc"}                            # only the switch comes back
        await _cycles(second, 2)
        assert len(_open(store)) == 1
        probe.down = set()
        await _cycles(second, 1)
        assert _open(store) == []

    asyncio.run(_t())


def test_store_failure_while_opening_is_retried():
    async def _t():
        store, probe = _FlakyStore(), _Probe()
        runtime, events = _runtime(store, probe)
        await _cycles(runtime, 1)
        probe.down = {"pc"}
        store.broken = {"open_incident"}
        await _cycles(runtime, 3)
        assert _open(store) == []
        _drain(events)
        store.broken = set()
        await _cycles(runtime, 1)
        assert len(_open(store)) == 1
        assert _drain(events).count("incident_opened") == 1

    asyncio.run(_t())


def test_store_failure_while_closing_is_retried():
    async def _t():
        store, probe = _FlakyStore(), _Probe()
        runtime, _events = _runtime(store, probe)
        probe.down = {"pc"}
        await _cycles(runtime)
        probe.down = set()
        store.broken = {"get_incident"}
        await _cycles(runtime, 2)
        assert len(_open(store)) == 1
        store.broken = set()
        await _cycles(runtime, 1)
        assert _open(store) == []

    asyncio.run(_t())


def test_unsaved_status_is_written_when_the_store_returns():
    async def _t():
        store, probe = _FlakyStore(), _Probe()
        runtime, _events = _runtime(store, probe)
        store.broken = {"upsert_device_status"}
        await _cycles(runtime, 1)
        assert _statuses(store) == {}
        store.broken = set()
        await _cycles(runtime, 1)                      # nothing changed this cycle
        assert _statuses(store) == {"sw": "OK", "pc": "OK"}

    asyncio.run(_t())


async def _run_loop_until(runtime, condition, timeout: float = 5.0) -> None:
    stop = asyncio.Event()
    task = asyncio.create_task(runtime.run_loop(interval_sec=0.02, stop_event=stop))
    deadline = asyncio.get_running_loop().time() + timeout
    try:
        while not condition():
            assert asyncio.get_running_loop().time() < deadline, "condition not reached"
            assert not task.done(), "the monitoring loop stopped"
            await asyncio.sleep(0.02)
    finally:
        stop.set()
        await task


def test_loop_waits_for_the_store_then_restores():
    async def _t():
        store, probe = _FlakyStore(), _Probe()
        first, _ = _runtime(store, probe)
        probe.down = {"pc"}
        await _cycles(first)
        before = [i.incident_id for i in _open(store)]

        second, events = _runtime(store, probe)
        store.broken = {"list_incidents"}
        stop = asyncio.Event()
        task = asyncio.create_task(second.run_loop(interval_sec=0.02, stop_event=stop))
        await asyncio.sleep(0.2)
        assert not task.done() and _drain(events) == [], "no probing before the restore"
        store.broken = set()
        await asyncio.sleep(0.2)
        stop.set()
        await task
        assert [i.incident_id for i in _open(store)] == before
        assert "incident_opened" not in _drain(events)

    asyncio.run(_t())


def test_failed_flush_keeps_the_held_events():
    async def _t():
        store, probe = _FlakyStore(), _Probe()
        runtime, _events = _runtime(store, probe, window=0.05)
        probe.down = {"pc"}
        store.broken = {"open_incident"}
        stop = asyncio.Event()
        task = asyncio.create_task(runtime.run_loop(interval_sec=0.02, stop_event=stop))
        await asyncio.sleep(0.4)
        assert not task.done() and _open(store) == []
        store.broken = set()
        await asyncio.sleep(0.3)
        assert len(_open(store)) == 1
        stop.set()
        await task

    asyncio.run(_t())


def test_make_store_choices(monkeypatch, tmp_path):
    monkeypatch.delenv("FM_STORE", raising=False)
    assert isinstance(_make_store(), _LabStore)
    monkeypatch.setenv("FM_STORE", "mysql")
    with pytest.raises(SystemExit, match="memory or postgres"):
        _make_store()
    monkeypatch.setenv("FM_STORE", "postgres")
    monkeypatch.setenv("FM_PG_PASS_FILE", str(tmp_path / "missing"))
    with pytest.raises(SystemExit, match="password file"):
        _make_store()


def test_unreachable_database_refuses_to_start_without_leaking(monkeypatch, tmp_path):
    secret = tmp_path / "pw"
    secret.write_text("s3cret-value-not-to-print\n", encoding="utf-8")
    monkeypatch.setenv("FM_STORE", "postgres")
    monkeypatch.setenv("FM_PG_PASS_FILE", str(secret))
    monkeypatch.setenv("FM_PG_PORT", "1")                  # nothing listens there
    with pytest.raises(SystemExit, match="cannot connect") as caught:
        _make_store()
    assert "s3cret" not in str(caught.value)
