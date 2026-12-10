"""Telling IT about tickets and approvals: e-mail and the team chat.

Both are optional.  A notice holds numbers, names and a ticket's subject, never
its details or a report.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

log = logging.getLogger(__name__)

WATCH_SEC = 60.0
_TASKS: set = set()              # asyncio keeps tasks only weakly

_TEXT = {
    "th": {
        "sla_due_soon": ("ตั๋ว {ticket} ใกล้ครบกำหนด ({priority})", "{title} · ครบ {due} · ผู้รับผิดชอบ: {assignee}"),
        "sla_overdue": ("ตั๋ว {ticket} เกินกำหนด ({priority})", "{title} · ครบกำหนด {due} · ผู้รับผิดชอบ: {assignee}"),
        "approval_requested": ("ขออนุมัติ ใบงาน {wo}", "{by} ขอทำขั้น {step} กับ {device} · ดูที่หน้ารออนุมัติ"),
        "approval_self": ("อนุมัติคำขอของตัวเอง ใบงาน {wo}", "{by} อนุมัติขั้น {step} กับ {device} ด้วยตัวเอง (ไม่มีผู้อนุมัติคนอื่น)"),
        "ticket_reported": ("พนักงานแจ้งปัญหา ตั๋ว {ticket} ({priority})", "{title} · แจ้งโดย {by}"),
        "job_requested": ("ขออนุมัติสั่งงานเครื่อง ตั๋ว {ticket}", "{by} ขอ{runbook} บน {computer} · ดูที่หน้ารออนุมัติ"),
        "job_self": ("อนุมัติคำขอของตัวเอง ตั๋ว {ticket}", "{by} อนุมัติ{runbook} บน {computer} ด้วยตัวเอง (ไม่มีผู้อนุมัติคนอื่น)"),
        "job_failed": ("สั่งงานเครื่องไม่สำเร็จ ตั๋ว {ticket}", "{runbook} บน {computer} · ดูผลที่ตั๋ว"),
        "ip_plan": ("IP ไม่ตรงแผน: {device}", "{ip} · {codes} {range}"),
        "ip_plan_many": ("IP ไม่ตรงแผน {count} เรื่อง", "ดูรายการที่หน้าแผน IP"),
        "address_shared": ("IP ชนกัน: {device}", "ที่ {ip} มีสองเครื่องตอบ ({expected} และ {found})"),
        "address_changed": ("เครื่องที่ {ip} ไม่ใช่ตัวเดิม: {device}", "เดิม {expected} ตอนนี้ {found}"),
        "address_other_device": ("IP ของ {device} มีเครื่องอื่นในผังใช้อยู่", "{ip} ตอบด้วย {found}"),
        "address_moved": ("{device} ย้ายไป IP อื่น", "จาก {ip} ไป {found_ip}"),
        "watch_bad": ("ต้องดูแล: {item}", "{codes}"),
        "watch_soon": ("ใกล้ถึงกำหนด: {item}", "{codes}"),
        "wo_escalated": ("ช่างเรียกคนช่วย ใบงาน {wo}", "{by} · อุปกรณ์ {device}"),
        "move_returned": ("เครื่องที่ย้ายกลับมาแล้ว: {device}", "ย้ายไป {room} · IP {ip} · ตรวจ IP และแก้ผัง"),
        "move_missing": ("ยังไม่กลับมาหลังการย้าย: {device}", "ย้ายไป {room} และเลยเวลาที่คาดไว้"),
        "device_event": ("{title}", "{detail}"),
        "digest": ("สรุปงาน IT {date}", "แจ้งใหม่ {opened} · ปิด {closed} · ค้าง {open} (เกินกำหนด {overdue}) · เหตุการณ์ใหม่ {incidents} · รูปแบบที่เกิดซ้ำ {signals}"),
        "digest_quiet": ("สรุปงาน IT {date}", "วันนี้ไม่มีเคสใหม่ · ค้าง {open} (เกินกำหนด {overdue}) · รูปแบบที่เกิดซ้ำ {signals}"),
        "codes": {"backup_late": "ไม่มีไฟล์สำรองใหม่ตามกำหนด", "backup_none": "ไม่พบไฟล์สำรอง", "backup_empty": "ไฟล์สำรองล่าสุดว่างเปล่า", "backup_small": "ไฟล์สำรองล่าสุดเล็กผิดปกติ", "restore_due": "ถึงกำหนดทดสอบกู้คืน", "folder_unreachable": "เปิดโฟลเดอร์ไม่ได้", "share_not_local": "แชร์นี้ไม่ได้อยู่ในวง LAN จึงไม่เปิด", "cert_soon": "ใบรับรองใกล้หมดอายุ", "cert_expired": "ใบรับรองหมดอายุแล้ว", "unreachable": "ต่อไม่ได้", "port_closed": "พอร์ตไม่รับการเชื่อมต่อ", "dns_no_answer": "แปลงชื่อไม่ได้", "dns_unexpected": "ชื่อชี้ไปคนละที่อยู่", "date_soon": "ใกล้ถึงวันหมดอายุ", "date_passed": "เลยวันหมดอายุแล้ว", "no_reply_in_time": "ไม่ตอบในเวลา", "wrong_range": "อยู่ผิดช่วง ควรอยู่ใน", "wrong_kind": "ใช้ช่วงของเครื่องประเภทอื่น", "wrong_dept": "ใช้ช่วงของแผนกอื่น", "wrong_room": "ใช้ช่วงของห้องอื่น", "outside": "อยู่นอกวงที่กำหนด", "reserved_used": "ใช้ IP ที่สงวนไว้", "duplicate": "IP เดียวกันถูกบันทึกไว้สองเครื่อง"},
        "runbooks": {"win_check_basics": "ตรวจสภาพเครื่อง", "win_flush_dns": "ล้างแคช DNS",
                     "win_restart_spooler": "รีสตาร์ตบริการพิมพ์", "win_clear_print_queue": "ล้างคิวพิมพ์",
                     "win_restart_computer": "รีสตาร์ตเครื่อง"},
        "exec_report": ("รายงานผู้บริหาร {date}", "สถานะรวม: {overall} · ต้องดู {attention} เรื่อง ({days} วัน) · เปิดดูที่หน้ารายงาน"),
        "report_states": {"ok": "ปกติ", "warn": "ควรดู", "bad": "ต้องแก้", "unknown": "ไม่ทราบ"},
        "nobody": "ยังไม่มี",
        "steps": {"restart": "รีสตาร์ตอุปกรณ์"},
    },
    "en": {
        "sla_due_soon": ("Ticket {ticket} is due soon ({priority})", "{title} · due {due} · assignee: {assignee}"),
        "sla_overdue": ("Ticket {ticket} is overdue ({priority})", "{title} · was due {due} · assignee: {assignee}"),
        "approval_requested": ("Approval wanted, work order {wo}", "{by} asks to {step} on {device} · see the Approvals page"),
        "approval_self": ("Own request approved, work order {wo}", "{by} approved their own {step} on {device} (no other approver)"),
        "ticket_reported": ("Problem reported, ticket {ticket} ({priority})", "{title} · reported by {by}"),
        "job_requested": ("Computer work wants approval, ticket {ticket}", "{by} asks to {runbook} on {computer} · see the Approvals page"),
        "job_self": ("Own request approved, ticket {ticket}", "{by} approved their own request to {runbook} on {computer} (no other approver)"),
        "job_failed": ("Computer work failed, ticket {ticket}", "{runbook} on {computer} · see the ticket"),
        "ip_plan": ("Address does not fit the plan: {device}", "{ip} · {codes} {range}"),
        "ip_plan_many": ("{count} addresses do not fit the plan", "see the list on the IP plan page"),
        "address_shared": ("Address conflict: {device}", "two machines answer at {ip} ({expected} and {found})"),
        "address_changed": ("Different hardware at {ip}: {device}", "was {expected}, now {found}"),
        "address_other_device": ("Another listed device uses the address of {device}", "{found} answers at {ip}"),
        "address_moved": ("{device} moved to another address", "from {ip} to {found_ip}"),
        "watch_bad": ("Needs attention: {item}", "{codes}"),
        "watch_soon": ("Coming up: {item}", "{codes}"),
        "wo_escalated": ("Help wanted, work order {wo}", "{by} · device {device}"),
        "move_returned": ("A moved device is back: {device}", "moved to {room} · address {ip} · check it and update the floor plan"),
        "move_missing": ("Not back after a move: {device}", "moving to {room}, past the expected time"),
        "device_event": ("{title}", "{detail}"),             # the text is written by the relocation checker (Thai)
        "digest": ("IT summary {date}", "new {opened} · closed {closed} · waiting {open} (overdue {overdue}) · new incidents {incidents} · repeated patterns {signals}"),
        "digest_quiet": ("IT summary {date}", "no new case today · waiting {open} (overdue {overdue}) · repeated patterns {signals}"),
        "codes": {"backup_late": "no new backup in time", "backup_none": "no backup file found", "backup_empty": "the newest backup is empty", "backup_small": "the newest backup is unusually small", "restore_due": "a restore test is due", "folder_unreachable": "the folder cannot be opened", "share_not_local": "the share is not on the local network and is not opened", "cert_soon": "the certificate runs out soon", "cert_expired": "the certificate has expired", "unreachable": "cannot connect", "port_closed": "the port does not accept connections", "dns_no_answer": "the name does not resolve", "dns_unexpected": "the name points somewhere else", "date_soon": "the date is near", "date_passed": "the date has passed", "no_reply_in_time": "no reply in time", "wrong_range": "in the wrong range, belongs in", "wrong_kind": "in a range for another type", "wrong_dept": "in another department's range", "wrong_room": "in another room's range", "outside": "outside the planned networks", "reserved_used": "uses a reserved address", "duplicate": "the same address is written on two devices"},
        "runbooks": {"win_check_basics": "check the computer", "win_flush_dns": "clear the DNS cache",
                     "win_restart_spooler": "restart the print service", "win_clear_print_queue": "clear the print queue",
                     "win_restart_computer": "restart the computer"},
        "exec_report": ("Executive report {date}", "overall: {overall} · {attention} item(s) to look at ({days} days) · see the Report page"),
        "report_states": {"ok": "OK", "warn": "look at", "bad": "fix", "unknown": "unknown"},
        "nobody": "nobody yet",
        "steps": {"restart": "restart the device"},
    },
}


def _clean(value: Any, limit: int = 200) -> str:
    return "".join(c if c.isprintable() else " " for c in str(value or "")).strip()[:limit]


def render(kind: str, params: dict, language: str = "th") -> tuple[str, str]:
    """(subject, one line of detail) of a notice."""
    text = _TEXT.get(language, _TEXT["th"])
    if kind not in text or kind in ("nobody", "steps", "runbooks", "codes", "report_states"):
        return _clean(kind) or "?", ""
    values = {key: _clean(value) for key, value in params.items()}
    if "ticket" in params:
        values["ticket"] = f"TKT-{int(params['ticket']):04d}"
    if "wo" in params:
        values["wo"] = f"WO-{int(params['wo']):04d}"
    if kind == "exec_report":
        values["overall"] = text["report_states"].get(str(params.get("overall")), values.get("overall", ""))
    if "step" in values:
        values["step"] = text["steps"].get(values["step"], values["step"])
    if "codes" in values:
        values["codes"] = ", ".join(text["codes"].get(c, c) for c in values["codes"].split(",") if c)
    if "runbook" in values:
        values["runbook"] = text["runbooks"].get(values["runbook"], values["runbook"])
    if "assignee" in values:
        values["assignee"] = values["assignee"] or text["nobody"]
    if values.get("due"):
        try:
            values["due"] = datetime.fromisoformat(values["due"]).astimezone().strftime("%d/%m %H:%M")
        except ValueError:
            pass
    if not values.get("device"):
        values["device"] = "-"
    subject, body = text[kind]
    try:
        return subject.format(**values), body.format(**values)
    except KeyError:
        return _clean(kind), ""


async def deliver(state: Any, kind: str, params: dict) -> int:
    """Hand a notice to every channel that is set up.  Returns how many took it."""
    taken = 0
    mailer = getattr(state, "mailer", None)
    if mailer is not None:
        try:
            taken += bool(await asyncio.to_thread(mailer.notice, kind, params))
        except Exception:  # noqa: BLE001 - e.g. the database is unreachable
            log.exception("notice: e-mail could not be queued")
    bot = getattr(state, "irc_bot", None)
    if bot is not None:
        subject, body = render(kind, params, getattr(mailer, "language", "th") or "th")
        try:
            await bot.post_notice(f"[{subject}] {body}")
            taken += 1
        except Exception:  # noqa: BLE001 - chat trouble must not fail a request
            log.exception("notice: chat message failed")
    return taken


def send(state: Any, kind: str, params: dict) -> None:
    """Deliver in the background, so a slow channel never delays the person."""
    task = asyncio.get_running_loop().create_task(deliver(state, kind, params))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def has_channel(state: Any) -> bool:
    mailer = getattr(state, "mailer", None)
    return getattr(state, "irc_bot", None) is not None or bool(
        mailer is not None and mailer.status()["configured"])


async def check_once(service: Any, state: Any) -> int:
    """Send the SLA warnings that are due.  Nothing is marked while nobody can be told."""
    if not await asyncio.to_thread(has_channel, state):
        return 0
    due = await asyncio.to_thread(service.sla_due)
    for kind, params in due:
        await deliver(state, kind, params)
    return len(due)


async def watch_sla(service: Any, state: Any) -> None:
    failing = False
    while True:
        await asyncio.sleep(WATCH_SEC)
        try:
            await check_once(service, state)
            failing = False
        except Exception:  # noqa: BLE001 - keep watching
            if not failing:
                log.exception("notice: SLA check failed; will keep trying")
            failing = True
