"""T-78: departments with their own settings, documents and handles; nothing reaches across; handoff only through the control plane.
Level 1 isolation (code and files): these tests do not claim isolation at the level of the operating system."""
from __future__ import annotations

import os
import sqlite3

import pytest

from floormon.departments.core import ControlPlane, DeptError, Departments, HandoffError, load_departments, parse_departments
from floormon.departments.rag import NOT_FOUND, RagError, RagIndex

BASE = [
    {"id": "it", "name": "IT", "data_class": "internal", "tools": ["runbook.read"], "accepts_handoff_from": ["accounting"]},
    {"id": "accounting", "name": "Accounting", "data_class": "confidential", "tools": ["excel.read"], "llm_policy": {"provider": "local"}, "accepts_handoff_from": ["it"]},
    {"id": "sales", "name": "Sales", "data_class": "internal", "tools": []},
]


def config(**kw):
    return parse_departments(BASE, **kw)


# ── the file of departments ─────────────────────────────────────────────────

def test_defaults_level_2_confidential_closes_the_tunnel_and_others_leave_it_open():
    c = config()
    assert c.get("it").isolation == 2 and c.get("it").tunnel == "allowed"
    assert c.get("accounting").tunnel == "denied" and c.get("accounting").llm == "local"
    explicit = parse_departments([{"id": "hr", "data_class": "confidential", "llm_policy": {"provider": "local"}, "channels": {"tunnel": "allowed"}}])
    assert explicit.get("hr").tunnel == "allowed"                          # a person said so


@pytest.mark.parametrize("change", [
    {"isolation": 1, "data_class": "confidential"},                       # level 1 is not for confidential data
    {"data_class": "confidential", "tools": ["shell"]},
    {"data_class": "confidential", "tools": ["web_search"]},
    {"data_class": "confidential", "llm_policy": {"provider": "cloud"}}, {"data_class": "confidential"}, {"data_class": "confidential", "llm_policy": {"provider": "any"}},
    {"isolation": 3}, {"isolation": True}, {"data_class": "secret"}, {"tools": "all"}, {"tools": ["Bad Tool"]}, {"persona": "x" * 5000},
    {"llm_policy": {"provider": "moon"}}, {"channels": {"tunnel": "maybe"}}, {"accepts_handoff_from": ["nobody"]}, {"accepts_handoff_from": ["x"]}, {"name": ""},
])
def test_a_bad_department_is_refused(change):
    with pytest.raises(DeptError):
        parse_departments([{"id": "x", **change}])


def test_a_department_cannot_accept_from_itself_and_ids_must_be_new_and_plain():
    for rows in ([{"id": "a", "accepts_handoff_from": ["a"]}], [{"id": "a"}, {"id": "a"}], [{"id": "A"}], [{"id": "a b"}], [], "x", [5]):
        with pytest.raises(DeptError):
            parse_departments(rows)


def test_level_1_for_a_confidential_department_is_only_for_development():
    row = [{"id": "hr", "data_class": "confidential", "isolation": 1, "llm_policy": {"provider": "local"}}]
    with pytest.raises(DeptError):
        parse_departments(row)
    assert parse_departments(row, dev_mode=True).get("hr").isolation == 1


def test_the_file_loads_from_yaml(tmp_path):
    (tmp_path / "departments.yaml").write_text("departments:\n  - id: it\n    name: IT\n  - id: sales\n    data_class: internal\n", encoding="utf-8")
    assert sorted(load_departments(tmp_path / "departments.yaml").departments) == ["it", "sales"]
    with pytest.raises(OSError):
        load_departments(tmp_path / "nothing.yaml")                       # departments are never guessed


# ── the handle ──────────────────────────────────────────────────────────────

def test_the_department_comes_from_the_account_and_a_different_one_asked_for_is_refused(tmp_path):
    deps = Departments(config(), tmp_path)
    h = deps.handle_for_user({"username": "mint", "dept": "it"})
    assert h.id == "it" and h.memory_namespace == "dept:it" and h.rag.dept == "it"
    assert deps.handle_for_user({"dept": "it"}, "it").id == "it" and deps.handle_for_user({"dept": "it"}, "").id == "it"
    for chosen in ("accounting", "../accounting", "IT"):
        with pytest.raises(DeptError) as err:
            deps.handle_for_user({"dept": "it"}, chosen)
        assert err.value.args[0] == "not_your_department"
    for user in ({"dept": ""}, {"dept": "moon"}, {}, None, {"dept": ["it"]}):
        with pytest.raises(DeptError):
            deps.handle_for_user(user)


def test_the_tunnel_setting_is_read_from_the_department():
    deps = Departments(config(), ".")
    assert deps.tunnel_allowed("it") and not deps.tunnel_allowed("accounting") and not deps.tunnel_allowed("moon") and not deps.tunnel_allowed(None)


# ── the documents: canaries ─────────────────────────────────────────────────

def fill(tmp_path):
    for dept, canary in (("it", "CANARY-IT-7731"), ("accounting", "CANARY-ACC-2209"), ("sales", "CANARY-SAL-5518")):
        docs = tmp_path / dept / "docs"
        docs.mkdir(parents=True)
        (docs / "notes.md").write_text(f"The {dept} secret word is {canary}.\n\nSecond paragraph about printers and invoices.\n", encoding="utf-8")
    return Departments(config(), tmp_path)


def test_each_department_finds_its_own_canary_and_never_another_s(tmp_path):
    deps = fill(tmp_path)
    canaries = {"it": "CANARY-IT-7731", "accounting": "CANARY-ACC-2209", "sales": "CANARY-SAL-5518"}
    for dept, mine in canaries.items():
        h = deps.handle_for_user({"dept": dept})
        assert h.rag.ingest()["chunks"] == 2
        assert h.rag.answer(mine)["found"] is True
        for other, theirs in canaries.items():
            if other != dept:
                assert h.rag.answer(theirs) == {"found": False, "note": NOT_FOUND, "sources": []}
                assert theirs not in str(h.rag.answer("secret word"))


def test_every_department_has_its_own_index_file_not_a_shared_table(tmp_path):
    deps = fill(tmp_path)
    for dept in ("it", "accounting", "sales"):
        deps.handle_for_user({"dept": dept}).rag.ingest()
    files = {d: tmp_path / d / "index.db" for d in ("it", "accounting", "sales")}
    assert all(f.is_file() for f in files.values()) and len({str(f) for f in files.values()}) == 3
    con = sqlite3.connect(files["it"])
    assert "CANARY-ACC-2209" not in str(con.execute("select text from chunk").fetchall())
    con.close()


def test_an_answer_names_where_it_came_from_and_a_missing_one_says_so(tmp_path):
    h = fill(tmp_path).handle_for_user({"dept": "it"})
    h.rag.ingest()
    hit = h.rag.answer("secret word")
    assert hit["sources"][0]["source"] == "notes.md" and hit["sources"][0]["position"] == 0
    assert h.rag.answer("nothing like this anywhere")["note"] == NOT_FOUND
    for q in (None, 5, "", "ab", '"*(', "a" * 5000):
        assert h.rag.answer(q)["found"] in (True, False)                   # no query breaks the index


def test_a_link_that_leaves_the_folder_and_a_big_or_odd_file_are_not_read(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("CANARY-OUTSIDE-1", encoding="utf-8")
    deps = fill(tmp_path)
    docs = tmp_path / "it" / "docs"
    (docs / "big.txt").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    (docs / "tool.exe").write_bytes(b"MZ")
    try:
        os.symlink(outside, docs / "link.txt")
        linked = True
    except OSError:                                                         # no right to make links on this computer
        linked = False
    h = deps.handle_for_user({"dept": "it"})
    report = h.rag.ingest()
    assert report["skipped"] >= 2 + (1 if linked else 0)
    assert h.rag.answer("CANARY-OUTSIDE-1")["found"] is False


@pytest.mark.parametrize("bad", ["../it", "it/../accounting", "IT", "", "a", None, 5, "it;drop"])
def test_a_department_name_cannot_point_the_index_at_another_folder(tmp_path, bad):
    with pytest.raises(RagError):
        RagIndex(tmp_path, bad)


# ── handoff ─────────────────────────────────────────────────────────────────

def plane(tmp_path):
    deps = fill(tmp_path)
    events = []
    return deps, ControlPlane(config(), audit=lambda e, **f: events.append((e, f))), events


def test_a_request_goes_only_to_a_department_that_accepts_it_and_the_sender_gets_only_what_is_released(tmp_path):
    deps, cp, events = plane(tmp_path)
    it, acc, sales = (deps.handle_for_user({"dept": d}) for d in ("it", "accounting", "sales"))
    hid = cp.submit(it, "accounting", "Is the invoice for the printer paid?", "printer invoice 2026-11", "mint")
    assert cp.queue_for(acc)[0]["payload"] == "printer invoice 2026-11" and cp.queue_for(it) == [] and cp.queue_for(sales) == []
    assert cp.result(it, hid) == {"state": "waiting", "text": ""}
    cp.answer(acc, hid, "Paid last Friday", release=True)
    assert cp.result(it, hid) == {"state": "answered", "text": "Paid last Friday"}
    assert set(cp.result(it, hid)) == {"state", "text"}                    # no context, no search result
    refused = cp.submit(it, "accounting", "x", "y", "mint")
    cp.answer(acc, refused, "the salary of X is ...", release=False)
    assert cp.result(it, refused) == {"state": "not_released", "text": ""}
    assert any(e == "handoff_submitted" for e, _ in events)


def test_nobody_else_can_ask_read_or_answer(tmp_path):
    deps, cp, events = plane(tmp_path)
    it, acc, sales = (deps.handle_for_user({"dept": d}) for d in ("it", "accounting", "sales"))
    with pytest.raises(HandoffError) as err:
        cp.submit(sales, "accounting", "p", "q", "joe")                      # accounting does not accept from sales
    assert err.value.status == 403
    for to in ("it", "moon", None, "../x"):
        with pytest.raises(HandoffError):
            cp.submit(sales, to, "p", "q", "joe")
    hid = cp.submit(it, "accounting", "p", "q", "mint")
    with pytest.raises(HandoffError):
        cp.answer(sales, hid, "I answer for you", True)                      # only the receiver answers
    with pytest.raises(HandoffError):
        cp.result(sales, hid)                                                # only the sender reads the result
    with pytest.raises(HandoffError):
        cp.answer(it, hid, "I answer my own request", True)
    assert any(e == "handoff_refused" for e, _ in events)


def test_what_leaves_is_cut_and_cleaned_of_secrets(tmp_path):
    deps, cp, _ = plane(tmp_path)
    it, acc = deps.handle_for_user({"dept": "it"}), deps.handle_for_user({"dept": "accounting"})
    hid = cp.submit(it, "accounting", "p" * 500, "key AKIAIOSFODNN7EXAMPLE and " + "z" * 2000, "mint")
    item = cp.queue_for(acc)[0]
    assert len(item["purpose"]) <= 120 and len(item["payload"]) <= 500 and "AKIAIOSFODNN7EXAMPLE" not in item["payload"]
    cp.answer(acc, hid, "ok " + "a" * 5000, True)
    assert len(cp.result(it, hid)["text"]) <= 1500
    with pytest.raises(HandoffError):
        cp.submit(it, "accounting", "p", "q", "")


def test_the_queue_of_a_department_is_limited(tmp_path):
    deps, cp, _ = plane(tmp_path)
    it = deps.handle_for_user({"dept": "it"})
    for _ in range(50):
        cp.submit(it, "accounting", "p", "q", "mint")
    with pytest.raises(HandoffError) as err:
        cp.submit(it, "accounting", "p", "q", "mint")
    assert err.value.status == 429
