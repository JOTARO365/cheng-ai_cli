"""T-108 measurement on phrasings WRITTEN BY THE BUILDER (not real tickets).  Counts: right fields, left unsure (fine), and WRONG fields (the bad outcome).
Phrasings include some the word lists were not written for, to show where it fails.  python -m eval.floormon_classify.measure"""
from __future__ import annotations

import json

from floormon.work.classify import classify

CASES = [  # (text, expected fields or None when a person should have to choose)
    ("เครื่องปริ้นใช้ไม่ได้", {"device_kind": "printer", "symptom": "not_working"}), ("ปริ้นเตอร์เสีย", {"device_kind": "printer", "symptom": "not_working"}),
    ("printer jammed and offline", {"device_kind": "printer", "symptom": "not_working"}), ("เครื่องพิมพ์ชั้น 2 ไม่ออกเลย", {"device_kind": "printer", "symptom": "not_working"}),
    ("สั่งปริ้นแล้วไม่มีอะไรออกมา", {"device_kind": "printer", "symptom": "not_working"}), ("ปริ้นช้ามาก", {"device_kind": "printer", "symptom": "slow"}),
    ("wifi หลุดบ่อย", {"device_kind": "network", "symptom": "not_working"}), ("เน็ตช้า", {"device_kind": "network", "symptom": "slow"}),
    ("ต่อไวไฟไม่ติด", {"device_kind": "network", "symptom": "not_working"}), ("internet is slow today", {"device_kind": "network", "symptom": "slow"}),
    ("ลืมรหัสผ่านเข้าเครื่อง", {"device_kind": "account", "symptom": "login_failed"}), ("login ไม่ได้", {"device_kind": "account", "symptom": "not_working"}),
    ("บัญชีผู้ใช้ถูกล็อก", {"device_kind": "account", "symptom": "login_failed"}), ("คอมค้างบ่อย", {"device_kind": "computer", "symptom": "not_working"}),
    ("laptop is slow", {"device_kind": "computer", "symptom": "slow"}), ("สแกนเนอร์ไม่ทำงาน", {"device_kind": "scanner", "symptom": "not_working"}),
    # words the lists were not written for
    ("ปริ้นเตอร์มีเสียงดังผิดปกติ", None), ("อยากให้ช่วยดูเครื่องหน่อย", None), ("ปริ้นสแกนไม่ได้ทั้งคู่", None), ("ขอหมึกเพิ่ม", None), ("เครื่องที่ห้องประชุมมีปัญหา", None),
    ("ถ่ายเอกสารไม่ได้", None), ("จอไม่ขึ้นภาพ", None), ("mouse ใช้ไม่ได้", None),
]


def run() -> dict:
    right = unsure = wrong = 0
    detail = []
    for text, expect in CASES:
        got = classify(text)["fields"]
        if expect is None:
            ok = got == {} or len(got) < 2
            right += ok; wrong += not ok
            if not ok: detail.append((text, got))
        elif got == expect:
            right += 1
        elif len(got) < 2 and all(expect.get(k) == v for k, v in got.items()):
            unsure += 1
        else:
            wrong += 1; detail.append((text, got))
    return {"cases": len(CASES), "right": right, "left_for_a_person": unsure, "wrong": wrong, "wrong_detail": detail,
            "scope": "builder-written phrasings, 16 expected + 8 the lists were not written for; says nothing about real tickets"}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=1))
