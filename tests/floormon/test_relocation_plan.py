"""T-90 with the saved IP plan's room ranges, and with ARP as a second opinion before a silent device is called lost."""
from datetime import datetime, timezone

from floormon.devices import ip_plan
from floormon.devices.relocation.notice import free_address
from floormon.devices.relocation.watcher import RelocationWatcher

PLAN = ip_plan.checked({"networks": [{"name": "lan", "cidr": "192.168.1.0/24"}], "ranges": [
    {"from": "192.168.1.10", "to": "192.168.1.19", "room": "a", "reserved": ["192.168.1.10"]},
    {"from": "192.168.1.20", "to": "192.168.1.29", "room": "b"},
    {"from": "192.168.1.30", "to": "192.168.1.39", "room": "c", "types": ["printer"]},
    {"from": "192.168.1.40", "to": "192.168.1.49", "room": "d", "manage": "self"}]})


class Tickets:
    def __init__(self):
        self.seen = []

    def ensure(self, device_id, event, **_):
        self.seen.append(event["kind"])
        return {"ticket": None}


class Where:
    def __init__(self, room):
        self.room = room

    def current(self, device_id):
        return {"location_id": self.room, "source": "declared" if self.room else "unknown"}


def test_only_ranges_that_belong_to_a_room_alone_are_used():
    rooms = ip_plan.room_ranges(PLAN)
    assert [r.room for r in rooms.ranges] == ["a", "b"] and str(rooms.ranges[0].net) == "192.168.1.10-192.168.1.19"
    assert rooms.range_of("192.168.1.25").room == "b" and rooms.range_of("192.168.1.35") is None and rooms.range_of("x") is None
    assert free_address(rooms, "a", {"192.168.1.11"}) == "192.168.1.12"


def _watcher(rows, **more):
    tickets = Tickets()
    return RelocationWatcher(lambda: rows, Where(more.pop("room", None)), tickets, **more), tickets


def _row(status, ip="192.168.1.12"):
    return {"id": "p", "name": "P", "kind": "printer", "ip": ip, "status": status, "mac": "AA-BB-CC-00-00-01"}


def test_a_silent_device_whose_own_mac_still_answers_is_not_lost():
    rows = [_row("OK")]
    asked = []
    w, tickets = _watcher(rows, mac_at=lambda ip: asked.append(ip) or "AA-BB-CC-00-00-01")
    w.check()
    assert asked == []                                  # an answering device is not asked again
    rows[0] = _row("DOWN")
    for _ in range(5):
        w.check()
    assert tickets.seen == [] and w.state_of("p") != "lost"


def test_nothing_or_another_machine_answering_leaves_it_lost():
    for found in ("", None, "aa:bb:cc:00:00:99"):
        rows = [_row("OK")]
        w, tickets = _watcher(rows, mac_at=lambda ip, found=found: found)
        w.check()
        rows[0] = _row("DOWN")
        for _ in range(4):
            w.check()
        assert tickets.seen == ["lost"], found


def test_a_move_to_a_room_with_another_range_names_the_range_it_should_be_in():
    rows = [_row("OK")]
    where = Where("a")
    tickets = Tickets()
    w = RelocationWatcher(lambda: rows, where, tickets, plan=lambda: ip_plan.room_ranges(PLAN))
    w.check()
    where.room = "b"
    [out] = w.check()
    assert out["event"]["ok"] is False and out["event"]["should_be"] == ["192.168.1.20-192.168.1.29"]
    assert "192.168.1.20" in " ".join(out["notice"]["lines"])


def test_a_device_announced_as_moving_is_not_lost_until_the_announcement_runs_out():
    rows, moving = [_row("OK")], {"p"}
    w, tickets = _watcher(rows, moving=lambda: moving)
    w.check()
    rows[0] = _row("DOWN")
    for _ in range(5):
        w.check()
    assert tickets.seen == []
    moving.clear()
    for _ in range(3):
        w.check()
    assert tickets.seen == ["lost"]


def test_the_monitor_opens_no_incident_for_a_moving_device_until_the_announcement_runs_out():
    import asyncio

    from floormon.probes.base import ProbeResult
    from floormon.runtime import CollectorRuntime
    from floormon.server.run import _LabStore

    class Probe:
        ok = True

        def check(self, device_id):
            return ProbeResult(ok=self.ok, latency_ms=1, detail="x", ts=datetime.now(timezone.utc))

    class Bus:
        def __init__(self):
            self.kinds = []

        async def publish(self, event):
            self.kinds.append(event.kind)

    probe, bus, moving = Probe(), Bus(), {"p"}
    floor = {"rooms": [], "devices": [{"id": "p", "name": "P", "kind": "printer"}], "links": []}
    runtime = CollectorRuntime(probe=probe, device_ids=["p"], floor_data=floor, store=_LabStore(), bus=bus)
    runtime.moving = lambda: moving

    async def rounds(n):
        for _ in range(n):
            await runtime.run_once()

    asyncio.run(rounds(2))
    probe.ok = False
    asyncio.run(rounds(6))
    assert "status_changed" in bus.kinds and not [k for k in bus.kinds if k.startswith("incident")]
    moving.clear()
    asyncio.run(rounds(2))
    assert [k for k in bus.kinds if k.startswith("incident")] == ["incident_opened"]
