"""The message IT gets about a moved device (T-91, text part).  Built from a T-90 event; it holds facts only: what moved, from where to where, the address it
uses against the range it should use, a free address suggested from that range (advice, never applied), and what to do before it is used again.  Names that
came from outside are cleaned and shortened; nothing here changes the network or the floor plan."""
from __future__ import annotations

import ipaddress

from floormon.devices.registry import IpPlan
from floormon.work.triage import clean

SUGGEST_FROM = 200                                  # how far into a range we look for a free address


def free_address(plan: IpPlan | None, room: str, taken: set[str]) -> str:
    """The first usable address of the room's range that is neither reserved nor taken.  Advice only."""
    if plan is None or not isinstance(room, str):
        return ""
    for r in plan.ranges:
        if r.room != room or r.net.version != 4:
            continue
        for n, addr in enumerate(r.net.hosts()):
            if n >= SUGGEST_FROM:
                break
            if addr not in r.reserved and str(addr) not in taken:
                return str(addr)
    return ""


def _as_list(x: object) -> list:
    return list(x) if isinstance(x, (list, tuple)) else []


def build_notice(event: dict, *, name: str, kind: str, plan: IpPlan | None, taken: set[str] | None = None, ot: bool = False) -> dict:
    ot = bool(ot or (isinstance(event, dict) and event.get("ot")))
    """{"subject", "lines", "level", "advice_ip"} for one event; unknown event kinds give an empty notice (nothing is invented)."""
    if not isinstance(event, dict):
        return {"subject": "", "lines": [], "level": "info", "advice_ip": ""}
    what = f"{clean(name, 60)} ({clean(kind, 20)})"
    k = event.get("kind")
    room, was, ip, old = (clean(event.get(f), 60) for f in ("room", "was", "ip", "old_ip"))
    lines: list[str] = []
    advice = ""
    level = "info"
    if k == "relocated" and event.get("ok"):
        subject = f"ย้ายที่แล้ว: {what}"
        lines = [f"จาก {was or '?'} ไปที่ {room}", f"IP {old or '?'} → {ip} (อยู่ในช่วงของห้องใหม่)", "ข้อมูลเฉยๆ: ผังและ binding จะอัปเดต ไม่ต้องทำอะไรเพิ่มนอกจากยืนยันว่าย้ายถูกต้อง"]
    elif k == "relocated":
        level = "warning"
        advice = "" if (ot or event.get("ot")) else free_address(plan, event.get("room", ""), taken or set())
        should = ", ".join(clean(x, 40) for x in _as_list(event.get("should_be"))[:4]) or "?"
        subject = f"ย้ายที่แต่ IP ยังเป็นของเดิม: {what}"
        lines = [f"จาก {was or '?'} ไปที่ {room}", f"IP ที่ใช้อยู่ {ip} แต่ช่วงของห้องใหม่คือ {should}"]
        if advice:
            lines.append(f"IP ว่างที่แนะนำ (คำแนะนำเท่านั้น ระบบไม่ได้ตั้งให้): {advice}")
        lines.append("ก่อนใช้งาน: ตรวจว่าเครื่องควรอยู่ห้องนี้จริง, เปลี่ยน IP ให้ถูกช่วง แล้วตรวจซ้ำ")
    elif k == "ip_mismatch":
        level = "warning"
        advice = "" if (ot or event.get("ot")) else free_address(plan, event.get("room", ""), taken or set())
        should = ", ".join(clean(x, 40) for x in _as_list(event.get("should_be"))[:4]) or "?"
        subject = f"IP ไม่ตรงกับช่วงของห้อง: {what}"
        lines = [f"อยู่ที่ {room} ใช้ IP {ip} แต่ช่วงของห้องนี้คือ {should}"] + ([f"IP ว่างที่แนะนำ (คำแนะนำเท่านั้น): {advice}"] if advice else [])
    elif k == "zone_cleared":
        subject = f"โซนกลับมาเชื่อถือได้: {what}"
        lines = [f"อยู่ที่ {room}"]
        if event.get("ok") is False:
            level = "warning"
            advice = "" if (ot or event.get("ot")) else free_address(plan, event.get("room", ""), taken or set())
            should = ", ".join(clean(x, 40) for x in _as_list(event.get("should_be"))[:4]) or "?"
            lines.append(f"แต่ IP {ip} ไม่อยู่ในช่วงของห้องนี้ ({should})")
            if advice:
                lines.append(f"IP ว่างที่แนะนำ (คำแนะนำเท่านั้น): {advice}")
    elif k == "lost":
        level = "critical" if ot else "warning"
        subject = f"อุปกรณ์หายจากเครือข่าย: {what}"
        lines = [f"ที่เดิม {was or room or '?'}; ไม่ตอบหลายรอบและไม่เห็น MAC", "ถ้าตั้งใจย้าย ให้กด 'ย้าย' ล่วงหน้าครั้งหน้าเพื่อไม่ให้เตือนซ้ำ"]
    elif k == "found_unlocated":
        level = "warning"
        subject = f"อุปกรณ์กลับมาแต่ไม่ทราบห้อง: {what}"
        lines = [f"IP {ip}", "เลือกห้องที่ถูกต้องหรือสแกน QR ที่ปลั๊ก"]
    elif k == "ip_conflict":
        level = "critical"
        subject = f"IP ซ้ำ: {what}"
        lines = [f"IP {ip} ถูกใช้โดย MAC อื่น", "ตรวจหาเครื่องที่มาใช้ IP นี้ก่อนที่งานจะหยุด"]
    elif k == "zone_breach":
        level = "critical"
        subject = f"ย้ายเข้าโซนที่ไม่เชื่อถือ: {what}"
        lines = [f"จาก {was or '?'} ไปที่ {room}", "ตรวจสอบโดยคน: อาจเป็นการย้ายที่ไม่ได้รับอนุญาต"]
    elif k == "resolved":
        subject = f"แก้แล้ว: {what}"
        lines = [f"IP {ip} อยู่ในช่วงที่ถูกต้อง"]
    elif k == "returned":
        subject = f"กลับมาปกติ: {what}"
        lines = [f"IP {ip}"]
    else:
        return {"subject": "", "lines": [], "level": "info", "advice_ip": ""}
    if ot and k in ("relocated", "zone_breach", "ip_conflict", "ip_mismatch", "zone_cleared"):
        lines.append("เป็นอุปกรณ์ควบคุมการผลิต (OT): ระบบไม่เปลี่ยนค่าใดๆ ให้ ต้องให้คนทำเอง")
        level = "critical"
    return {"subject": subject, "lines": lines, "level": level, "advice_ip": advice}
