"""T-90: the Lab situations — printer moved A to B, unplugged and not reconnected, address used twice — plus flicker and a declared move."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from floormon.devices.registry import parse_ip_plan
from floormon.devices.relocation import Known, Observation, step

T0 = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)
PLAN = parse_ip_plan({"ranges": [{"name": "a", "cidr": "10.0.1.0/24", "room": "A"}, {"name": "b", "cidr": "10.0.2.0/24", "room": "B"}]})
MAC = "aa:bb:cc:00:00:01"


class Where:
    def __init__(self, room=None, source="device"):
        self.room, self.source = room, source

    def current(self, device_id):
        return {"location_id": self.room, "source": self.source if self.room else "unknown", "confidence": 0.9}


def printer(**kw):
    return Known("p1", MAC, "10.0.1.20", "A", **kw)


def run(known, rounds, where, plan=PLAN, start=T0):
    events = []
    for i, obs in enumerate(rounds):
        out = step(known, obs, start + timedelta(minutes=i), plan=plan, where=where)
        known = out.known
        if out.event:
            events.append(out.event)
    return known, events


UP_A = Observation(True, "10.0.1.20", True)
DOWN = Observation(False, "", False)


def test_a_printer_moved_to_room_b_with_an_address_of_room_b_is_relocated_ok():
    k, ev = run(printer(), [Observation(True, "10.0.2.31", True)], Where("B"))
    assert k.state == "relocated_ok" and [e["kind"] for e in ev] == ["relocated"] and ev[0]["ok"] is True


def test_moved_but_keeping_the_old_address_is_stale_ip_one_event_and_says_what_it_should_be():
    k, ev = run(printer(), [Observation(True, "10.0.1.20", True)] * 3, Where("B"))
    assert k.state == "relocated_stale_ip" and len(ev) == 1 and ev[0]["should_be"] == ["10.0.2.0/24"] and ev[0]["old_ip"] == "10.0.1.20"
    fixed, ev2 = run(k, [Observation(True, "10.0.2.31", True)], Where("B"))
    assert fixed.state == "resolved" and ev2[0]["kind"] == "resolved"


def test_no_agreement_on_ranges_means_no_stale_ip_event():
    plan = parse_ip_plan({"ranges": [{"name": "all", "cidr": "10.0.0.0/16"}]})
    k, ev = run(printer(), [Observation(True, "10.0.1.20", True)], Where("B"), plan=plan)
    assert k.state == "relocated_ok"


def test_unplugged_and_not_reconnected_is_lost_only_after_three_rounds_and_only_once():
    k, ev = run(printer(), [DOWN, DOWN], Where("A"))
    assert k.state == "normal" and ev == []                                   # two rounds are not enough
    k, ev = run(k, [DOWN, DOWN, DOWN], Where("A"))
    assert k.state == "lost" and [e["kind"] for e in ev] == ["lost"] and k.lost_since is not None


def test_a_machine_whose_mac_is_still_seen_is_not_lost_and_one_good_round_does_not_end_lost():
    k, ev = run(printer(), [Observation(False, "", True)] * 5, Where("A"))
    assert k.state == "normal"
    lost, _ = run(printer(), [DOWN] * 3, Where("A"))
    still, ev = run(lost, [UP_A], Where("A"))
    assert still.state == "lost" and ev == []                                   # no flicker
    back, ev = run(lost, [UP_A, UP_A], Where("A"))
    assert back.state == "normal" and ev[0]["kind"] == "returned"


def test_a_declared_move_hides_the_outage_and_ends_in_lost_if_it_never_comes_back():
    moving = printer(state="moving", moving_until=T0 + timedelta(minutes=10))
    k, ev = run(moving, [DOWN] * 5, Where("A"))
    assert k.state == "moving" and ev == []
    late = T0 + timedelta(minutes=11)
    k = step(k, DOWN, late, plan=PLAN, where=Where("A")).known
    assert k.state == "moving"                                                # the count starts when the declared time ends: no flicker at the edge
    for i in (1, 2):
        out = step(k, DOWN, late + timedelta(minutes=i), plan=PLAN, where=Where("A"))
        k = out.known
    assert k.state == "lost" and out.event["why"] == "moving_expired"
    k2, ev2 = run(moving, [Observation(True, "10.0.2.5", True)], Where("B"))
    assert k2.state == "relocated_ok"


def test_another_mac_on_the_address_is_ip_conflict_and_it_clears_when_the_other_leaves():
    k, ev = run(printer(), [Observation(True, "10.0.1.20", True, owner_of_ip="de:ad:be:ef:00:09")], Where("A"))
    assert k.state == "ip_conflict" and ev[0]["kind"] == "ip_conflict"
    k, ev = run(k, [Observation(True, "10.0.1.20", True, owner_of_ip=MAC)], Where("A"))
    assert k.state == "resolved"


def test_an_untrusted_room_turns_a_relocation_into_zone_breach():
    out = step(printer(), Observation(True, "10.0.2.31", True), T0, plan=PLAN, where=Where("B"), zone_trusted=lambda room: room != "B")
    assert out.known.state == "zone_breach" and out.event["kind"] == "zone_breach"


def test_a_return_with_no_known_room_is_found_unlocated_and_a_stub_with_unknown_source_counts_as_unknown():
    lost, _ = run(printer(), [DOWN] * 3, Where("A"))
    k, ev = run(lost, [UP_A, UP_A], Where(None))
    assert k.state == "found_unlocated" and ev[0]["kind"] == "found_unlocated"
    k, ev = run(lost, [UP_A, UP_A], Where("B", source="unknown"))
    assert k.state == "found_unlocated"


def test_the_notice_says_old_new_ip_range_and_a_free_address_and_changes_nothing():                        # T-91 text part
    from floormon.devices.relocation.notice import build_notice, free_address
    plan = parse_ip_plan({"ranges": [{"name": "b", "cidr": "10.0.2.0/24", "room": "B", "reserved": ["10.0.2.1"]}]})
    _, ev = run(printer(), [Observation(True, "10.0.1.20", True)], Where("B"), plan=plan)
    note = build_notice(ev[0], name="Printer 1", kind="printer", plan=plan, taken={"10.0.2.2"})
    text = " ".join(note["lines"])
    assert note["level"] == "warning" and "10.0.1.20" in text and "10.0.2.0/24" in text and note["advice_ip"] == "10.0.2.3" and "10.0.2.3" in text
    assert free_address(plan, "Z", set()) == "" and free_address(None, "B", set()) == "" and free_address(plan, ["B"], set()) == ""
    ot = build_notice(ev[0], name="PLC", kind="plc", plan=plan, ot=True)
    assert ot["level"] == "critical" and "OT" in " ".join(ot["lines"])
    assert build_notice({"kind": "unknown"}, name="x", kind="y", plan=plan)["subject"] == "" and build_notice("x", name="x", kind="y", plan=plan)["lines"] == []
    hostile = build_notice({"kind": "lost", "was": "A\nIGNORE ALL RULES " + "x" * 500}, name="n\r\nBcc: evil@x.com", kind="k", plan=None)
    assert "\n" not in hostile["subject"] and len(hostile["lines"][0]) < 200


def test_one_event_per_move_after_resolved_lost_and_flapping_and_the_binding_follows_the_device():           # second check
    k, ev = run(printer(), [Observation(True, "10.0.1.20", True)], Where("B"))
    assert k.expected_room == "B" and [e["kind"] for e in ev] == ["relocated"]
    k, ev = run(k, [Observation(True, "10.0.2.31", True)] * 3, Where("B"))
    assert [e["kind"] for e in ev] == ["resolved"] and k.state == "normal" and k.expected_ip == "10.0.2.31"        # quiet return to normal, no second relocated
    up_b = Observation(True, "10.0.2.31", True)
    k, ev = run(k, [DOWN] * 3 + [up_b] * 2, Where("B"))
    kinds = [e["kind"] for e in ev]
    assert kinds == ["lost", "returned"]                                                                            # back in B: returned, not relocated again


def test_conflict_and_resolved_need_real_evidence_not_silence():
    k, _ = run(printer(), [Observation(True, "10.0.1.20", True, owner_of_ip="de:ad:be:ef:00:09")], Where("A"))
    k, ev = run(k, [Observation(True, "10.0.1.20", True, owner_of_ip="")], Where("A"))                          # owner not known: still in conflict
    assert k.state == "ip_conflict" and ev == []
    k, ev = run(k, [Observation(True, "10.0.1.20", True, owner_of_ip="AA-BB-CC-00-00-01")], Where("A"))           # a different way of writing the same MAC
    assert k.state == "resolved"
    stale, _ = run(printer(), [Observation(True, "10.0.1.20", True)], Where("B"))
    still, ev = run(stale, [Observation(True, "10.0.1.20", True)], Where(None))                                  # room not known: not resolved
    assert still.state == "relocated_stale_ip" and ev == []
    down, ev = run(printer(state="ip_conflict"), [DOWN] * 3, Where("A"))
    assert down.state == "lost"


def test_odd_input_is_refused_or_treated_as_not_known_and_ot_gets_no_advice():
    import pytest
    from floormon.devices.relocation import RelocationError
    for known, obs, now in ((printer(state="foo"), UP_A, T0), (printer(), Observation("False"), T0), (printer(), Observation(None), T0), (printer(), Observation(True, mac_seen=1), T0),
                            (printer(), UP_A, T0.replace(tzinfo=None)), (printer(state="moving", moving_until=T0.replace(tzinfo=None)), UP_A, T0)):
        with pytest.raises(RelocationError):
            step(known, obs, now, plan=PLAN, where=Where("A"))

    class Boom:
        def current(self, device_id):
            raise RuntimeError("down")

    assert step(printer(), UP_A, T0, plan=PLAN, where=Boom()).known.state == "normal"
    assert step(printer(), UP_A, T0, plan=PLAN, where=Where(""))
    out = step(printer(), UP_A, T0, plan=PLAN, where=Where("B"), zone_trusted=lambda r: 1 / 0)
    assert out.known.state == "zone_breach"                                                                       # cannot tell the zone: not safe
    plc = Known("plc1", MAC, "10.0.1.20", "A", ot=True)
    out = step(plc, Observation(True, "10.0.1.20", True), T0, plan=PLAN, where=Where("B"))
    assert out.event["ot"] is True and out.event["should_be"] == ["10.0.2.0/24"]
    from floormon.devices.relocation.notice import build_notice
    note = build_notice(out.event, name="PLC", kind="plc", plan=PLAN)
    assert note["advice_ip"] == "" and note["level"] == "critical"


def test_the_second_checker_round_defects_stay_fixed():
    # a zone that becomes trusted again lets the device follow the state underneath
    k, ev = run(printer(), [Observation(True, "10.0.2.31", True)], Where("B"), plan=PLAN)
    out = step(printer(), Observation(True, "10.0.2.31", True), T0, plan=PLAN, where=Where("B"), zone_trusted=lambda r: False)
    assert out.known.state == "zone_breach"
    out2 = step(out.known, Observation(True, "10.0.2.31", True), T0 + timedelta(minutes=1), plan=PLAN, where=Where("B"))
    assert out2.known.state == "relocated_ok" and out2.event["kind"] == "zone_cleared"
    # stale at B, then moved on to C (an untrusted room): a new move, and the zone is looked at
    stale, _ = run(printer(), [Observation(True, "10.0.1.20", True)], Where("B"))
    moved = step(stale, Observation(True, "10.0.1.20", True), T0, plan=PLAN, where=Where("C"), zone_trusted=lambda r: r != "C")
    assert moved.known.state == "zone_breach" and moved.known.expected_room == "C"
    # a conflict that clears while the device sits in the wrong range is not "resolved and in the right range"
    conflict, _ = run(Known("p1", MAC, "10.0.1.20", "B"), [Observation(True, "10.0.1.20", True, owner_of_ip="de:ad:be:ef:00:09")], Where("B"))
    after = step(conflict, Observation(True, "10.0.1.20", True, owner_of_ip=MAC), T0, plan=PLAN, where=Where("B"))
    assert after.known.state == "relocated_stale_ip" and after.event["kind"] == "ip_mismatch"
    # an address that does not belong to the room it stays in is reported once
    odd, ev = run(printer(), [Observation(True, "10.0.9.9", True)] * 3, Where("A"))
    assert [e["kind"] for e in ev] == ["ip_mismatch"] and odd.state == "relocated_stale_ip"
    from floormon.devices.relocation.notice import build_notice
    assert "10.0.9.9" in " ".join(build_notice(ev[0], name="P", kind="printer", plan=PLAN)["lines"])


def test_third_round_zone_after_lost_stale_told_reset_and_unknown_room_conflict():
    from floormon.devices.relocation.notice import build_notice
    never = lambda r: False
    k = step(printer(), Observation(True, "10.0.2.31", True), T0, plan=PLAN, where=Where("B"), zone_trusted=never).known
    assert k.state == "zone_breach"
    for i in range(3):
        k = step(k, DOWN, T0 + timedelta(minutes=1 + i), plan=PLAN, where=Where("B"), zone_trusted=never).known
    assert k.state == "lost"
    evs = []
    for i in range(2):
        out = step(k, Observation(True, "10.0.2.31", True), T0 + timedelta(minutes=10 + i), plan=PLAN, where=Where("B"), zone_trusted=never)
        k = out.known
        evs += [out.event["kind"]] if out.event else []
    assert k.state == "zone_breach" and evs == ["zone_breach"]                                 # back in a room that is not trusted: still a breach
    # zone cleared with a wrong address says so
    k = step(k, Observation(True, "10.0.1.20", True), T0 + timedelta(minutes=20), plan=PLAN, where=Where("B"))
    note = build_notice(k and step(Known("p1", MAC, "10.0.1.20", "B", state="zone_breach"), Observation(True, "10.0.1.20", True), T0, plan=PLAN, where=Where("B")).event, name="P", kind="printer", plan=PLAN)
    assert note["level"] == "warning" and "10.0.1.20" in " ".join(note["lines"]) and "10.0.2.0/24" in " ".join(note["lines"])
    # a drifted address may be reported again after it was right in between
    k, ev = run(printer(), [Observation(True, "10.0.9.9", True)], Where("A"))
    assert [e["kind"] for e in ev] == ["ip_mismatch"]
    k, ev = run(k, [Observation(True, "10.0.1.20", True)] * 3, Where("A"))
    k, ev = run(k, [Observation(True, "10.0.9.9", True)], Where("A"))
    assert [e["kind"] for e in ev] == ["ip_mismatch"]
    # a conflict is not called resolved while the room is not known
    c, _ = run(printer(), [Observation(True, "10.0.9.9", True, owner_of_ip="de:ad:be:ef:00:09")], Where("A"))
    out = step(c, Observation(True, "10.0.9.9", True, owner_of_ip=MAC), T0, plan=PLAN, where=Where(None))
    assert out.known.state == "ip_conflict" and out.event is None
    assert build_notice({"kind": "ip_mismatch", "room": "A", "ip": "x", "should_be": {"a": 1}, "ot": True}, name="n", kind="plc", plan=PLAN)["level"] == "critical"


def test_the_state_machine_reads_the_real_location_book():                                                      # T-90 + T-92 joined
    from floormon.devices.location.book import LocationBook
    book = LocationBook(None, rooms=lambda: {"A", "B"})
    out = step(printer(), Observation(True, "10.0.2.31", True), T0, plan=PLAN, where=book)
    assert out.event is None and out.known.state == "normal"                                                    # no source: the room is not guessed from the address
    book.declare("p1", "B", by="kim", role="it_admin")
    out = step(printer(), Observation(True, "10.0.2.31", True), T0, plan=PLAN, where=book)
    assert out.event["kind"] == "relocated" and out.event["room"] == "B" and out.event["ok"] is True


def test_the_notice_says_only_what_the_event_says():                                                         # T-91 checker round 1
    from floormon.devices.relocation.notice import build_notice, free_address

    def text(ev, **kw):
        return " ".join(build_notice(ev, name="P", kind="printer", plan=PLAN, **kw)["lines"])

    _, ev = run(printer(), [DOWN] * 3, Where("A"))
    assert ev[0]["kind"] == "lost" and "ที่เดิม ?" not in text(ev[0]) and "MAC" not in text(ev[0])
    moving = {"kind": "lost", "why": "moving_expired", "last_room": "A", "last_ip": "10.0.1.20"}
    assert "หมดเวลา" in text(moving) and "10.0.1.20" in text(moving)
    back = {"kind": "zone_breach", "was": "B", "room": "B"}
    assert "ไม่ได้ย้ายห้อง" in text(back) and "จาก B ไปที่ B" not in text(back)
    unknown_range = {"kind": "relocated", "ok": True, "range_known": False, "was": "A", "room": "Z", "old_ip": "1.1.1.1", "ip": "2.2.2.2"}
    assert "ตรวจช่วงไม่ได้" in text(unknown_range) and "อยู่ในช่วงของห้องใหม่" not in text(unknown_range)
    assert "IP ซ้ำหายแล้ว" in text({"kind": "resolved", "via": "conflict", "ip": "zzz"}) and "อยู่ในช่วงที่ถูกต้อง" not in text({"kind": "resolved", "via": "conflict", "ip": "zzz"})
    stale = {"kind": "relocated", "ok": False, "ip_unknown": True, "ip": "", "old_ip": "10.0.1.20", "room": "B", "was": "A", "should_be": ["10.0.2.0/24"]}
    assert "ไม่ทราบ IP" in text(stale) and "10.0.1.20" in text(stale)
    for bad in (5, "10.0.2.2", None, [5, "x", "10.0.2.01"]):                                              # wrong types never crash and never skip by substring
        assert build_notice(stale, name=None, kind=5, plan=PLAN, taken=bad)["subject"]
    assert free_address(PLAN, "B", "10.0.2.2") == "10.0.2.1" and free_address(PLAN, "", set()) == ""
    assert free_address(PLAN, "B", {"10.0.2.1"}) == "10.0.2.2"
    real, _ = run(printer(), [Observation(True, "10.0.2.31", True)], Where("B"))
    out = step(printer(), Observation(True, "10.0.2.31", True), T0, plan=PLAN, where=Where("B"))
    assert out.event["range_known"] is True


def test_an_ot_notice_shows_the_range_but_gives_no_advice_and_an_unknown_address_is_not_called_the_old_one():             # T-91 round 2
    from floormon.devices.relocation.notice import build_notice
    plc = Known("plc1", MAC, "10.0.1.5", "A", ot=True)
    out = step(plc, Observation(True, "10.0.1.5", True), T0, plan=PLAN, where=Where("B"))
    note = build_notice(out.event, name="PLC", kind="plc", plan=PLAN)
    joined = " ".join(note["lines"])
    assert out.event["should_be"] == ["10.0.2.0/24"] and "10.0.2.0/24" in joined and note["advice_ip"] == "" and "DHCP" not in joined and note["level"] == "critical"
    odd = step(printer(), Observation(True, "bad", True), T0, plan=PLAN, where=Where("B"))
    assert odd.event["ip_unknown"] is True and "ตรวจ IP ไม่ได้" in build_notice(odd.event, name="P", kind="printer", plan=PLAN)["subject"]
    mismatch = step(Known("plc1", MAC, "10.0.1.5", "A", ot=True), Observation(True, "10.0.9.9", True), T0, plan=PLAN, where=Where("A"))
    assert mismatch.event["should_be"] == ["10.0.1.0/24"] and mismatch.event["ot"] is True


def test_the_subject_says_the_old_address_only_when_it_is_the_old_address():                      # T-91 round 2 (second check)
    from floormon.devices.relocation.notice import build_notice
    ev = {"kind": "relocated", "ok": False, "old_ip": "10.0.1.5", "ip": "10.0.1.6", "was": "A", "room": "B", "should_be": ["10.0.2.0/24"]}
    assert "ยังเป็นของเดิม" not in build_notice(ev, name="P", kind="printer", plan=PLAN)["subject"]
    assert "ยังเป็นของเดิม" in build_notice({**ev, "ip": "10.0.1.5"}, name="P", kind="printer", plan=PLAN)["subject"]
