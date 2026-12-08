"""T-110: the same problem in other words finds the same past case; other departments' cases stay hidden unless shared; nothing is invented when there is too little."""
from __future__ import annotations

import pytest

from floormon.similar import SimilarCases, canon

WORDS = ["เครื่องปริ้นใช้ไม่ได้", "พิมพ์ไม่ออก", "ปริ้นไม่ได้", "printer not printing", "ปริ้นเตอร์ไม่ทำงาน คิวค้าง"]


def book():
    b = SimilarCases()
    assert b.add(ticket_id=1, dept="it", title="เครื่องพิมพ์ไม่ออก คิวพิมพ์ค้าง", resolution="รีสตาร์ท Print Spooler แล้วล้างคิว", reviewed=True)
    assert b.add(ticket_id=2, dept="it", title="ไวไฟต่อไม่ติด", resolution="ลืมเครือข่ายแล้วต่อใหม่", reviewed=True)
    assert b.add(ticket_id=3, dept="accounting", title="ปริ้นใบแจ้งหนี้ไม่ออก", resolution="เปลี่ยนเครื่องพิมพ์ปลายทางเป็น PRN-ACC ในโปรแกรมบัญชี", reviewed=True)
    return b


def test_the_synonyms_make_one_spelling_per_meaning():
    assert canon("ปริ้นไม่ได้").split()[0] == canon("printer not printing").split()[0] == "พิมพ์"
    assert "wifi" not in canon("wi-fi") and "ไวไฟ" in canon("wi-fi")


@pytest.mark.parametrize("title", WORDS)
def test_other_words_for_the_same_problem_find_the_same_case(title):
    got = book().find("it", title, "สั่งพิมพ์ไม่ได้")
    assert got and got[0]["ticket_id"] == 1 and all(g["ticket_id"] != 3 for g in got)


def test_another_departments_case_is_not_shown_unless_a_person_shared_it():
    b = book()
    assert all(g["ticket_id"] != 3 for g in b.find("sales", "ปริ้นใบแจ้งหนี้ไม่ออก", "เครื่องพิมพ์"))
    b.add(ticket_id=3, dept="accounting", title="ปริ้นใบแจ้งหนี้ไม่ออก", resolution="เปลี่ยนเครื่องพิมพ์ปลายทาง", reviewed=True, shared=True)
    assert any(g["ticket_id"] == 3 and not g["own_department"] for g in b.find("sales", "ปริ้นใบแจ้งหนี้ไม่ออก", "เครื่องพิมพ์"))


def test_a_case_nobody_reviewed_is_not_kept_and_a_new_note_replaces_the_old():
    b = SimilarCases()
    assert not b.add(ticket_id=9, dept="it", title="เครื่องพิมพ์เสีย", resolution="ยังไม่แน่ใจ", reviewed=False)
    b.add(ticket_id=9, dept="it", title="เครื่องพิมพ์ไม่ออก", resolution="วิธีเก่า รีสตาร์ท Print Spooler", reviewed=True)
    b.add(ticket_id=9, dept="it", title="เครื่องพิมพ์ไม่ออก", resolution="วิธีใหม่ เปลี่ยนไดรเวอร์เครื่องพิมพ์", reviewed=True)
    got = b.find("it", "เครื่องพิมพ์ไม่ออก")
    assert len(got) == 1 and "ใหม่" in got[0]["resolution"]


@pytest.mark.parametrize("title,detail", [("ใช้งานไม่ได้", "ช่วยด้วยด่วนมาก"), ("", ""), ("ปริ้น", ""), (None, None), ("x" * 50000, "")])
def test_too_little_or_odd_text_finds_nothing_instead_of_something_wrong(title, detail):
    assert book().find("it", title, detail) == []


def test_the_source_ticket_is_always_in_the_result_and_the_text_is_cleaned():
    b = SimilarCases()
    b.add(ticket_id=5, dept="it", title="เครื่องพิมพ์ไม่ออก", resolution="ติดต่อ somying@company.example เรื่อง 192.168.1.23 แล้วรีสตาร์ทสปูลเลอร์", reviewed=True)
    got = b.find("it", "เครื่องพิมพ์ไม่ออก")
    assert got[0]["ticket_id"] == 5 and "somying@" not in got[0]["resolution"] and "192.168.1.23" not in got[0]["resolution"]


def test_the_limit_is_capped_and_bad_limits_do_not_crash():
    b = SimilarCases()
    for i in range(20):
        b.add(ticket_id=100 + i, dept="it", title=f"เครื่องพิมพ์ไม่ออก รุ่น {i}", resolution="รีสตาร์ท Print Spooler", reviewed=True)
    assert len(b.find("it", "เครื่องพิมพ์ไม่ออก", limit=999)) == 5 and len(b.find("it", "เครื่องพิมพ์ไม่ออก", limit=0)) == 1


def test_the_synthetic_measurement_never_shows_another_department_or_invents_an_answer():
    from eval.floormon_similar.measure import run
    r = run()
    assert r["other_departments_shown"] == 0 and r["found_something_wrongly"] == 0          # the rates of right answers are in MEASUREMENTS.md, not asserted here


@pytest.mark.parametrize("flag", ["false", "no", "0", 1, "yes", None, [], "True"])
def test_only_a_real_true_counts_as_reviewed_or_shared(flag):                             # found by task-checker: a string "false" was true
    b = SimilarCases()
    assert not b.add(ticket_id=1, dept="hr", title="เครื่องพิมพ์ไม่ออก", resolution="รีสตาร์ท Print Spooler", reviewed=flag)
    assert b.add(ticket_id=2, dept="hr", title="เครื่องพิมพ์ไม่ออก", resolution="รีสตาร์ท Print Spooler", reviewed=True, shared=flag)
    assert b.find("sales", "เครื่องพิมพ์ไม่ออก") == []


@pytest.mark.parametrize("limit", ["abc", None, -5, 2.5, [], True])
def test_a_bad_limit_does_not_crash(limit):
    assert isinstance(book().find("it", "เครื่องพิมพ์ไม่ออก", limit=limit), list)


def test_a_full_book_still_lets_a_ticket_replace_its_own_case(monkeypatch):
    import floormon.similar as sim
    monkeypatch.setattr(sim, "CASES_MAX", 2)
    b = SimilarCases()
    assert b.add(ticket_id=1, dept="it", title="เครื่องพิมพ์ไม่ออก", resolution="วิธีเก่า", reviewed=True)
    assert b.add(ticket_id=2, dept="it", title="ไวไฟต่อไม่ติด", resolution="วิธีเก่า", reviewed=True)
    assert not b.add(ticket_id=3, dept="it", title="สแกนเนอร์ไม่ทำงาน", resolution="วิธีใหม่", reviewed=True)
    assert b.add(ticket_id=1, dept="it", title="เครื่องพิมพ์ไม่ออก", resolution="วิธีใหม่ล่าสุด", reviewed=True)
    assert "ล่าสุด" in b.find("it", "เครื่องพิมพ์ไม่ออก")[0]["resolution"]
