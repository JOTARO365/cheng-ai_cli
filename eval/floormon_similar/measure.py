"""T-110 measurement on SYNTHETIC cases and phrasings written by the builder.  Counts, for questions of one problem worded in different ways: the right case first,
the right case somewhere in the top 3, nothing found, a wrong case first, and any case of ANOTHER department shown (must be 0).   python -m eval.floormon_similar.measure"""
from __future__ import annotations

import json

from floormon.similar import SimilarCases

CASES = [
    (1, "it", "เครื่องพิมพ์ไม่ออก คิวพิมพ์ค้าง", "รีสตาร์ท Print Spooler แล้วล้างคิว"), (2, "it", "ไวไฟต่อไม่ติด สัญญาณหาย", "ลืมเครือข่ายแล้วต่อใหม่"),
    (3, "it", "ลืมรหัสผ่านเข้าเครื่อง", "รีเซ็ตรหัสผ่านผ่านผู้ดูแล"), (4, "it", "สแกนเนอร์ไม่ทำงาน ไม่เจอเครื่องสแกน", "ติดตั้งไดรเวอร์สแกนเนอร์ใหม่"),
    (5, "it", "คอมพิวเตอร์เปิดไม่ติด ไฟไม่ขึ้น", "เช็คสายไฟและปุ่มเปิดเครื่อง"), (6, "accounting", "ปริ้นใบแจ้งหนี้ไม่ออก เครื่องพิมพ์บัญชี", "เปลี่ยนเครื่องพิมพ์ปลายทางในโปรแกรมบัญชี"),
    (7, "accounting", "โปรแกรมบัญชีเปิดไม่ได้ ขึ้น error license", "ต่ออายุ license กับผู้ขาย"), (8, "hr", "พิมพ์สัญญาจ้างไม่ออก", "ใช้เครื่องพิมพ์ HR-PRN"),
]
QUESTIONS = [  # (department asking, text, expected ticket or None)
    ("it", "เครื่องปริ้นใช้ไม่ได้ สั่งพิมพ์ไม่ออก", 1), ("it", "printer not printing, the queue is stuck", 1), ("it", "ปริ้นเตอร์ไม่ทำงาน คิวพิมพ์ค้างอยู่", 1), ("it", "สั่งปริ้นแล้วไม่มีอะไรออกมา คิวค้าง", 1),
    ("it", "wi-fi ต่อไม่ติด สัญญาณหาย", 2), ("it", "ต่อไวไฟไม่ได้ สัญญาณไม่มา", 2), ("it", "ลืมพาสเวิร์ดเข้าเครื่อง", 3), ("it", "forgot password cannot login to the computer", 3),
    ("it", "scanner ไม่ทำงาน ไม่เจอเครื่องสแกน", 4), ("it", "คอมเปิดไม่ติด ไฟไม่ขึ้นเลย", 5), ("it", "laptop ไม่ติด ไฟไม่ขึ้น", 5),
    ("accounting", "ปริ้นใบแจ้งหนี้ไม่ได้", 6), ("accounting", "โปรแกรมบัญชีเปิดไม่ได้ license หมดอายุ", 7),
    ("sales", "ปริ้นใบเสนอราคาไม่ออก เครื่องพิมพ์ค้าง", None), ("sales", "ลืมรหัสผ่าน", None),
    ("it", "ปริ้น", None), ("it", "ใช้งานไม่ได้ ช่วยด้วย", None), ("it", "เครื่องที่ห้องประชุมมีปัญหา", None), ("it", "เมาส์ใช้ไม่ได้", None),
]


def run() -> dict:
    book = SimilarCases()
    owner = {}
    for tid, dept, title, res in CASES:
        book.add(ticket_id=tid, dept=dept, title=title, resolution=res, reviewed=True)
        owner[tid] = dept
    first = top3 = nothing = wrong_first = leaked = expected_n = silent_ok = noise = 0
    detail = []
    for dept, text, want in QUESTIONS:
        got = book.find(dept, text)
        leaked += sum(1 for g in got if owner[g["ticket_id"]] != dept)
        if want is None:
            silent_ok += not got; noise += bool(got)
            if got: detail.append((dept, text, [g["ticket_id"] for g in got]))
            continue
        expected_n += 1
        ids = [g["ticket_id"] for g in got]
        first += bool(ids) and ids[0] == want
        top3 += want in ids
        nothing += not ids
        wrong_first += bool(ids) and ids[0] != want
        if not ids or ids[0] != want: detail.append((dept, text, ids))
    return {"questions_with_an_answer": expected_n, "right_first": first, "right_in_top3": top3, "found_nothing": nothing, "wrong_first": wrong_first,
            "questions_that_should_find_nothing": len(QUESTIONS) - expected_n, "found_nothing_correctly": silent_ok, "found_something_wrongly": noise,
            "other_departments_shown": leaked, "misses": detail,
            "scope": "synthetic: 8 cases and 19 questions written by the builder; says nothing about real tickets"}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=1))
