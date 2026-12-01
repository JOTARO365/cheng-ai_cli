"""Sort what a staff member typed, by rules, before they report it.

    "urgent"   security or danger: say what to do now, and report
    "it"       only IT can do it (accounts, rights, hardware, lost data, buying)
    "known"    IT has announced this fault: no need to report it again
    "advice"   a reviewed guide may help; reporting stays one button away
    "report"   nothing to add: send it to IT

No AI is asked, so nothing typed can talk its way into another class: the words
are only looked for.  Rules miss things; every answer keeps the report button,
and nothing is ever refused or done on the person's behalf.
"""
from __future__ import annotations

import re
from typing import Any

from floormon.kb.book import keyword_hits, likeness, runs

TEXT_MAX = 600
KNOWN_FITS = 0.35              # share of what was typed that the announcement also says
ADVICE_SHOWN = 2
NEWS_SHOWN = 2

# Each group: (class, topic, pattern).  The first that matches decides; security
# and danger are listed first.
_RULES: tuple[tuple[str, str, str], ...] = (
    ("urgent", "fire", r"ไหม้|ควัน|ประกายไฟ|ไฟช็อต|ไฟดูด|น้ำเข้าปลั๊ก|\bsmoke\b|\bburn(?:ing|t)?\b|\bspark"),
    ("urgent", "attack", r"เรียกค่าไถ่|แรนซัม|ransom|ถูกแฮ[กค]|โดนแฮ[กค]|\bhack|กดลิงก์|คลิกลิงก์|ลิงก์แปลก|อีเมลแปลก|"
                         r"กรอกรหัส|เมาส์ขยับเอง|ส่งข้อความแปลก|ให้โทรหา|phish|virus|ไวรัส"),
    ("urgent", "lost", r"(?:โน้ตบุ๊ก|แล็ปท็อป|มือถือ|laptop|phone)[^\n]{0,30}(?:หาย|ถูกขโมย|lost|stolen)|โดนขโมย"),
    ("it", "account", r"รหัสผ่าน|พาสเวิร์ด|password|บัญชี(?:ถูก)?ล็อก|ล็อกอินไม่ได้|เข้าระบบไม่ได้|สร้างบัญชี|ปิดบัญชี|\botp\b"),
    ("it", "rights", r"ขอสิทธิ์|สิทธิ์เข้า|สิทธิ์ผู้ดูแล|access (?:right|request)|permission"),
    ("it", "data", r"ลบ[^\n]{0,30}(?:ไฟล์|โฟลเดอร์|ข้อมูล)|(?:ไฟล์|โฟลเดอร์|ข้อมูล)[^\n]{0,30}(?:(?<!เสีย)หาย|ถูกลบ)|"
                   r"กู้(?:ไฟล์|ข้อมูล)|ข้อมูลสำคัญ|deleted (?:a )?(?:file|folder)"),
    ("it", "hardware", r"จอแตก|ทำตก|หกใส่|น้ำหก|กาแฟหก|เปิดไม่ติด|เสียงแกรก|พัง|ชำรุด|\bUPS\b|\bbroken\b|spilled"),
    ("it", "buying", r"ขอติดตั้ง|ขอเบิก|ขอซื้อ|ขอ(?:จอ|เครื่อง|เมาส์|คีย์บอร์ด|แป้น)|ลิขสิทธิ์|ขอย้ายโต๊ะ|"
                     r"\b(?:install|licen[cs]e|purchase)\b"),
)
_COMPILED = tuple((kind, topic, re.compile(pattern, re.IGNORECASE)) for kind, topic, pattern in _RULES)


def sort(text: object, news: list[dict], guides: list[dict], keywords: dict[int, str]) -> dict:
    """*news*: what is announced now; *guides*: [{"id", "title", "advice"}] that staff
    may read; *keywords*: each guide's search words."""
    said = text.strip()[:TEXT_MAX] if isinstance(text, str) else ""
    found: dict[str, Any] = {"kind": "report", "topic": "", "news": [], "advice": []}
    if len(said) < 3:
        return found
    for kind, topic, pattern in _COMPILED:
        if pattern.search(said):
            return {**found, "kind": kind, "topic": topic}
    asked = runs(said)
    close = sorted(((likeness(asked, n["text"]), n["id"], n) for n in news if n["level"] == "problem"),
                   reverse=True)
    known = [n for score, _, n in close if score >= KNOWN_FITS][:NEWS_SHOWN]
    if known:
        return {**found, "kind": "known", "news": known}
    ranked = sorted(((keyword_hits(said, keywords.get(g["id"], "")), -g["id"], g) for g in guides),
                    reverse=True, key=lambda row: row[:2])
    best = ranked[0][0] if ranked else 0
    advice = [g for hits, _, g in ranked[:ADVICE_SHOWN] if hits and hits * 2 >= best]
    return {**found, "kind": "advice", "advice": advice} if advice else found
