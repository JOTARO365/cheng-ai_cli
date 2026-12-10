"""The relocation watcher: what the monitor knows goes into the T-90 checker, and a move event reaches the move tickets (only for devices that were set up)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from floormon.devices.relocation.tickets import MoveTickets
from floormon.devices.relocation.watcher import RelocationWatcher

T0 = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)


class Where:
    def __init__(self):
        self.room = None

    def current(self, device_id):
        return {"location_id": self.room, "source": "device" if self.room else "unknown", "confidence": 1.0}


class Desk:
    def __init__(self):
        self.rows = []

    def open_ticket(self, actor, data):
        row = {"ticket_id": len(self.rows) + 1, "status": "open", "created_by": actor, **data}
        self.rows.append(row)
        return row, True


def make(watch_ids=("pc-1",)):
    desk, where, rows, now = Desk(), Where(), [{"id": "pc-1", "name": "PC 1", "kind": "pc", "ip": "10.0.1.5", "status": "OK"}], [T0]
    tickets = MoveTickets(desk.open_ticket, lambda: list(desk.rows), watched=lambda d: d in watch_ids, clock=lambda: now[0])
    return RelocationWatcher(lambda: rows, where, tickets, clock=lambda: now[0]), desk, where, rows, now


def test_a_device_that_answers_in_its_room_is_quiet_then_found_elsewhere_gets_one_ticket():
    w, desk, where, rows, now = make()
    where.room = "room-a"
    assert w.check() == [] and w.check() == []
    where.room = "room-b"                                                       # a socket scan says it is somewhere else
    got = w.check()
    assert [g["event"]["kind"] for g in got] == ["relocated"] and got[0]["ticket"]["created"] and len(desk.rows) == 1
    assert w.check() == [] and len(desk.rows) == 1                              # told once, no second ticket


def test_a_device_that_was_not_set_up_gets_the_event_but_no_ticket():
    w, desk, where, *_ = make(watch_ids=())
    where.room = "room-a"
    w.check()
    where.room = "room-b"
    got = w.check()
    assert got[0]["event"]["kind"] == "relocated" and got[0]["ticket"]["skipped"] == "not_watched" and desk.rows == []


def test_silence_for_three_rounds_is_lost_and_lost_opens_no_ticket_and_unknown_status_is_skipped():
    w, desk, where, rows, now = make()
    where.room = "room-a"
    w.check()
    rows[0]["status"] = "UNKNOWN"
    for _ in range(5):
        assert w.check() == []                                                  # not a guess: no round counted
    rows[0]["status"] = "DOWN"
    kinds = [[g["event"]["kind"] for g in w.check()] for _ in range(3)]
    assert kinds == [[], [], ["lost"]] and w.state_of("pc-1") == "lost" and desk.rows == []


def test_a_row_without_an_address_or_with_a_broken_id_is_skipped_and_one_bad_round_does_not_stop_the_rest():
    w, desk, where, rows, now = make()
    rows += [{"id": "", "ip": "10.0.1.9", "status": "OK"}, {"id": "pc-2", "ip": "", "status": "OK"}, {"id": None, "ip": "1.1.1.1", "status": "OK"}, {"id": "pc-3", "ip": "10.0.1.7", "status": "OK"}]
    where.room = "room-a"
    assert w.check() == [] and w.state_of("pc-3") == "normal"


def test_a_ticket_desk_that_raises_does_not_stop_the_other_devices_of_the_round():
    w, desk, where, rows, now = make(watch_ids=("pc-1", "pc-2"))
    rows.append({"id": "pc-2", "name": "PC 2", "kind": "pc", "ip": "10.0.1.6", "status": "OK"})
    where.room = "room-a"
    w.check()

    def boom(*a, **k):
        raise RuntimeError("desk down")
    w._tickets.ensure = boom
    where.room = "room-b"
    got = w.check()
    assert sorted(g["device_id"] for g in got) == ["pc-1", "pc-2"] and all(g["ticket"] == {"error": "ticket_failed"} for g in got)


def test_a_sleeping_device_is_not_counted_lost_and_an_edit_of_its_address_in_the_plan_is_followed():
    w, desk, where, rows, now = make()
    where.room = "room-a"
    w.check()
    rows[0]["sleeps"], rows[0]["status"] = True, "DOWN"
    assert [w.check() for _ in range(5)] == [[]] * 5 and w.state_of("pc-1") == "normal"
    rows[0]["sleeps"], rows[0]["status"], rows[0]["ip"] = False, "OK", "10.0.1.99"
    w.check()
    assert w._known["pc-1"].expected_ip == "10.0.1.99"
    where.room = "room-b"
    assert w.check()[0]["event"]["old_ip"] == "10.0.1.99"


def test_the_ot_flag_of_a_row_reaches_the_event():
    w, desk, where, rows, now = make()
    rows[0]["ot"] = True
    where.room = "room-a"
    w.check()
    where.room = "room-b"
    assert w.check()[0]["event"]["ot"] is True


def test_another_machine_on_the_address_of_a_device_with_a_declared_mac_is_an_ip_conflict_and_without_a_store_a_device_with_no_mac_is_never_asked():
    asked = []
    w, desk, where, rows, now = make()
    where.room = "room-a"
    w._owner = lambda ip: asked.append(ip) or "aa:bb:cc:00:00:02"
    w.check()
    assert asked == []                                                          # no MAC, nowhere to keep one: nothing to compare, no ARP sent
    rows[0]["mac"] = "AA-BB-CC-00-00-01"
    got = w.check()
    assert asked == ["10.0.1.5"] and [g["event"]["kind"] for g in got] == ["ip_conflict"] and len(desk.rows) == 1


def test_each_event_is_handed_to_the_channels_once_with_its_message_and_a_failing_channel_does_not_stop_the_watch():
    import asyncio
    from floormon.devices.relocation.watcher import watch
    w, desk, where, rows, now = make()
    where.room = "room-a"
    w.check()
    where.room = "room-b"
    told = []

    def tell(kind, params):
        told.append((kind, params))
        raise RuntimeError("chat down")

    async def go():
        task = asyncio.create_task(watch(w, every=0.01, tell=tell))
        await asyncio.sleep(0.1)
        task.cancel()
    asyncio.run(go())
    assert len(told) == 1 and told[0][0] == "device_event" and told[0][1]["device"] == "pc-1" and "PC 1" in told[0][1]["title"] and told[0][1]["detail"]


def test_the_device_event_notice_renders_in_both_languages():
    from floormon.work.notices import render
    for lang in ("th", "en"):
        assert render("device_event", {"title": "ย้ายที่แล้ว: PC 1", "detail": "จาก a ไป b", "device": "pc-1"}, lang) == ("ย้ายที่แล้ว: PC 1", "จาก a ไป b")


def _with_store(store, **kw):
    w, desk, where, rows, now = make()
    w._store, w._loaded = store, False
    return w, desk, where, rows, now


def test_a_restart_does_not_forget_a_lost_device_and_every_event_is_in_the_history():
    from floormon.devices.relocation.store import MemoryStore
    store = MemoryStore()
    w, desk, where, rows, now = _with_store(store)
    where.room = "room-a"
    w.check()
    rows[0]["status"] = "DOWN"
    for _ in range(3):
        w.check()
    assert w.state_of("pc-1") == "lost" and store.rows["pc-1"].state == "lost" and [e[1]["kind"] for e in store.events] == ["lost"]
    again, *_ = _with_store(store)                                              # the server starts again
    again._rows = lambda: rows
    again.check()
    assert again.state_of("pc-1") == "lost"


def test_nothing_is_written_until_the_old_state_has_been_read_and_a_failing_store_does_not_stop_the_round():
    from floormon.devices.relocation.store import MemoryStore

    class Down(MemoryStore):
        up = False

        def load(self):
            if not self.up:
                raise RuntimeError("database down")
            return super().load()

        def save(self, *a, **k):
            raise RuntimeError("database down")
    store = Down()
    store.rows["pc-1"] = __import__("floormon.devices.relocation", fromlist=["Known"]).Known("pc-1", state="lost", expected_ip="10.0.1.5")
    w, desk, where, rows, now = _with_store(store)
    where.room = "room-a"
    assert w.check() == [] and w._loaded is False and w.state_of("pc-1") == "normal"    # still memory-only, and no write happened (save would have raised)
    store.up = True
    w.check()
    assert w._loaded is True and w.state_of("pc-1") == "lost"  # the old row was read (one answer is not a return); save failing is only logged


def _learning(owner_mac):
    from floormon.devices.relocation.store import MemoryStore
    store = MemoryStore()
    w, desk, where, rows, now = _with_store(store)
    where.room = "room-a"
    answer = [owner_mac]
    w._owner = lambda ip: answer[0]
    return w, store, answer, desk, rows, now


def test_the_first_mac_that_answers_is_kept_and_a_different_one_later_is_an_ip_conflict():
    w, store, answer, desk, rows, now = _learning("a4:bb:cc:00:00:01")
    w.check()                                                                   # row made by the first save, then the MAC is learned in the next round
    w.check()
    assert store.rows["pc-1"].mac == "a4:bb:cc:00:00:01"
    answer[0] = "a4:bb:cc:00:00:99"
    assert [g["event"]["kind"] for g in w.check()] == ["ip_conflict"]


def test_a_randomised_mac_is_never_learned_and_a_mac_held_by_another_device_is_refused_and_a_silent_device_is_not_asked_every_round():
    w, store, answer, desk, rows, now = _learning("02:bb:cc:00:00:01")          # locally administered bit: randomised
    asked = []
    w._owner = lambda ip: asked.append(ip) or answer[0]
    w.check(); w.check()
    assert store.rows["pc-1"].mac == "" and len(asked) == 1                     # not kept, and the next round did not ask again
    now[0] += timedelta(minutes=11)
    answer[0] = "a4:bb:cc:00:00:01"
    from floormon.devices.relocation import Known
    store.rows["pc-9"] = Known("pc-9", mac="a4:bb:cc:00:00:01")
    w.check()
    assert store.rows["pc-1"].mac == ""                                         # another device already holds it: one identity per MAC


def test_the_ot_flag_in_the_device_table_is_read_every_round_and_can_be_cleared():
    w, store, answer, desk, rows, now = _learning("")
    w.check()
    assert store.set_ot("pc-1", True) and store.set_ot("nobody", True) is False
    w.check()
    assert w._known["pc-1"].ot is True
    store.set_ot("pc-1", False)
    w.check()
    assert w._known["pc-1"].ot is False


def test_a_cleared_mac_is_learned_again_from_the_next_answer_and_an_ip_conflict_ends_with_it():
    w, store, answer, desk, rows, now = _learning("a4:bb:cc:00:00:01")
    w.check()
    answer[0] = "a4:bb:cc:00:00:99"                                             # the card was replaced
    assert [g["event"]["kind"] for g in w.check()] == ["ip_conflict"]
    assert store.clear_mac("pc-1", "a4:bb:cc:00:00:01")
    assert [g["event"]["kind"] for g in w.check()] == ["resolved"] and store.rows["pc-1"].mac == "a4:bb:cc:00:00:99"
