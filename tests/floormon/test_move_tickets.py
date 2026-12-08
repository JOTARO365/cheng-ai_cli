"""A move has a ticket: one open move ticket per device, opened by the system when a device shows up elsewhere and nobody opened one, opened before a move is announced,
capped per hour, and plain about what it holds."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from floormon.devices.location import LocationBook, LocationError
from floormon.devices.relocation.tickets import MARK, MoveTicketError, MoveTickets

T0 = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)


class Desk:
    """A stand-in for the work service: open_ticket and list_tickets."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def open_ticket(self, actor, data):
        row = {"ticket_id": len(self.rows) + 1, "status": "open", "created_by": actor, **data}
        self.rows.append(row)
        return row, True

    def list_tickets(self):
        return list(self.rows)


def make(**kw):
    desk, clock, events = Desk(), [T0], []
    kw.setdefault("watched", lambda device_id: True)                       # the tests that are not about the setting watch every device
    tickets = MoveTickets(desk.open_ticket, desk.list_tickets, clock=lambda: clock[0], audit=lambda e, **f: events.append((e, f)), **kw)
    return tickets, desk, clock, events


MOVED = {"kind": "relocated", "ok": False, "was": "A", "room": "B", "old_ip": "10.0.1.5", "ip": "10.0.1.5", "should_be": ["10.0.2.0/24"]}


def test_a_device_found_elsewhere_gets_one_ticket_the_system_opens_and_a_second_event_reuses_it():
    tickets, desk, _, events = make()
    got = tickets.ensure("pc-1", MOVED, name="PC 1", kind="pc")
    assert got["created"] and got["ticket"]["title"].startswith(MARK) and got["ticket"]["created_by"] == "system" and got["ticket"]["device_id"] == "pc-1"
    assert got["ticket"]["priority"] == "P2" and "10.0.2.0/24" in got["ticket"]["detail"]
    again = tickets.ensure("pc-1", {"kind": "ip_mismatch", "room": "B", "ip": "10.0.1.5", "should_be": ["10.0.2.0/24"]}, name="PC 1", kind="pc")
    assert not again["created"] and again["ticket"]["ticket_id"] == got["ticket"]["ticket_id"] and len(desk.rows) == 1
    assert events == [("move_ticket_opened", {"device": "pc-1", "kind": "relocated"})]


@pytest.mark.parametrize("kind", ["lost", "returned", "resolved", "zone_cleared", "mystery", None])
def test_events_that_are_not_a_move_open_nothing(kind):
    tickets, desk, *_ = make()
    assert tickets.ensure("pc-1", {"kind": kind, "room": "B"}, name="PC 1", kind="pc") == {"ticket": None, "created": False, "held_back": False}
    assert desk.rows == []


def test_an_ot_device_or_a_zone_breach_is_urgent_and_the_ticket_holds_no_change_advice():
    tickets, desk, *_ = make()
    got = tickets.ensure("plc-1", {**MOVED}, name="PLC", kind="plc", ot=True)
    assert got["ticket"]["priority"] == "P1" and "DHCP" not in got["ticket"]["detail"]
    assert tickets.ensure("pc-2", {"kind": "zone_breach", "was": "A", "room": "Z"}, name="PC 2", kind="pc")["ticket"]["priority"] == "P1"


def test_a_floor_wide_move_does_not_bury_it_and_the_rest_are_counted_not_lost():
    tickets, desk, clock, events = make(max_per_hour=3)
    for n in range(10):
        tickets.ensure(f"pc-{n}", MOVED, name=f"PC {n}", kind="pc")
    assert len(desk.rows) == 3 and tickets.held_back == 7 and sum(1 for e, _ in events if e == "move_ticket_held_back") == 7
    clock[0] = T0 + timedelta(hours=1, minutes=1)
    assert tickets.ensure("pc-9", MOVED, name="PC 9", kind="pc")["created"]                       # the hour has passed


def test_a_closed_ticket_does_not_block_a_new_move():
    tickets, desk, *_ = make()
    tickets.ensure("pc-1", MOVED, name="PC 1", kind="pc")
    desk.rows[0]["status"] = "closed"
    assert tickets.ensure("pc-1", MOVED, name="PC 1", kind="pc")["created"] and len(desk.rows) == 2


def test_a_name_that_tries_to_break_the_title_stays_one_clean_line():
    tickets, desk, *_ = make()
    got = tickets.ensure("pc-1", MOVED, name="PC\r\nBcc: x@evil.example‮<script>", kind="pc")
    title = got["ticket"]["title"]
    assert "\n" not in title and "\r" not in title and "‮" not in title and len(title) < 260


@pytest.mark.parametrize("device", [None, "", 5, ["x"]])
def test_odd_input_is_refused(device):
    tickets, *_ = make()
    with pytest.raises(MoveTicketError):
        tickets.ensure(device, MOVED)
    with pytest.raises(MoveTicketError):
        tickets.ensure("pc-1", "not a dict")


def test_a_move_cannot_be_announced_without_its_ticket_and_the_ticket_is_opened_first(tmp_path):
    tickets, desk, *_ = make()
    book = LocationBook(None, rooms=lambda: {"room-a", "room-b"}, clock=lambda: T0, ticket_gate=lambda d, r, by: tickets.for_declared_move(d, r, by=by))
    got = book.declare("pc-1", "room-b", by="kim", role="it_admin")
    assert got["source"] == "declared" and got["location_id"] == "room-b"
    assert len(desk.rows) == 1 and desk.rows[0]["created_by"] == "kim" and "room-b" in desk.rows[0]["title"]
    book.declare("pc-1", "room-a", by="kim", role="it_admin")                                     # the same device again: the open ticket is reused
    assert len(desk.rows) == 1

    def broken(*_a):
        raise RuntimeError("desk is down")

    blocked = LocationBook(None, rooms=lambda: {"room-b"}, clock=lambda: T0, ticket_gate=broken)
    with pytest.raises(LocationError) as err:
        blocked.declare("pc-1", "room-b", by="kim", role="it_admin")
    assert err.value.code == "ticket_needed" and blocked.current("pc-1")["source"] == "unknown"           # nothing was announced


def test_only_devices_that_were_set_up_get_a_ticket_and_a_broken_setting_opens_nothing():
    desk = Desk()
    tickets = MoveTickets(desk.open_ticket, desk.list_tickets, clock=lambda: T0, watched=lambda d: d == "plc-1")
    assert tickets.ensure("pc-9", MOVED, name="PC", kind="pc") == {"ticket": None, "created": False, "held_back": False, "skipped": "not_watched"}
    assert tickets.ensure("plc-1", MOVED, name="PLC", kind="plc")["created"] and len(desk.rows) == 1
    for broken in (lambda d: 1, lambda d: "yes", lambda d: None):
        assert MoveTickets(desk.open_ticket, desk.list_tickets, watched=broken).ensure("pc-2", MOVED, name="PC", kind="pc")["ticket"] is None
    def raises(d):
        raise RuntimeError("settings unreadable")
    assert MoveTickets(desk.open_ticket, desk.list_tickets, watched=raises).ensure("pc-2", MOVED, name="PC", kind="pc")["ticket"] is None
    assert MoveTickets(desk.open_ticket, desk.list_tickets).ensure("pc-2", MOVED, name="PC", kind="pc")["skipped"] == "not_watched"      # the default: nothing is watched
    assert len(desk.rows) == 1


def test_a_failing_ticket_desk_becomes_one_clear_error_and_an_audit_row():                       # checker round 1
    def broken(actor, data):
        raise RuntimeError("tables missing")

    events = []
    tickets = MoveTickets(broken, lambda: [], watched=lambda d: True, audit=lambda e, **f: events.append((e, f)))
    with pytest.raises(MoveTicketError) as err:
        tickets.ensure("pc-1", MOVED, name="PC", kind="pc")
    assert err.value.code == "ticket_desk_failed" and events == [("move_ticket_failed", {"device": "pc-1", "error": "RuntimeError"})]
