"""The warnings from the IP plan: off until switched on, each problem told once, one ticket per device, only the owner switches."""
import pytest

from floormon.devices import ip_plan
from floormon.devices.ip_watch import MARK, SEPARATE_MAX, IpWatch
from floormon.work.notices import render

PLAN = ip_plan.checked({"networks": [{"name": "lan", "cidr": "192.168.1.0/24"}],
                        "ranges": [{"from": "192.168.1.20", "to": "192.168.1.29", "types": ["printer"], "action": "ticket"},
                                   {"from": "192.168.1.100", "to": "192.168.1.200", "types": ["pc"]}]})


def pc(ident, ip, kind="pc"):
    return {"id": ident, "name": ident.upper(), "kind": kind, "room": "office", "dept": "", "ot": False, "ip": ip}


class Desk:
    def __init__(self):
        self.tickets = []

    def open(self, actor, data):
        self.tickets.append({**data, "status": "open"})


def watcher(rows, desk=None, path=None):
    desk = desk or Desk()
    return IpWatch(path, lambda: PLAN, lambda: rows, open_ticket=desk.open, list_tickets=lambda: desk.tickets), desk


def test_nothing_is_told_until_it_is_switched_on_but_the_problems_can_be_seen():
    w, desk = watcher([pc("a", "192.168.1.25")])
    assert w.check() == [] and desk.tickets == []
    assert w.status()["on"] is False and [p["code"] for p in w.status()["problems"]] == ["wrong_range"]


def test_a_problem_is_told_once_and_again_only_after_it_was_gone_or_changed():
    rows = [pc("a", "192.168.1.25")]
    w, _ = watcher(rows)
    w.switch(True)
    [(kind, params)] = w.check()
    assert kind == "ip_plan" and params["device"] == "A" and "192.168.1.100" in params["range"]
    assert w.check() == [] and w.check() == []
    rows[0]["ip"] = "192.168.1.26"
    assert len(w.check()) == 1
    rows[0]["ip"] = "192.168.1.150"
    assert w.check() == []
    rows[0]["ip"] = "192.168.1.26"
    assert len(w.check()) == 1


def test_what_was_told_survives_a_restart(tmp_path):
    path = tmp_path / "ip_alerts.json"
    w, _ = watcher([pc("a", "192.168.1.25")], path=path)
    w.switch(True)
    assert len(w.check()) == 1
    again, _ = watcher([pc("a", "192.168.1.25")], path=path)
    assert again.status()["on"] is True and again.check() == []


def test_a_damaged_file_leaves_the_warnings_off(tmp_path):
    path = tmp_path / "ip_alerts.json"
    path.write_text("{", encoding="utf-8")
    w, _ = watcher([pc("a", "192.168.1.25")], path=path)
    assert w.check() == [] and w.status()["on"] is False


def test_nothing_is_marked_told_while_nobody_can_be_told():
    w, _ = watcher([pc("a", "192.168.1.25")])
    w.switch(True)
    assert w.check(can_tell=False) == []
    assert len(w.check(can_tell=True)) == 1


def test_a_ticket_range_opens_one_open_ticket_per_device_and_a_notify_range_none():
    rows = [pc("c", "192.168.1.60")]                    # the PCs' range only notifies
    w, desk = watcher(rows)
    w.switch(True)
    assert len(w.check()) == 1 and desk.tickets == []
    for last in (60, 61, 62):
        rows[:] = [pc("p", f"192.168.1.{last}", "printer")]
        assert len(w.check()) == 1
    assert [t["device_id"] for t in desk.tickets] == ["p"] and desk.tickets[0]["title"].startswith(MARK)
    desk.tickets[0]["status"] = "closed"
    rows[:] = [pc("p", "192.168.1.63", "printer")]
    w.check()
    assert len(desk.tickets) == 2


def test_a_ticket_that_cannot_be_opened_is_tried_again():
    def broken(actor, data):
        raise RuntimeError("desk away")
    w = IpWatch(None, lambda: PLAN, lambda: [pc("p", "192.168.1.60", "printer")], open_ticket=broken)
    w.switch(True)
    assert w.check() == [] and w.check() == []
    desk = Desk()
    w._open, w._list = desk.open, lambda: desk.tickets
    assert len(w.check()) == 1 and len(desk.tickets) == 1


def test_many_new_problems_are_one_summary():
    rows = [pc(f"d{n}", f"192.168.1.{30 + n}") for n in range(SEPARATE_MAX + 1)]
    w, _ = watcher(rows)
    w.switch(True)
    assert w.check() == [("ip_plan_many", {"count": SEPARATE_MAX + 1})] and w.check() == []


def test_an_address_written_on_two_devices_is_told():
    w, _ = watcher([pc("a", "192.168.1.150"), pc("b", "192.168.1.150")])
    w.switch(True)
    [(_, params)] = w.check()
    assert params["codes"] == "duplicate" and params["device"] == "A, B"


def test_it_cannot_be_switched_on_without_a_plan():
    w = IpWatch(None, lambda: {"networks": [], "ranges": []}, list)
    with pytest.raises(ip_plan.PlanError):
        w.switch(True)


@pytest.mark.parametrize("language", ["th", "en"])
def test_the_notices_have_words(language):
    for code in ("wrong_range", "wrong_kind", "wrong_dept", "wrong_room", "outside", "reserved_used", "duplicate"):
        subject, body = render("ip_plan", {"device": "A", "ip": "192.168.1.25", "codes": code, "range": ""}, language)
        assert "A" in subject and (code == "outside" or code not in body) and "{" not in subject + body
    assert "7" in render("ip_plan_many", {"count": 7}, language)[0]


def test_a_range_changed_to_ticket_still_gets_its_ticket():
    quiet = ip_plan.checked({"networks": PLAN["networks"], "ranges": [{**PLAN["ranges"][0], "action": "notify"}]})
    plans, desk = [quiet], Desk()
    w = IpWatch(None, lambda: plans[0], lambda: [pc("p", "192.168.1.60", "printer")], open_ticket=desk.open, list_tickets=lambda: desk.tickets)
    w.switch(True)
    w.check()
    assert desk.tickets == []
    plans[0] = PLAN
    w.check()
    assert len(desk.tickets) == 1


def test_devices_missing_for_a_moment_are_not_told_again():
    rows = [pc("a", "192.168.1.25"), pc("b", "192.168.1.150"), pc("c", "192.168.1.150")]
    w, _ = watcher(rows)
    w.switch(True)
    assert len(w.check()) == 2
    kept, rows[:] = list(rows), []
    assert w.check() == []
    rows[:] = kept
    assert w.check() == []


def test_what_was_fixed_while_off_is_new_when_it_comes_back():
    rows = [pc("a", "192.168.1.25")]
    w, _ = watcher(rows)
    w.switch(True)
    w.check()
    w.switch(False)
    rows[0]["ip"] = "192.168.1.150"
    assert w.check() == []
    rows[0]["ip"] = "192.168.1.25"
    w.switch(True)
    assert len(w.check()) == 1


def test_a_file_that_cannot_be_written_does_not_stop_or_repeat_the_notice(tmp_path):
    w, _ = watcher([pc("a", "192.168.1.25")], path=tmp_path / "x.json")
    w.switch(True)
    w.path = tmp_path / "x.json" / "under-a-file.json"
    assert len(w.check()) == 1 and w.check() == []
