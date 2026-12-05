"""The report as a page, a spreadsheet and a short message.

The page is one self-contained HTML file (no scripts, no outside pictures or fonts) that prints well, so
"save as PDF" is the way to get a PDF.  Everything that came from data is escaped.  The spreadsheet guards
against formulas: a cell that starts with = + - @ is written with a leading quote.
"""
from __future__ import annotations

import csv
import io
from html import escape
from typing import Any

SECTIONS = ("health", "work", "risk", "cost")
TEXT = {
    "th": {
        "title": "รายงานสำหรับผู้บริหาร", "overall": "ภาพรวม", "days": "ช่วง {days} วัน", "made": "จัดทำ",
        "state": {"ok": "ปกติ", "warn": "ควรดู", "bad": "ต้องแก้", "unknown": "ไม่ทราบ"},
        "section": {"health": "สุขภาพของระบบ", "work": "งาน IT", "risk": "ความเสี่ยง", "cost": "ต้นทุน (ประมาณการ)"},
        "key": {
            "health": "สุขภาพ", "health_overall": "สุขภาพโดยรวม", "check_disk": "พื้นที่ดิสก์", "check_memory": "หน่วยความจำ",
            "check_database": "ฐานข้อมูล", "check_jobs": "งานเบื้องหลัง", "check_switches": "สวิตช์ปิดระบบ", "check_backup": "การสำรอง",
            "work": "งาน IT", "tickets_open": "ตั๋วที่ค้าง", "tickets_overdue": "ตั๋วเกินกำหนด", "incidents_open": "เหตุการณ์ที่เปิดอยู่",
            "period_opened": "ตั๋วที่เปิดในช่วงนี้", "period_closed": "ตั๋วที่ปิดในช่วงนี้", "sla_met_share": "สัดส่วนที่ทันกำหนด",
            "period_incidents": "เหตุการณ์ในช่วงนี้", "repeated_patterns": "รูปแบบที่เกิดซ้ำ",
            "changes": "การเปลี่ยนแปลง", "change_failure_rate": "อัตราการเปลี่ยนที่ล้ม/ถอย", "emergency_changes": "การเปลี่ยนฉุกเฉิน",
            "problems": "ปัญหา", "known_errors_unconfirmed": "known error ที่สาเหตุยังไม่ยืนยัน", "problems_reopened": "ปัญหาที่เปิดใหม่",
            "inventory": "ทะเบียนอุปกรณ์", "unplanned_config_changes": "การเปลี่ยนคอนฟิกที่ไม่มีคำขอรองรับ (7 วัน)",
            "config_drift": "ค่าที่เบี่ยงจาก baseline", "software_flags": "ซอฟต์แวร์ที่ผิดนโยบาย", "past_end_of_life": "อุปกรณ์เลยอายุใช้งาน",
            "devices_reporting": "อุปกรณ์ที่มีรายงาน", "backup": "การสำรองข้อมูล", "replacement_forecast": "งบเปลี่ยนอุปกรณ์ที่ใกล้หมดอายุ",
        },
        "unknown_note": "ยังไม่มีข้อมูลหรืออ่านไม่ได้ ไม่ได้แปลว่าปกติ",
        "estimate": "ประมาณการจากราคาต่อเครื่องที่เจ้าของกรอกไว้ ไม่ใช่ราคาจริง", "no_unit": "ยังไม่ได้กรอกราคาต่อเครื่อง",
        "devices": "{n} เครื่อง", "of": "จาก {n}",
    },
    "en": {
        "title": "Executive report", "overall": "Overall", "days": "last {days} days", "made": "Made",
        "state": {"ok": "OK", "warn": "Look at", "bad": "Fix", "unknown": "Unknown"},
        "section": {"health": "System health", "work": "IT work", "risk": "Risk", "cost": "Cost (estimate)"},
        "key": {
            "health": "Health", "health_overall": "Overall health", "check_disk": "Disk space", "check_memory": "Memory",
            "check_database": "Database", "check_jobs": "Background jobs", "check_switches": "Kill switches", "check_backup": "Backups",
            "work": "IT work", "tickets_open": "Open tickets", "tickets_overdue": "Overdue tickets", "incidents_open": "Open incidents",
            "period_opened": "Tickets opened in the period", "period_closed": "Tickets closed in the period", "sla_met_share": "Share closed on time",
            "period_incidents": "Incidents in the period", "repeated_patterns": "Repeated patterns",
            "changes": "Changes", "change_failure_rate": "Changes that failed or were rolled back", "emergency_changes": "Emergency changes",
            "problems": "Problems", "known_errors_unconfirmed": "Known errors with an unconfirmed cause", "problems_reopened": "Problems opened again",
            "inventory": "Inventory", "unplanned_config_changes": "Configuration changes no change request covers (7 days)",
            "config_drift": "Settings off the baseline", "software_flags": "Software against the policy", "past_end_of_life": "Devices past end of life",
            "devices_reporting": "Devices that have reported", "backup": "Backups", "replacement_forecast": "Replacement of devices reaching end of life",
        },
        "unknown_note": "No data or it could not be read; this does not mean fine",
        "estimate": "An estimate from the unit costs the owner entered, not real prices", "no_unit": "No unit costs entered yet",
        "devices": "{n} device(s)", "of": "of {n}",
    },
}


def _words(lang: str) -> dict:
    return TEXT.get(lang, TEXT["th"])


def label(words: dict, key: str) -> str:
    if key.startswith("check_disk:"):                       # one line per drive: "Disk space C:\\"
        return f"{words['key']['check_disk']} {key[len('check_disk:'):]}"
    return words["key"].get(key, key)


def shown(line: dict, words: dict) -> str:
    """The value of a line as a short piece of text."""
    value, detail = line["value"], line["detail"]
    if line["state"] == "unknown" and value is None:
        return words["unknown_note"] if line["key"] in ("health", "work", "changes", "problems", "inventory") else "-"
    if line["key"] == "replacement_forecast":
        if value is None:
            return f"{words['devices'].format(n=detail.get('devices', 0))} · {words['no_unit']}"
        return f"{value:,} {detail.get('currency', '')}".strip() + f" · {words['devices'].format(n=detail.get('devices', 0))}"
    if line["key"] in ("change_failure_rate", "sla_met_share") and isinstance(value, float):
        return f"{round(value * 100)}%"
    if line["key"] == "devices_reporting":
        return f"{value} {words['of'].format(n=detail.get('of', 0))}"
    return "-" if value is None else str(value)


def to_text(report: dict, lang: str = "th") -> str:
    words = _words(lang)
    out = [f"{words['title']} · {words['days'].format(days=report['days'])} · {words['overall']}: {words['state'][report['overall']]}"]
    for name in SECTIONS:
        bad = [line for line in report["sections"][name] if line["state"] in ("bad", "warn")]
        for line in bad:
            out.append(f"- {words['state'][line['state']]}: {label(words, line['key'])} = {shown(line, words)}")
    return "\n".join(out)


def to_csv(report: dict, lang: str = "th") -> str:
    words = _words(lang)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["section", "item", "state", "value"])
    for name in SECTIONS:
        for line in report["sections"][name]:
            writer.writerow([_cell(words["section"][name]), _cell(label(words, line["key"])), line["state"], _cell(shown(line, words))])
    return buffer.getvalue()


def _cell(value: Any) -> str:
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


_STYLE = """
body{font:15px/1.5 system-ui,"Segoe UI","Noto Sans Thai",sans-serif;margin:32px auto;max-width:860px;color:#1b2430;padding:0 16px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 8px;border-bottom:1px solid #d5dbe3;padding-bottom:4px}
.meta{color:#5b6675;margin-bottom:16px}table{border-collapse:collapse;width:100%}td{padding:6px 8px;border-bottom:1px solid #eef1f5;vertical-align:top}
td.v{text-align:right;white-space:nowrap}.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:8px}
.ok .dot{background:#2e8b57}.warn .dot{background:#d08a00}.bad .dot{background:#c0392b}.unknown .dot{background:#8b95a3}
.tag{font-size:12px;color:#5b6675}.note{color:#5b6675;font-size:13px;margin-top:6px}
@media print{body{margin:0}h2{break-after:avoid}tr{break-inside:avoid}}
"""


def to_html(report: dict, lang: str = "th") -> str:
    words = _words(lang)
    rows = []
    for name in SECTIONS:
        rows.append(f"<h2>{escape(words['section'][name])}</h2><table>")
        for line in report["sections"][name]:
            state = line["state"] if line["state"] in ("ok", "warn", "bad", "unknown") else "unknown"
            rows.append(f'<tr class="{state}"><td><span class="dot"></span>{escape(label(words, line["key"]))}'
                        f' <span class="tag">{escape(words["state"][state])}</span></td><td class="v">{escape(shown(line, words))}</td></tr>')
        rows.append("</table>")
        if name == "cost":
            rows.append(f'<p class="note">{escape(words["estimate"])}</p>')
    lang_attr = "th" if lang not in TEXT else lang
    return (f'<!doctype html><html lang="{lang_attr}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{escape(words["title"])} · VISSANIX</title><style>{_STYLE}</style></head><body>'
            f'<h1>{escape(words["title"])}</h1><div class="meta">VISSANIX · {escape(words["days"].format(days=report["days"]))} · '
            f'{escape(words["made"])} {escape(report["at"])} · {escape(words["overall"])}: <strong>{escape(words["state"][report["overall"]])}</strong></div>'
            + "".join(rows) + "</body></html>")
