"""T-109: ticket words → fields → skill of the department (or global) with no model call; other departments' skills are not used; unsure fields go to the model path."""
from __future__ import annotations

from datetime import date

import pytest

from floormon.skilllib import Library
from floormon.skilllib.distill import draft
from floormon.work.triage import known_fix

TOOLS = {"ping": {"tier": "A", "args": ["host"]}, "restart_service": {"tier": "B", "args": ["service", "host"]}}
FIELDS = {"device_kind": "printer", "symptom": "not_working"}
CASE = {"status": "done", "ticket_id": 1, "title": "t", "fields": FIELDS,
        "steps": [{"kind": "manual", "text": "Restart the print spooler"}, {"kind": "tool", "tool": "ping", "args": {"host": "prn-01"}}]}
WORDS = ["เครื่องปริ้นใช้ไม่ได้", "พิมพ์ไม่ออก", "ปริ้นไม่ได้", "printer not printing"]


def make(approved=lambda a, w: a == "good"):
    lib = Library(None, tools=TOOLS, approved=approved, today=lambda: date(2026, 12, 8), seal_key=b"k" * 32)
    draft(lib, CASE, dept="it", card_id="c1")
    lib.activate("it", "c1", [("rita", "it_admin")])
    return lib


def look(lib, dept, title, **more):
    return known_fix({"title": title, "detail": "", "device_id": "", **more}, dept, lib, allowed_tools=frozenset({"ping"}))


@pytest.mark.parametrize("title", WORDS)
def test_the_departments_own_skill_is_used_whatever_the_words(title):
    got = look(make(), "it", title)
    assert got["source"] == "card" and got["card"] == "c1" and got["classified"]["fields"] == FIELDS


@pytest.mark.parametrize("dept", ["accounting", "sales", "hr"])
@pytest.mark.parametrize("title", WORDS)
def test_other_departments_do_not_get_it_until_it_is_global_and_then_all_do(dept, title):
    lib = make()
    assert look(lib, dept, title)["source"] == "model"
    lib.promote("c1", "good")
    assert look(lib, dept, title)["source"] == "card"


def test_unsure_words_go_to_the_model_path_and_say_what_was_not_settled():
    got = look(make(), "it", "ใช้งานไม่ได้")
    assert got["source"] == "model" and "kind_unknown" in got["classified"]["why"]
    assert look(make(), "it", "ปริ้นสแกนไม่ได้")["source"] == "model"


def test_a_skill_with_a_tool_the_person_may_not_use_is_refused_not_run():
    lib = make()
    got = known_fix({"title": "printer not printing", "detail": "", "device_id": ""}, "it", lib, allowed_tools=frozenset())
    assert got["source"] == "refused" and got["tools"] == ["ping"]


def test_a_problem_with_no_skill_is_noted_for_later_and_the_model_is_not_called_here():
    lib = make()
    got = look(lib, "it", "เน็ตช้ามาก")
    assert got["source"] == "model" and got["classified"]["fields"] == {"device_kind": "network", "symptom": "slow"}
    from floormon.skilllib import fingerprint
    fp = fingerprint({"device_kind": "network", "symptom": "slow"})
    assert lib.problem_count("it", fp) == 1 and lib.problem_count("sales", fp) == 0         # counted for this department only
    look(lib, "it", "เน็ตช้า")
    assert lib.problem_count("it", fp) == 2


@pytest.mark.parametrize("ticket,dept", [(None, "it"), ([], "it"), ("printer", "it"), ({"title": "printer not printing"}, None), ({"title": "printer not printing"}, ["it"]), ({"title": "printer not printing"}, ""), ({}, "it")])
def test_odd_input_goes_to_the_model_path_and_never_crashes(ticket, dept):
    assert known_fix(ticket, dept, make(), allowed_tools=frozenset({"ping"}))["source"] == "model"


def test_a_ticket_with_two_kinds_of_problem_is_not_given_one_skill():
    got = look(make(), "it", "printer and wifi not working")
    assert got["source"] == "model"
