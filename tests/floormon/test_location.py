"""T-92: where a device is at level 1: announced moves, devices that came back unannounced, the QR at the socket, IT confirmation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from floormon.devices.location import LocationBook, LocationError, RateLimit

T0 = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)


class Clock:
    now = T0

    def __call__(self):
        return self.now


def make(tmp_path=None, **kw):
    clock = Clock()
    events, located = [], []
    book = LocationBook((tmp_path / "loc.json") if tmp_path else None, outlets={"o-12": "room-b", "o-7": "room-c"},
                        codes=lambda c: {"TAG-1": "pc-1", "TAG-2": "pc-2"}.get(c), rooms=lambda: {"room-a", "room-b", "room-c"}, clock=clock,
                        audit=lambda e, **f: events.append((e, f)), on_located=lambda d, r: located.append((d, r)), **kw)
    return book, clock, events, located


def test_nothing_known_means_room_unknown_not_a_guess():
    book, *_ = make()
    assert book.current("pc-1") == {"location_id": "", "source": "unknown", "confidence": "none", "confirmed": False}


def test_only_an_it_admin_announces_a_move_and_it_is_labelled_until_confirmed_and_it_expires():
    book, clock, events, _ = make()
    for role in ("it_staff", "dept_member", "owner", ""):
        with pytest.raises(LocationError) as err:
            book.declare("pc-1", "room-b", by="x", role=role)
        assert err.value.code == "only_it_admin" and err.value.status == 403
    got = book.declare("pc-1", "room-b", by="kim", role="it_admin", hours=2)
    assert got == {"location_id": "room-b", "source": "declared", "confidence": "declared", "confirmed": False}
    clock.now = T0 + timedelta(hours=3)
    assert book.current("pc-1")["source"] == "unknown"                                   # it ran out
    assert events[0][0] == "location_declared"


@pytest.mark.parametrize("args", [("pc 1", "room-b", 5), ("pc-1", "../x", 5), ("pc-1", "room-z", 5), ("pc-1", "room-b", 0), ("pc-1", "room-b", 999), ("pc-1", "room-b", True),
                                  ("", "room-b", 5), (None, "room-b", 5)])
def test_a_bad_announcement_is_refused(args):
    book, *_ = make()
    with pytest.raises(LocationError):
        book.declare(args[0], args[1], by="kim", role="it_admin", hours=args[2])


def test_a_device_that_comes_back_without_notice_is_listed_and_an_announced_one_is_located():
    book, *_ = make()
    assert book.came_back("pc-1") == "found_unlocated"
    assert [f["device_id"] for f in book.board()["unlocated"]] == ["pc-1"] and book.current("pc-1")["source"] == "unknown"
    book.declare("pc-2", "room-c", by="kim", role="it_admin")
    assert book.came_back("pc-2") == "located" and book.board()["unlocated"][0]["device_id"] == "pc-1"


def test_one_scan_inside_the_window_matches_the_one_device_and_waits_for_it_to_confirm():
    book, clock, _, located = make()
    book.came_back("pc-1")
    clock.now = T0 + timedelta(seconds=60)
    assert book.scan("o-12") == "matched"
    now = book.current("pc-1")
    assert now == {"location_id": "room-b", "source": "user_reported", "confidence": "medium", "confirmed": False}
    assert [r["device_id"] for r in book.board()["to_confirm"]] == ["pc-1"] and located == []        # not located until IT says so
    assert book.confirm("pc-1", by="kim", role="it_admin")["confirmed"] is True
    assert located == [("pc-1", "room-b")] and book.board()["unlocated"] == []


def test_the_window_has_a_boundary_and_two_candidates_are_never_guessed():
    book, clock, *_ = make(window_sec=120)
    book.came_back("pc-1")
    clock.now = T0 + timedelta(seconds=121)
    assert book.scan("o-12") == "wait" and book.current("pc-1")["source"] == "unknown"
    clock.now = T0 + timedelta(seconds=120)
    assert book.scan("o-12") == "matched"
    book2, clock2, *_ = make()
    book2.came_back("pc-1")
    book2.came_back("pc-2")
    clock2.now = T0 + timedelta(seconds=30)
    assert book2.scan("o-7") == "wait"
    assert book2.current("pc-1")["source"] == "unknown" and book2.current("pc-2")["source"] == "unknown"


def test_a_code_printed_on_the_device_matches_exactly_without_the_window_and_a_wrong_one_matches_nothing():
    book, clock, *_ = make()
    book.came_back("pc-1")
    book.came_back("pc-2")
    clock.now = T0 + timedelta(hours=5)
    assert book.scan("o-7", code="TAG-2") == "matched"
    assert book.current("pc-2") == {"location_id": "room-c", "source": "user_reported", "confidence": "high", "confirmed": False}
    assert book.current("pc-1")["source"] == "unknown"
    assert book.scan("o-7", code="NOPE") == "wait"
    assert book.scan("o-7", code="TAG-1", waiting=True) == "matched"                       # a code is stronger than "wait"


def test_a_choice_to_wait_and_an_unknown_socket_change_nothing_and_say_the_same_thing():
    book, clock, *_ = make()
    book.came_back("pc-1")
    clock.now = T0 + timedelta(seconds=10)
    assert book.scan("o-12", waiting=True) == "wait" and book.current("pc-1")["source"] == "unknown"
    for bad in ("nope", "", None, 5, "o-12'; drop", "o-7 "):
        assert book.scan(bad) == "thanks"
    assert len(book.board()["scans"]) == 1                                                  # only the real socket was written down


def test_the_answer_to_a_scan_never_names_a_device_and_the_board_has_no_person():
    book, *_ = make()
    book.came_back("pc-1")
    for word in (book.scan("o-12"), book.scan("o-7", code="TAG-1")):
        assert word in ("thanks", "matched", "wait")
    assert "owner" not in str(book.board())


def test_only_an_it_admin_confirms_and_may_choose_the_room_and_there_must_be_one():
    book, *_ = make()
    book.came_back("pc-1")
    with pytest.raises(LocationError) as err:
        book.confirm("pc-1", by="mint", role="dept_member")
    assert err.value.status == 403
    with pytest.raises(LocationError) as none:
        book.confirm("pc-1", by="kim", role="it_admin")
    assert none.value.code == "no_room_to_confirm"
    with pytest.raises(LocationError):
        book.confirm("pc-1", by="kim", role="it_admin", room="room-z")
    done = book.confirm("pc-1", by="kim", role="it_admin", room="room-a")
    assert done["location_id"] == "room-a" and done["confidence"] == "confirmed" and book.board()["unlocated"] == []


def test_it_survives_a_restart_and_a_broken_file_is_ignored(tmp_path):
    book, *_ = make(tmp_path)
    book.came_back("pc-1")
    book.declare("pc-2", "room-c", by="kim", role="it_admin")
    again, *_ = make(tmp_path)
    assert [f["device_id"] for f in again.board()["unlocated"]] == ["pc-1"] and again.current("pc-2")["location_id"] == "room-c"
    (tmp_path / "loc.json").write_text("{broken", encoding="utf-8")
    assert make(tmp_path)[0].board()["unlocated"] == []


def test_the_rate_limit_is_per_address_and_per_socket_and_forgets():
    t = [0.0]
    limit = RateLimit(per_address=2, per_outlet=3, window_sec=100, clock=lambda: t[0])
    assert limit.allow("a", "o1") and limit.allow("a", "o1") and not limit.allow("a", "o1")
    assert limit.allow("b", "o1") and not limit.allow("c", "o1")                          # the socket's own limit
    t[0] = 101
    assert limit.allow("a", "o1")
    assert "b" not in limit._seen                                                         # a quiet address is not kept
