"""T-50: cards are data with a hash; repeated problems count; fingerprints ignore free text; departments are separate; global needs an approval."""
from __future__ import annotations

import json
from datetime import date

import pytest

from floormon.skilllib import CardError, Library, fingerprint, load, make

TOOLS = {"ping": {"tier": "A", "args": ["host"]}, "restart_service": {"tier": "B", "args": ["service", "host"]}, "reset_password": {"tier": "D", "args": ["account"]}}
FP = fingerprint({"device_kind": "printer", "symptom": "offline"})


def body(**kw):
    base = {"id": "printer-offline", "dept": "it", "title": "Printer offline", "version": 1, "fingerprint": FP, "provenance": {"from": "case-12"}, "review_due": "2027-06-01",
            "steps": [{"kind": "manual", "text": "Check the power light"}, {"kind": "tool", "tool": "ping", "args": {"host": "prn-01"}}]}
    return {**base, **kw}


def lib(tmp_path=None, **kw):
    return Library(tmp_path / "lib.json" if tmp_path else None, tools=TOOLS, today=lambda: date(2026, 12, 8), **kw)


def test_the_fingerprint_comes_from_fields_only_and_not_from_words():
    a = fingerprint({"device_kind": "Printer", "symptom": "offline ", "free_text": "the printer on floor 2 is dead, call Mint"})
    b = fingerprint({"device_kind": "printer", "symptom": "offline", "free_text": "completely different words"})
    assert a == b == FP and len(a) == 24
    assert fingerprint({"device_kind": "printer", "symptom": "jam"}) != a
    for bad in ({}, {"device_kind": ""}, {"symptom": "the printer is not working at all"}, "x", None, {"symptom": "a" * 41}):
        with pytest.raises(CardError):
            fingerprint(bad)


def test_a_repeat_adds_to_the_count_and_makes_no_new_row(tmp_path):
    lb = lib(tmp_path)
    assert [lb.note_problem("it", FP) for _ in range(3)] == [1, 2, 3] and lb.note_problem("sales", FP) == 1
    assert len(lb._problems) == 2 and lib(tmp_path).problem_count("it", FP) == 3


def test_a_card_must_use_registered_tools_with_listed_arguments_and_clean_text():
    for steps in ([{"kind": "tool", "tool": "format_disk", "args": {}}], [{"kind": "tool", "tool": "ping", "args": {"host": "h", "evil": "x"}}], [{"kind": "tool", "tool": "ping", "args": {"host": ["a"]}}],
                  [{"kind": "tool", "tool": "ping", "args": {"host": "password: Sup3rSecretValue-9981-real"}}], [{"kind": "manual", "text": ""}], [{"kind": "shell", "text": "rm -rf /"}],
                  [{"kind": "manual", "text": "x", "tool": "ping"}], [], "x", [5]):
        with pytest.raises(CardError):
            make(body(steps=steps), status="draft", tools=TOOLS)
    assert make(body(), status="draft", tools=TOOLS).tier == "A"
    assert make(body(steps=[{"kind": "tool", "tool": "reset_password", "args": {"account": "mint"}}]), status="draft", tools=TOOLS).tier == "D"


def test_new_cards_are_drafts_and_activation_needs_enough_authority_for_the_tier(tmp_path):
    lb = lib(tmp_path)
    with pytest.raises(CardError):
        lb.add(body(), status="active")
    lb.add(body())
    assert lb.find("it", FP) is None                                                  # a draft is never found
    with pytest.raises(CardError):
        lb.activate("it", "printer-offline", [("sam", "it_staff")])
    lb.activate("it", "printer-offline", [("rita", "it_admin")])
    assert lb.find("it", FP).id == "printer-offline"
    lb.add(body(id="risky", fingerprint=fingerprint({"symptom": "locked"}), steps=[{"kind": "tool", "tool": "reset_password", "args": {"account": "mint"}}]))
    for who in ([("rita", "it_admin")], [("boss", "owner")], [("rita", "it_admin"), ("rita", "it_admin")], [("rita", "it_admin"), ("sam", "it_staff")]):
        with pytest.raises(CardError):
            lb.activate("it", "risky", who)                                            # tier D: an administrator AND the owner, two people
    lb.activate("it", "risky", [("rita", "it_admin"), ("boss", "owner")])
    told = []
    lb.add(body(id="mid", fingerprint=fingerprint({"symptom": "stuck"}), steps=[{"kind": "tool", "tool": "restart_service", "args": {"service": "spooler", "host": "prn-01"}}]))
    with pytest.raises(CardError):
        lb.activate("it", "mid", [("rita", "it_admin")])                               # tier B needs a fresh step-up
    lb.activate("it", "mid", [("rita", "it_admin")], step_up=True, notify_owner=lambda c, w: told.append(c))
    assert told == ["mid"]


def test_a_card_edited_outside_the_steps_is_refused_when_loaded(tmp_path):
    lb = lib(tmp_path)
    lb.add(body())
    lb.activate("it", "printer-offline", [("rita", "it_admin")])
    path = tmp_path / "lib.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["cards"][0]["steps"][1]["args"]["host"] = "evil-host"                         # someone edits the file by hand
    path.write_text(json.dumps(data), encoding="utf-8")
    again = lib(tmp_path)
    assert again.rejected == ["printer-offline"] and again.find("it", FP) is None
    data["cards"][0]["steps"][1]["args"]["host"] = "prn-01"
    data["cards"][0]["tier"] = "A"
    data["cards"][0]["content_hash"] = "0" * 64
    path.write_text(json.dumps(data), encoding="utf-8")
    assert lib(tmp_path).rejected == ["printer-offline"]
    with pytest.raises(CardError) as err:
        load({**data["cards"][0], "content_hash": "0" * 64}, tools=TOOLS)
    assert err.value.code == "hash_mismatch"


def test_a_department_does_not_find_another_departments_card_by_search_id_or_fingerprint():
    lb = lib()
    lb.add(body(dept="hr", id="hr-card"))
    lb.activate("hr", "hr-card", [("rita", "it_admin")])
    assert lb.find("it", FP) is None and lb.search("it") == [] and lb.search("hr")[0]["id"] == "hr-card"
    with pytest.raises(CardError) as err:
        lb.get("it", "hr-card")
    assert err.value.code == "not_found"
    with pytest.raises(CardError):
        lb.record("it", "hr-card", True)
    with pytest.raises(CardError):
        lb.activate("it", "hr-card", [("boss", "owner")])


def test_global_only_through_an_approval_for_that_exact_card_and_version():
    asked = []
    lb = lib(approved=lambda aid, what: asked.append(what) or aid == "good")
    lb.add(body())
    lb.activate("it", "printer-offline", [("rita", "it_admin")])
    for aid in ("", "forged"):
        with pytest.raises(CardError) as err:
            lb.promote("printer-offline", aid)
        assert err.value.code == "approval_needed"
    assert lb.find("hr", FP) is None
    lb.promote("printer-offline", "good")
    assert asked[0].startswith("printer-offline@1:") and lb.find("hr", FP).dept == "global"
    with pytest.raises(CardError):
        lb.promote("printer-offline", "good")                                          # already global
    lb.add(body(id="draft-one", fingerprint=fingerprint({"symptom": "slow"})))
    with pytest.raises(CardError):
        lb.promote("draft-one", "good")                                                # a draft cannot be promoted


def test_the_departments_own_card_wins_over_a_global_one():
    lb = lib(approved=lambda a, w: True)
    lb.add(body(id="g1", version=3))
    lb.activate("it", "g1", [("rita", "it_admin")])
    lb.promote("g1", "x")
    lb.add(body(id="local", dept="hr"))
    lb.activate("hr", "local", [("rita", "it_admin")])
    assert lb.find("hr", FP).id == "local" and lb.find("it", FP).id == "g1"


def test_stats_flags_and_no_rate_below_the_sample_size():
    lb = lib()
    lb.add(body())
    lb.activate("it", "printer-offline", [("rita", "it_admin")])
    for ok in (True, True, True, True):
        lb.record("it", "printer-offline", ok)
    assert lb.stats("it", "printer-offline")["success_rate"] is None                    # four uses are not enough to show a rate
    lb.record("it", "printer-offline", False)
    assert lb.stats("it", "printer-offline")["success_rate"] == 0.8
    for _ in range(3):
        lb.record("it", "printer-offline", False)
    assert "several times in a row" in lb.stats("it", "printer-offline")["flag"]
    lb.add(body(id="old", review_due="2026-12-01", fingerprint=fingerprint({"symptom": "x1"})))
    lb.activate("it", "old", [("rita", "it_admin")])
    assert "due date passed" in lb.stats("it", "old")["flag"] and lb.due_for_review("it", "old")
