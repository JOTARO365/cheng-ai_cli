"""tests/floormon/test_analyzer_fx74.py — FX-74 permutation + hold-window tests.

Acceptance (FX-74 / Gate B round 1):
  - office1 all-12 devices DOWN in >= 20 shuffled orders (seed=42, all permutations
    of sw-core position) → incident_opened emitted = 1, root = "sw-core",
    open incidents in store = 1, #alerts-posts (opened+updated+closed) = 1.
  - lobby-only room (3 devices, sw-core UP) in all 6 arrival orders →
    incident_opened = 1, root = "lobby".
  - 2-device room, no shared upstream, both down → 1 incident_opened.
  - partial room (1 of 2 devices) → 1 per-device incident_opened, root = device.
  - Recovery after hold-window cascade → incident_closed emitted exactly once.

All tests use the hold-window Analyzer (correlation_window_sec=1.0) with a
FakeClock that is advanced past the window before flush() is called.
No real sleeps anywhere.

Tests are written FAIL-FIRST (they verify the hold-window + topology-order batch
fixes the probe-order dependency, which was the FX-74 bug).
"""
from __future__ import annotations

import itertools
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest

from floormon.analyzer.engine import Analyzer

UTC = timezone.utc
T0 = datetime(2026, 11, 29, 9, 0, 0, tzinfo=UTC)

# ---------------------------------------------------------------------------
# Fake clock
# ---------------------------------------------------------------------------

class FakeClock:
    """Injectable clock for deterministic time control in tests."""

    def __init__(self, start: datetime = T0) -> None:
        self._now = start

    def __call__(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


# ---------------------------------------------------------------------------
# Stub store
# ---------------------------------------------------------------------------

@dataclass
class _Incident:
    incident_id: UUID
    root_device_id: str | None
    affected: list[str]
    status: str
    summary: str
    probable_cause: str | None


class _StubStore:
    """In-memory stand-in for PgStore (no DB)."""

    def __init__(self) -> None:
        self.incidents: dict[UUID, _Incident] = {}

    def open_incident(
        self,
        summary: str,
        affected: list[str],
        root_device_id: str | None = None,
        probable_cause: str | None = None,
        detail: Any = None,
    ) -> UUID:
        iid = uuid4()
        self.incidents[iid] = _Incident(
            incident_id=iid,
            root_device_id=root_device_id,
            affected=list(affected),
            status="open",
            summary=summary,
            probable_cause=probable_cause,
        )
        return iid

    def update_incident(
        self,
        incident_id: UUID,
        *,
        status: str | None = None,
        summary: str | None = None,
        probable_cause: str | None = None,
    ) -> None:
        inc = self.incidents.get(incident_id)
        if inc is None:
            return
        if status is not None:
            inc.status = status
        if summary is not None:
            inc.summary = summary
        if probable_cause is not None:
            inc.probable_cause = probable_cause

    def get_incident(self, incident_id: UUID) -> _Incident | None:
        return self.incidents.get(incident_id)

    def list_incidents(self, status: str | None = None, limit: int = 50) -> list[_Incident]:
        incs = list(self.incidents.values())
        if status is not None:
            incs = [i for i in incs if i.status == status]
        return incs


# ---------------------------------------------------------------------------
# office1 floor topology (12 devices, sw-core upstream of 11)
# ---------------------------------------------------------------------------

OFFICE1_DEVICES = [
    "sw-core", "srv-01", "ap-meet", "pc-acc1", "pc-acc2",
    "prn-off", "pc-prod", "ap-show", "cam-01", "pc-srv",
    "ap-lobby", "pc-meet2",
]
# room assignments matching office1.floor.json
OFFICE1_DEVICE_ROOMS = {
    "sw-core": "srv", "srv-01": "srv", "pc-srv": "srv",
    "ap-meet": "meet1",
    "pc-acc1": "lobby", "pc-acc2": "lobby", "ap-lobby": "lobby",
    "prn-off": "show1",
    "pc-prod": "show2", "ap-show": "show2",
    "cam-01": "hall",
    "pc-meet2": "meet2",
}
OFFICE1_FLOOR = {
    "devices": [
        {"id": dev, "room": room}
        for dev, room in OFFICE1_DEVICE_ROOMS.items()
    ],
    "links": [
        {"from": "sw-core", "to": d}
        for d in OFFICE1_DEVICES
        if d != "sw-core"
    ],
}

# lobby room (3 devices, NO link to sw-core in this floor fixture)
LOBBY_FLOOR = {
    "devices": [
        {"id": "pc-acc1", "room": "lobby"},
        {"id": "pc-acc2", "room": "lobby"},
        {"id": "ap-lobby", "room": "lobby"},
    ],
    "links": [],
}

# 2-device room, no upstream
TWO_DEVICE_FLOOR = {
    "devices": [
        {"id": "pc-a1", "room": "room-a"},
        {"id": "pc-a2", "room": "room-a"},
    ],
    "links": [],
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_az(floor_data: dict, store: _StubStore | None = None, clock: FakeClock | None = None) -> tuple[Analyzer, _StubStore, FakeClock]:
    if store is None:
        store = _StubStore()
    if clock is None:
        clock = FakeClock()
    az = Analyzer(
        store,
        floor_data,
        correlation_window_sec=1.0,
        clock=clock,
    )
    return az, store, clock


def _emit_all_events(az: Analyzer, store: _StubStore, clock: FakeClock, devices: list[str]) -> list[dict]:
    """Submit all DOWN events then advance clock past window and flush."""
    for dev in devices:
        az.process_status_changed({"device_id": dev, "new": "DOWN", "since": T0})
    # Advance past 1-second window.
    clock.advance(2.0)
    return az.flush()


def _count_kinds(events: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for e in events:
        k = e.get("kind", "?")
        counts[k] = counts.get(k, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# FX-74 test classes
# ---------------------------------------------------------------------------

class TestHoldWindowBasic:
    """Hold-window mode: events buffered, nothing emitted until flush()."""

    def test_down_buffers_no_immediate_events(self) -> None:
        az, store, clock = _make_az(OFFICE1_FLOOR)
        events = az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": T0})
        assert events == [], "expect no events before flush() in hold-window mode"

    def test_flush_before_window_expires_returns_empty(self) -> None:
        az, store, clock = _make_az(OFFICE1_FLOOR)
        az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": T0})
        # Clock still at T0 — window has NOT expired.
        events = az.flush()
        assert events == [], "window not expired; flush should return []"

    def test_flush_after_window_returns_events(self) -> None:
        az, store, clock = _make_az(OFFICE1_FLOOR)
        az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": T0})
        clock.advance(2.0)
        events = az.flush()
        assert any(e["kind"] == "incident_opened" for e in events)

    def test_flush_force_drains_immediately(self) -> None:
        az, store, clock = _make_az(OFFICE1_FLOOR)
        az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": T0})
        # Window has NOT expired, but force=True.
        events = az.flush(force=True)
        opened = [e for e in events if e["kind"] == "incident_opened"]
        assert len(opened) == 1

    def test_recovery_processed_immediately_in_hold_mode(self) -> None:
        """OK events are NOT buffered — they process immediately in hold mode.

        Uses a single standalone device so recovery closes immediately without
        waiting for all sw-core downstream devices to recover.
        """
        single_floor = {"devices": [], "links": []}
        store = _StubStore()
        clock = FakeClock()
        az = Analyzer(store, single_floor, correlation_window_sec=1.0, clock=clock)

        # Open incident via force flush.
        az.process_status_changed({"device_id": "standalone-01", "new": "DOWN", "since": T0})
        az.flush(force=True)
        # Recovery must be returned immediately (not buffered into _pending).
        events = az.process_status_changed({"device_id": "standalone-01", "new": "OK", "since": T0})
        assert any(e["kind"] == "incident_closed" for e in events), (
            "OK event must NOT be buffered in hold-window mode"
        )


class TestOffice1CascadePermutations:
    """office1: all 12 devices DOWN in many arrival orders → exactly 1 incident.

    FX-74 root cause: probe order determined incident count (1 or 12).
    """

    def _run_one_order(self, device_order: list[str]) -> tuple[list[dict], _StubStore]:
        store = _StubStore()
        clock = FakeClock()
        az = Analyzer(store, OFFICE1_FLOOR, correlation_window_sec=1.0, clock=clock)
        events = _emit_all_events(az, store, clock, device_order)
        return events, store

    def test_sw_core_first(self) -> None:
        """Baseline: sw-core probed first → 1 incident (was already passing in C1)."""
        order = ["sw-core"] + [d for d in OFFICE1_DEVICES if d != "sw-core"]
        events, store = self._run_one_order(order)
        opened = [e for e in events if e["kind"] == "incident_opened"]
        assert len(opened) == 1, f"sw-core first: expected 1 opened, got {len(opened)}"
        assert opened[0]["root_device"] == "sw-core"
        assert len(store.list_incidents(status="open")) == 1

    def test_sw_core_last(self) -> None:
        """FX-74 key case: sw-core probed last → must still be exactly 1 incident."""
        order = [d for d in OFFICE1_DEVICES if d != "sw-core"] + ["sw-core"]
        events, store = self._run_one_order(order)
        opened = [e for e in events if e["kind"] == "incident_opened"]
        assert len(opened) == 1, (
            f"sw-core last: expected 1 opened, got {len(opened)}; "
            f"roots: {[e.get('root_device') for e in opened]}"
        )
        assert opened[0]["root_device"] == "sw-core"
        # Exactly 1 open incident with all 12 affected.
        open_incs = store.list_incidents(status="open")
        assert len(open_incs) == 1
        assert set(open_incs[0].affected) == set(OFFICE1_DEVICES)
        # No other open incidents.
        assert all(i.status == "open" for i in open_incs)

    def test_alerts_count_sw_core_last(self) -> None:
        """#alerts = opened + updated + closed emitted = 1 for sw-core-last order."""
        order = [d for d in OFFICE1_DEVICES if d != "sw-core"] + ["sw-core"]
        events, store = self._run_one_order(order)
        # Bot posts on incident_opened, incident_updated, incident_closed.
        alert_events = [
            e for e in events
            if e["kind"] in ("incident_opened", "incident_updated", "incident_closed")
        ]
        assert len(alert_events) == 1, (
            f"expected 1 #alerts post, got {len(alert_events)}; kinds: "
            f"{[e['kind'] for e in alert_events]}"
        )

    def test_twenty_shuffled_orders(self) -> None:
        """20 shuffled orders (seed=42) all give 1 incident_opened, root=sw-core."""
        rng = random.Random(42)
        failures: list[str] = []
        for i in range(20):
            order = list(OFFICE1_DEVICES)
            rng.shuffle(order)
            events, store = self._run_one_order(order)
            opened = [e for e in events if e["kind"] == "incident_opened"]
            open_incs = store.list_incidents(status="open")
            if len(opened) != 1 or opened[0].get("root_device") != "sw-core":
                failures.append(
                    f"order {i}: {order[:3]}… → "
                    f"opened={len(opened)}, roots={[e.get('root_device') for e in opened]}"
                )
            if len(open_incs) != 1:
                failures.append(f"order {i}: open incidents = {len(open_incs)}")
        assert not failures, "some permutations failed:\n" + "\n".join(failures)

    def test_permutations_sw_core_position(self) -> None:
        """Test sw-core at every position (index 0..11) among a fixed other set."""
        others = [d for d in OFFICE1_DEVICES if d != "sw-core"]
        failures: list[str] = []
        for pos in range(len(OFFICE1_DEVICES)):
            order = others[:pos] + ["sw-core"] + others[pos:]
            events, store = self._run_one_order(order)
            opened = [e for e in events if e["kind"] == "incident_opened"]
            if len(opened) != 1 or opened[0].get("root_device") != "sw-core":
                failures.append(
                    f"sw-core at pos {pos}: opened={len(opened)}, "
                    f"roots={[e.get('root_device') for e in opened]}"
                )
        assert not failures, "position sweep failed:\n" + "\n".join(failures)


class TestLobbyRoomAllOrders:
    """Lobby room (3 devices, sw-core UP) in all 6 orders → 1 room incident.

    FX-74 bug: gave 3 incident_opened + silent closes.
    """

    LOBBY_DEVS = ["pc-acc1", "pc-acc2", "ap-lobby"]

    def _run_one_order(self, order: list[str]) -> tuple[list[dict], _StubStore]:
        store = _StubStore()
        clock = FakeClock()
        az = Analyzer(store, LOBBY_FLOOR, correlation_window_sec=1.0, clock=clock)
        events = _emit_all_events(az, store, clock, order)
        return events, store

    def test_all_6_orders_one_incident_opened(self) -> None:
        """All 6 permutations of lobby devices → exactly 1 incident_opened."""
        failures: list[str] = []
        for order in itertools.permutations(self.LOBBY_DEVS):
            events, store = self._run_one_order(list(order))
            opened = [e for e in events if e["kind"] == "incident_opened"]
            if len(opened) != 1:
                failures.append(
                    f"order {list(order)}: opened={len(opened)}"
                )
            if opened and opened[0].get("root_device") != "lobby":
                failures.append(
                    f"order {list(order)}: root={opened[0].get('root_device')!r}, expected 'lobby'"
                )
        assert not failures, "lobby permutations failed:\n" + "\n".join(failures)

    def test_lobby_one_open_incident_in_store(self) -> None:
        """After flush, store has exactly 1 open incident with root=lobby."""
        events, store = self._run_one_order(self.LOBBY_DEVS)
        open_incs = store.list_incidents(status="open")
        assert len(open_incs) == 1
        assert open_incs[0].root_device_id == "lobby"
        assert set(open_incs[0].affected) == set(self.LOBBY_DEVS)

    def test_lobby_no_per_device_incidents_in_store(self) -> None:
        """No open per-device incidents when room incident fires."""
        events, store = self._run_one_order(self.LOBBY_DEVS)
        per_device = [
            i for i in store.list_incidents()
            if i.root_device_id in self.LOBBY_DEVS
        ]
        assert per_device == [], (
            f"unexpected per-device incidents: {[(i.root_device_id, i.status) for i in per_device]}"
        )

    def test_lobby_alerts_count_is_1(self) -> None:
        """#alerts-posts = 1 (incident_opened only)."""
        events, store = self._run_one_order(["ap-lobby", "pc-acc2", "pc-acc1"])
        alert_events = [
            e for e in events
            if e["kind"] in ("incident_opened", "incident_updated", "incident_closed")
        ]
        assert len(alert_events) == 1


class TestTwoDeviceRoom:
    """2-device room, no upstream → exactly 1 room incident (both orders)."""

    def _run(self, order: list[str]) -> tuple[list[dict], _StubStore]:
        store = _StubStore()
        clock = FakeClock()
        az = Analyzer(store, TWO_DEVICE_FLOOR, correlation_window_sec=1.0, clock=clock)
        events = _emit_all_events(az, store, clock, order)
        return events, store

    def test_both_orders_one_incident(self) -> None:
        for order in [["pc-a1", "pc-a2"], ["pc-a2", "pc-a1"]]:
            events, store = self._run(order)
            opened = [e for e in events if e["kind"] == "incident_opened"]
            assert len(opened) == 1, f"order {order}: opened={len(opened)}"
            assert opened[0]["root_device"] == "room-a"
            assert len(store.list_incidents(status="open")) == 1

    def test_no_per_device_incidents(self) -> None:
        events, store = self._run(["pc-a2", "pc-a1"])
        per_device = [
            i for i in store.list_incidents()
            if i.root_device_id in ("pc-a1", "pc-a2")
        ]
        assert per_device == []


class TestPartialRoomDown:
    """Partial room (1 of 2 devices) → no room incident, 1 per-device incident."""

    def test_partial_room_no_room_incident(self) -> None:
        store = _StubStore()
        clock = FakeClock()
        az = Analyzer(store, TWO_DEVICE_FLOOR, correlation_window_sec=1.0, clock=clock)
        az.process_status_changed({"device_id": "pc-a1", "new": "DOWN", "since": T0})
        clock.advance(2.0)
        events = az.flush()

        opened = [e for e in events if e["kind"] == "incident_opened"]
        assert len(opened) == 1
        # Root must be the device itself (per-device), NOT the room.
        assert opened[0]["root_device"] == "pc-a1"
        # No room incident.
        room_incs = [
            i for i in store.list_incidents(status="open")
            if i.root_device_id == "room-a"
        ]
        assert len(room_incs) == 0

    def test_partial_then_second_device_completes_room(self) -> None:
        """Two flushes: 1st gives per-device, 2nd gives room incident."""
        store = _StubStore()
        clock = FakeClock()
        az = Analyzer(store, TWO_DEVICE_FLOOR, correlation_window_sec=1.0, clock=clock)

        # First device down and flushed as standalone.
        az.process_status_changed({"device_id": "pc-a1", "new": "DOWN", "since": T0})
        clock.advance(2.0)
        events1 = az.flush()
        opened1 = [e for e in events1 if e["kind"] == "incident_opened"]
        assert len(opened1) == 1
        assert opened1[0]["root_device"] == "pc-a1"

        # Second device now buffered.
        t1 = clock()
        az.process_status_changed({"device_id": "pc-a2", "new": "DOWN", "since": t1})
        clock.advance(2.0)
        events2 = az.flush()

        # In immediate-mode room check: pc-a2 triggers threshold since pc-a1 is in cache.
        # With hold-window: same — pc-a1 is in _device_incident, pc-a2 arrives,
        # room threshold (2/2) is met with already_down=[pc-a1] + batch=[pc-a2].
        # The pc-a1 provisional must be closed.
        all_kinds = [e["kind"] for e in events2]
        assert "incident_opened" in all_kinds, f"expected room incident_opened, got {all_kinds}"
        room_opened = [e for e in events2 if e["kind"] == "incident_opened"]
        assert room_opened[0]["root_device"] == "room-a"
        # Explicit incident_closed for the pc-a1 provisional.
        assert "incident_closed" in all_kinds, (
            "expected explicit incident_closed for provisional, got " + str(all_kinds)
        )
        # Store: 1 open (room-a).
        open_incs = store.list_incidents(status="open")
        assert len(open_incs) == 1
        assert open_incs[0].root_device_id == "room-a"


class TestRecoveryWithHoldWindow:
    """Recovery after hold-window cascade → exactly 1 incident_closed."""

    def test_full_cascade_then_recovery(self) -> None:
        store = _StubStore()
        clock = FakeClock()
        az = Analyzer(store, OFFICE1_FLOOR, correlation_window_sec=1.0, clock=clock)

        # Down: all 12 (sw-core last).
        order = [d for d in OFFICE1_DEVICES if d != "sw-core"] + ["sw-core"]
        for dev in order:
            az.process_status_changed({"device_id": dev, "new": "DOWN", "since": T0})
        clock.advance(2.0)
        down_events = az.flush()
        assert len([e for e in down_events if e["kind"] == "incident_opened"]) == 1

        # Recover all devices.
        t_recover = clock()
        recovery_events: list[dict] = []
        for dev in order:
            evs = az.process_status_changed({"device_id": dev, "new": "OK", "since": t_recover})
            recovery_events.extend(evs)

        closed = [e for e in recovery_events if e["kind"] == "incident_closed"]
        assert len(closed) == 1, (
            f"expected exactly 1 incident_closed on full recovery, got {len(closed)}"
        )
        assert len(store.list_incidents(status="open")) == 0

    def test_lobby_then_recovery(self) -> None:
        store = _StubStore()
        clock = FakeClock()
        az = Analyzer(store, LOBBY_FLOOR, correlation_window_sec=1.0, clock=clock)
        devs = ["pc-acc1", "pc-acc2", "ap-lobby"]

        for dev in devs:
            az.process_status_changed({"device_id": dev, "new": "DOWN", "since": T0})
        clock.advance(2.0)
        az.flush()

        t_r = clock()
        recovery_events: list[dict] = []
        for dev in devs:
            evs = az.process_status_changed({"device_id": dev, "new": "OK", "since": t_r})
            recovery_events.extend(evs)

        closed = [e for e in recovery_events if e["kind"] == "incident_closed"]
        assert len(closed) == 1
        assert len(store.list_incidents(status="open")) == 0


class TestImmediateModeExplicitClose:
    """Immediate mode (window=0): room incident close must emit incident_closed (FX-74 bug fix).

    Previously the room check called update_incident(status='closed') with no event.
    """

    def test_room_provisional_close_emits_incident_closed(self) -> None:
        """When room threshold triggers, superseded per-device incidents must
        be closed with an explicit incident_closed event."""
        FLOOR = {
            "devices": [
                {"id": "pc-b1", "room": "room-b"},
                {"id": "pc-b2", "room": "room-b"},
            ],
            "links": [],
        }
        store = _StubStore()
        az = Analyzer(store, FLOOR)  # window=0 = immediate mode

        # First device → standalone provisional.
        events1 = az.process_status_changed({"device_id": "pc-b1", "new": "DOWN", "since": T0})
        assert any(e["kind"] == "incident_opened" for e in events1)
        prov_id = events1[0]["incident_id"]

        # Second device → triggers room threshold; pc-b1 provisional should be closed.
        events2 = az.process_status_changed({"device_id": "pc-b2", "new": "DOWN", "since": T0})
        closed = [e for e in events2 if e["kind"] == "incident_closed"]
        opened = [e for e in events2 if e["kind"] == "incident_opened"]

        assert len(closed) >= 1, (
            "expected explicit incident_closed for provisional before room incident_opened"
        )
        assert closed[0]["incident_id"] == prov_id
        assert len(opened) == 1
        assert opened[0]["root_device"] == "room-b"
