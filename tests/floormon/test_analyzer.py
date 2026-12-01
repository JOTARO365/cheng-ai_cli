"""tests/floormon/test_analyzer.py — Analyzer unit tests (T-07).

All tests use in-memory stub stores — no DB, no network.

Covered acceptance criteria:
  - switch DOWN → APs/PCs behind it → 1 incident with root_device=switch
  - `moving` device DOWN → alert suppressed (no incident)
  - device_lost + existing DOWN → merged into 1 incident (not 2)
  - device_lost (no prior DOWN) → 1 new incident
  - recovery closes incident when all affected devices recover
  - partial recovery does NOT close incident
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest

from floormon.analyzer.engine import Analyzer

UTC = timezone.utc


# ── Stub store ───────────────────────────────────────────────────────────────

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


# ── Floor data fixtures ───────────────────────────────────────────────────────

FLOOR_WITH_SWITCH = {
    "links": [
        {"from": "sw-core", "to": "ap-meet"},
        {"from": "sw-core", "to": "pc-acc1"},
        {"from": "sw-core", "to": "pc-acc2"},
    ]
}

FLOOR_NO_LINKS = {"links": []}

TS = datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)


# ── Tests ─────────────────────────────────────────────────────────────────────

class TestSwitchDownGrouping:
    """switch DOWN → all downstream devices → exactly 1 incident (A-84/FX-41)."""

    def test_switch_down_opens_one_incident(self) -> None:
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_SWITCH)

        events = az.process_status_changed({
            "device_id": "sw-core",
            "old": "OK",
            "new": "DOWN",
            "since": TS,
        })

        assert len(events) == 1
        ev = events[0]
        assert ev["kind"] == "incident_opened"
        assert ev["root_device"] == "sw-core"
        assert set(ev["affected"]) == {"sw-core", "ap-meet", "pc-acc1", "pc-acc2"}

    def test_one_incident_in_store(self) -> None:
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_SWITCH)

        az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": TS})

        open_incs = store.list_incidents(status="open")
        assert len(open_incs) == 1
        assert open_incs[0].root_device_id == "sw-core"

    def test_downstream_device_down_does_not_open_second_incident(self) -> None:
        """When upstream is already DOWN, downstream probe DOWN should NOT open a new incident."""
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_SWITCH)

        az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": TS})
        # ap-meet is downstream of sw-core — should NOT create a new incident.
        events = az.process_status_changed({"device_id": "ap-meet", "new": "DOWN", "since": TS})

        # Either no new incident event OR an update to the existing one.
        incident_opened = [e for e in events if e["kind"] == "incident_opened"]
        assert len(incident_opened) == 0
        # Still only one incident total.
        assert len(store.list_incidents(status="open")) == 1


class TestMovingDeviceSuppression:
    """device in `moving` state → DOWN alert suppressed (AF §5.32)."""

    def test_moving_device_down_no_incident(self) -> None:
        store = _StubStore()
        az = Analyzer(store, FLOOR_NO_LINKS, moving_devices={"laptop-hr-1"})

        events = az.process_status_changed({
            "device_id": "laptop-hr-1",
            "new": "DOWN",
            "since": TS,
        })

        assert events == []
        assert store.list_incidents() == []

    def test_moving_cleared_then_down_opens_incident(self) -> None:
        store = _StubStore()
        az = Analyzer(store, FLOOR_NO_LINKS, moving_devices={"laptop-hr-1"})
        az.clear_moving("laptop-hr-1")

        events = az.process_status_changed({
            "device_id": "laptop-hr-1",
            "new": "DOWN",
            "since": TS,
        })

        assert any(e["kind"] == "incident_opened" for e in events)


class TestDeviceLostMerge:
    """device_lost + existing DOWN → 1 incident, not 2 (A-84/FX-41)."""

    def test_device_lost_merges_with_existing_down(self) -> None:
        store = _StubStore()
        az = Analyzer(store, FLOOR_NO_LINKS)

        # First: standalone DOWN.
        az.process_status_changed({"device_id": "pc-hr-1", "new": "DOWN", "since": TS})
        assert len(store.list_incidents(status="open")) == 1

        # Then: device_lost arrives for the same device.
        events = az.process_device_lost({"device_id": "pc-hr-1", "since": TS})

        # Should update, not open new.
        new_opened = [e for e in events if e["kind"] == "incident_opened"]
        updated = [e for e in events if e["kind"] == "incident_updated"]
        assert len(new_opened) == 0
        assert len(updated) == 1
        # Still only one incident.
        assert len(store.list_incidents(status="open")) == 1

    def test_device_lost_no_prior_down_opens_incident(self) -> None:
        store = _StubStore()
        az = Analyzer(store, FLOOR_NO_LINKS)

        events = az.process_device_lost({
            "device_id": "pc-hr-99",
            "since": TS,
            "summary": "device not seen after move",
        })

        assert any(e["kind"] == "incident_opened" for e in events)
        assert len(store.list_incidents(status="open")) == 1


class TestIncidentLifecycle:
    """Recovery path: incident closes when all affected devices recover."""

    def test_recovery_closes_incident(self) -> None:
        store = _StubStore()
        az = Analyzer(store, FLOOR_NO_LINKS)

        az.process_status_changed({"device_id": "srv-01", "new": "DOWN", "since": TS})
        events = az.process_status_changed({"device_id": "srv-01", "new": "OK", "since": TS})

        closed = [e for e in events if e["kind"] == "incident_closed"]
        assert len(closed) == 1
        inc = store.list_incidents()[0]
        assert inc.status == "closed"

    def test_partial_recovery_does_not_close(self) -> None:
        """With switch DOWN + 2 APs; one AP recovers → incident stays open."""
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_SWITCH)

        az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": TS})
        # ap-meet "recovers" but sw-core and pc-acc* are still down.
        events = az.process_status_changed({"device_id": "ap-meet", "new": "OK", "since": TS})

        closed = [e for e in events if e["kind"] == "incident_closed"]
        assert len(closed) == 0
        assert store.list_incidents(status="open")[0].status == "open"


# ── Room-level incident grouping ──────────────────────────────────────────────

# Floor with 2 rooms, each with 2 devices, no switch links between them.
FLOOR_WITH_ROOMS = {
    "devices": [
        {"id": "pc-a1", "room": "room-a"},
        {"id": "pc-a2", "room": "room-a"},
        {"id": "pc-b1", "room": "room-b"},
        {"id": "pc-b2", "room": "room-b"},
    ],
    "links": [],
}

# Floor where room devices are downstream of a switch (link grouping should take priority).
FLOOR_ROOM_WITH_SWITCH = {
    "devices": [
        {"id": "sw-room", "room": "room-x"},
        {"id": "ap-x1",   "room": "room-x"},
        {"id": "ap-x2",   "room": "room-x"},
    ],
    "links": [
        {"from": "sw-room", "to": "ap-x1"},
        {"from": "sw-room", "to": "ap-x2"},
    ],
}


class TestRoomLevelGrouping:
    """Whole room DOWN → ONE room-level incident, no per-device alerts (T-07 acceptance)."""

    def test_all_room_devices_down_one_incident(self) -> None:
        """All devices in a room go DOWN → exactly 1 incident with root=room_id."""
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_ROOMS)

        az.process_status_changed({"device_id": "pc-a1", "new": "DOWN", "since": TS})
        az.process_status_changed({"device_id": "pc-a2", "new": "DOWN", "since": TS})

        open_incs = store.list_incidents(status="open")
        # Must be exactly ONE incident total (room-a), not two.
        room_a_incs = [i for i in open_incs if i.root_device_id == "room-a"]
        assert len(room_a_incs) == 1, (
            f"expected 1 room-a incident, got {len(room_a_incs)}; "
            f"all open: {[(i.root_device_id, i.affected) for i in open_incs]}"
        )
        assert set(room_a_incs[0].affected) == {"pc-a1", "pc-a2"}

    def test_room_incident_no_per_device_incidents(self) -> None:
        """When room incident fires, no separate per-device incidents for that room."""
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_ROOMS)

        az.process_status_changed({"device_id": "pc-a1", "new": "DOWN", "since": TS})
        az.process_status_changed({"device_id": "pc-a2", "new": "DOWN", "since": TS})

        open_incs = store.list_incidents(status="open")
        # No incidents whose root is a device (only room-level allowed).
        per_device = [i for i in open_incs if i.root_device_id in ("pc-a1", "pc-a2")]
        assert per_device == [], (
            f"unexpected per-device incidents: {[(i.root_device_id, i.status) for i in per_device]}"
        )

    def test_different_rooms_independent(self) -> None:
        """room-a and room-b going DOWN are separate incidents, not merged."""
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_ROOMS)

        for dev_id in ("pc-a1", "pc-a2", "pc-b1", "pc-b2"):
            az.process_status_changed({"device_id": dev_id, "new": "DOWN", "since": TS})

        open_incs = store.list_incidents(status="open")
        room_ids = {i.root_device_id for i in open_incs if i.status == "open"}
        assert "room-a" in room_ids
        assert "room-b" in room_ids

    def test_partial_room_down_no_room_incident(self) -> None:
        """Only some devices in a room are DOWN → no room-level incident (threshold=1.0)."""
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_ROOMS)

        az.process_status_changed({"device_id": "pc-a1", "new": "DOWN", "since": TS})
        # pc-a2 is still UP — threshold not met.

        open_incs = store.list_incidents(status="open")
        room_inc = [i for i in open_incs if i.root_device_id == "room-a"]
        assert len(room_inc) == 0

    def test_link_grouping_takes_priority_over_room(self) -> None:
        """When switch DOWN covers all room devices via link grouping, no room incident."""
        store = _StubStore()
        az = Analyzer(store, FLOOR_ROOM_WITH_SWITCH)

        az.process_status_changed({"device_id": "sw-room", "new": "DOWN", "since": TS})

        open_incs = store.list_incidents(status="open")
        # Exactly one incident whose root is the switch.
        assert len(open_incs) == 1
        assert open_incs[0].root_device_id == "sw-room"
        # No room-level incident.
        room_incs = [i for i in open_incs if i.root_device_id == "room-x"]
        assert len(room_incs) == 0

    def test_fractional_threshold(self) -> None:
        """With threshold=0.5 (50%), one out of two devices DOWN triggers room incident."""
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_ROOMS, room_down_threshold=0.5)

        az.process_status_changed({"device_id": "pc-a1", "new": "DOWN", "since": TS})
        # Only 1 of 2 devices, but threshold=0.5 → should trigger.
        open_incs = store.list_incidents(status="open")
        room_inc = [i for i in open_incs if i.root_device_id == "room-a"]
        assert len(room_inc) == 1


# ── FX-82: incident close / reopen correctness ───────────────────────────────
# Root cause: _open_incident mapped ALL affected (topology) into _device_incident,
# so downstream devices that never sent DOWN kept the incident open forever.
# Fix: only root_device is mapped; _handle_recovery checks incident ownership.

class TestIncidentClosureFX82:
    """AF §6.1 close rule: incident closes when root returns AND any downstream
    that ACTUALLY reported DOWN has also returned.  Topology-only affected devices
    (never sent their own DOWN probe) must NOT block closure.
    """

    def test_root_up_closes_when_no_downstream_actually_down(self) -> None:
        """Root DOWN + UP with no downstream probe DOWN → incident_closed emitted.

        Before fix: all topology-downstream devices were added to _device_incident
        in _open_incident; they kept the incident open because they never sent OK.
        """
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_SWITCH)

        # sw-core goes DOWN (downstream ap-meet/pc-acc1/pc-acc2 do NOT probe DOWN).
        az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": TS})
        assert len(store.list_incidents(status="open")) == 1

        # sw-core recovers; nothing else has actually reported DOWN.
        events = az.process_status_changed({"device_id": "sw-core", "new": "OK", "since": TS})

        closed = [e for e in events if e["kind"] == "incident_closed"]
        assert len(closed) == 1, (
            f"Expected exactly 1 incident_closed, got {len(closed)}. Events: {events}"
        )
        assert len(store.list_incidents(status="open")) == 0, (
            f"Expected 0 open incidents after recovery; "
            f"got {[(i.root_device_id, i.affected) for i in store.list_incidents(status='open')]}"
        )

    def test_downstream_actually_down_keeps_incident_open(self) -> None:
        """Root DOWN, downstream also probes DOWN, root back UP → incident stays open.

        WHY: downstream joined the incident explicitly (via _handle_down step 4),
        so it blocks closure until it recovers too.
        """
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_SWITCH)

        az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": TS})
        # ap-meet also loses connectivity and sends its own DOWN probe.
        az.process_status_changed({"device_id": "ap-meet", "new": "DOWN", "since": TS})

        events = az.process_status_changed({"device_id": "sw-core", "new": "OK", "since": TS})

        closed = [e for e in events if e["kind"] == "incident_closed"]
        assert len(closed) == 0, (
            "Incident must stay open: ap-meet has not yet recovered."
        )
        assert len(store.list_incidents(status="open")) == 1

    def test_full_recovery_with_downstream_actually_down_closes(self) -> None:
        """Root DOWN, downstream also DOWN; both recover → exactly one incident_closed."""
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_SWITCH)

        az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": TS})
        # ap-meet also probes DOWN (it explicitly joined the incident).
        az.process_status_changed({"device_id": "ap-meet", "new": "DOWN", "since": TS})

        # Root recovers first — incident should STAY open (ap-meet still down).
        ev_root_up = az.process_status_changed({"device_id": "sw-core", "new": "OK", "since": TS})
        assert not any(e["kind"] == "incident_closed" for e in ev_root_up), (
            "Incident must NOT close while ap-meet is still DOWN"
        )

        # ap-meet also recovers — now incident should close.
        ev_ap_up = az.process_status_changed({"device_id": "ap-meet", "new": "OK", "since": TS})
        closed = [e for e in ev_ap_up if e["kind"] == "incident_closed"]
        assert len(closed) == 1, (
            f"Expected incident_closed after last device recovered. Events: {ev_ap_up}"
        )
        assert len(store.list_incidents(status="open")) == 0

    def test_repeat_outage_after_close_opens_new_incident(self) -> None:
        """Root DOWN → UP (closed) → DOWN again → new incident_opened, not duplicate.

        Before fix: second DOWN while downstream still in _device_incident opened a
        second incident (duplicate); store ended up with 2 open incidents.
        """
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_SWITCH)

        # First outage.
        az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": TS})
        ev_up = az.process_status_changed({"device_id": "sw-core", "new": "OK", "since": TS})
        closed = [e for e in ev_up if e["kind"] == "incident_closed"]
        assert len(closed) == 1, f"First outage must close cleanly; got {ev_up}"

        # No open incidents after recovery.
        assert len(store.list_incidents(status="open")) == 0

        # Second outage.
        ev_down2 = az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": TS})
        opened = [e for e in ev_down2 if e["kind"] == "incident_opened"]
        assert len(opened) == 1, (
            f"Expected 1 incident_opened on second outage; got {ev_down2}"
        )
        # Exactly one open incident (not stacked).
        assert len(store.list_incidents(status="open")) == 1

    def test_downstream_own_incident_does_not_block_root_close(self) -> None:
        """Downstream device already has its own incident; root incident closes on root recovery.

        Scenario (mirrors rpd user-state): pc-acc1 goes DOWN (standalone incident P)
        BEFORE sw-core goes DOWN.  When sw-core DOWN opens its own incident (C), pc-acc1
        should stay mapped to incident P — it must NOT block closure of incident C.
        """
        store = _StubStore()
        az = Analyzer(store, FLOOR_WITH_SWITCH)

        # pc-acc1 goes DOWN first — gets its own standalone incident P.
        az.process_status_changed({"device_id": "pc-acc1", "new": "DOWN", "since": TS})
        p_incs = store.list_incidents(status="open")
        assert len(p_incs) == 1

        # sw-core goes DOWN (incident C) — pc-acc1 is topology-downstream but
        # already tracked under incident P (not C).
        az.process_status_changed({"device_id": "sw-core", "new": "DOWN", "since": TS})

        # sw-core recovers — incident C must close immediately (pc-acc1 owns incident P,
        # not incident C, so it must not block C's closure).
        events = az.process_status_changed({"device_id": "sw-core", "new": "OK", "since": TS})
        closed = [e for e in events if e["kind"] == "incident_closed"]
        assert len(closed) == 1, (
            f"Expected 1 incident_closed for sw-core incident; got {events}"
        )
