"""Ticket words → the structured fields the skill library looks up by (T-108).

Plain code, no model.  Words of two different kinds of device in one ticket (a printer AND the wifi) are never settled by counting: they are "unsure".  Only values from a closed list can come out, so whatever a person writes (an instruction, a sentence) never becomes a field value.
When the words fit two different kinds of device, or no symptom at all, the answer is "unsure" and the fields that could not be settled are left empty: a
person picks them.  The kind of device can also come from the device a ticket is linked to, which beats the words.

Known limits: matching is by listed words, so a new way of saying it is "none" until someone adds it; a negation ("printer is fine now") is not understood;
the Thai word lists were written by the builder, not taken from real tickets."""
from __future__ import annotations

import re
from typing import Callable

TEXT_MAX = 1500
KINDS: dict[str, tuple[str, ...]] = {
    "printer": ("printer", "print", "ปริ้น", "ปริ้นท์", "พิมพ์", "เครื่องพิมพ์", "สแปล", "spooler", "toner", "หมึก"),
    "scanner": ("scanner", "scan", "สแกน", "สแกนเนอร์"),
    "network": ("wifi", "wi-fi", "ไวไฟ", "เน็ต", "อินเทอร์เน็ต", "internet", "network", "เครือข่าย", "สัญญาณ", "lan", "switch", "สวิตช์"),
    "computer": ("computer", "pc", "laptop", "notebook", "คอมพิวเตอร์", "คอม", "โน้ตบุ๊ก", "แล็ปท็อป", "เครื่องค้าง"),
    "account": ("password", "รหัสผ่าน", "ลืมรหัส", "login", "ล็อกอิน", "เข้าสู่ระบบ", "บัญชีผู้ใช้", "account", "locked", "ถูกล็อก"),
}
SYMPTOMS: dict[str, tuple[str, ...]] = {
    "not_working": ("ไม่ได้", "ไม่ออก", "ไม่ทำงาน", "ใช้ไม่ได้", "ใช้งานไม่ได้", "ไม่ติด", "ไม่มา", "เสีย", "ดับ", "not working", "not printing", "doesn't work", "does not work",
                    "cannot", "can't", "cant", "offline", "failed", "ไม่ขึ้น", "ไม่เจอ", "หลุด", "ไม่ได้เลย", "ค้าง"),
    "slow": ("ช้า", "หน่วง", "slow", "lag", "laggy"),
    "login_failed": ("ลืมรหัส", "ล็อกอินไม่ได้", "เข้าสู่ระบบไม่ได้", "รหัสผ่านผิด", "locked", "ถูกล็อก", "wrong password", "forgot password"),
}
_LATIN = re.compile(r"[a-z0-9'\-]+")


def _norm(text: object) -> str:
    return " ".join(str(text or "")[:TEXT_MAX].casefold().split())


def _hits(text: str, words: tuple[str, ...]) -> int:
    found = 0
    for word in words:
        if word.isascii() and " " not in word and len(word) <= 4:
            found += bool(re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text))     # short Latin words only as whole words ("pc", "lan", "lag")
        elif word == "เสีย":
            found += bool(re.search("เสีย(?!ง)", text))                                           # "เสียง" (a noise) is not "broken"
        else:
            found += word in text
    return found


def classify(title: object, detail: object = "", *, device_id: object = None, kind_of: Callable[[str], str | None] | None = None) -> dict:
    """{"fields": {...}, "confidence": "sure"|"unsure"|"none", "why": [...]}.  Fields not settled are missing, never guessed."""
    text = _norm(f"{title} {detail}")
    fields: dict[str, str] = {}
    why: list[str] = []
    linked = None
    if device_id and kind_of is not None:
        try:
            linked = kind_of(str(device_id))
        except Exception:  # noqa: BLE001 - a lookup that fails is the same as no device
            linked = None
    if not isinstance(linked, str):
        linked = None                                                # a list, a number: not a kind
    if linked in KINDS:
        fields["device_kind"] = linked
        why.append("kind_from_device")
    else:
        best = [k for k, w in KINDS.items() if _hits(text, w)]       # every kind the words touch: two kinds is two problems, whatever the counts

        if len(best) == 1:
            fields["device_kind"] = best[0]
        elif best:
            why.append("kind_ambiguous:" + "/".join(sorted(best)))
        else:
            why.append("kind_unknown")
    symptom_scores = {k: _hits(text, w) for k, w in SYMPTOMS.items()}
    top = max(symptom_scores.values(), default=0)
    best = [k for k, n in symptom_scores.items() if n and n == top]
    if "login_failed" in best and fields.get("device_kind") != "account":
        best.remove("login_failed")                                  # a login problem is only meant for an account
    if len(best) == 1:
        fields["symptom"] = best[0]
    elif best:
        why.append("symptom_ambiguous:" + "/".join(sorted(best)))
    else:
        why.append("symptom_unknown")
    confidence = "sure" if {"device_kind", "symptom"} <= set(fields) else ("unsure" if fields else "none")
    return {"fields": fields, "confidence": confidence, "why": why}
