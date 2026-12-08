"""The message IT gets about a moved device (T-91, text part).  Built from a T-90 event; it holds facts only: what moved, from where to where, the address it
uses against the range it should use, a free address suggested from that range (advice, never applied), and what to do before it is used again.  A sentence is
only written when the event says it is true; when something is not known the message says so.  Names that came from outside are cleaned and shortened and
left as plain text (a screen or an e-mail must escape them itself); nothing here changes the network or the floor plan."""
from __future__ import annotations

import ipaddress

from floormon.devices.registry import IpPlan
from floormon.work.triage import clean

SUGGEST_FROM = 254                                  # how far into a range we look for a free address
LEVEL_OT = ("relocated", "zone_breach", "ip_conflict", "ip_mismatch", "zone_cleared", "lost", "found_unlocated")


def _canon(items: object) -> set[str]:
    """The taken addresses in one spelling ("10.0.3.01" is not an address; it is dropped), whatever collection the caller passed."""
    out: set[str] = set()
    if isinstance(items, (set, frozenset, list, tuple)):
        for x in items:
            try:
                out.add(str(ipaddress.ip_address(str(x).strip())))
            except ValueError:
                continue
    return out


def free_address(plan: IpPlan | None, room: str, taken: object = ()) -> str:
    """The first usable address of the room's range that is neither reserved nor taken.  Advice only; "" means "none suggested", not "none free"."""
    if plan is None or not isinstance(room, str) or not room.strip():
        return ""
    used = _canon(taken)
    for r in plan.ranges:
        if r.room != room or r.net.version != 4:
            continue
        for n, addr in enumerate(r.net.hosts()):
            if n >= SUGGEST_FROM:
                break
            if addr not in r.reserved and str(addr) not in used:
                return str(addr)
    return ""


def _as_list(x: object) -> list:
    return list(x) if isinstance(x, (list, tuple)) else []


def _should(event: dict) -> str:
    return ", ".join(clean(x, 40) for x in _as_list(event.get("should_be"))[:4]) or "?"


def _empty() -> dict:
    return {"subject": "", "lines": [], "level": "info", "advice_ip": ""}


def build_notice(event: dict, *, name: object, kind: object, plan: IpPlan | None, taken: object = None, ot: bool = False) -> dict:
    """{"subject", "lines", "level", "advice_ip"} for one event; unknown event kinds give an empty notice (nothing is invented)."""
    if not isinstance(event, dict):
        return _empty()
    ot = bool(ot or event.get("ot"))
    what = f"{clean(name, 60) or '?'} ({clean(kind, 20) or '?'})"
    k = event.get("kind")
    room, was, ip, old = (clean(event.get(f), 60) for f in ("room", "was", "ip", "old_ip"))
    lines: list[str] = []
    advice = ""
    level = "info"

    def suggest() -> str:
        return "" if ot else free_address(plan, event.get("room", ""), taken)

    if k == "relocated" and event.get("ok"):
        subject = f"ย้ายที่แล้ว: {what}"
        if event.get("range_known", True):
            where = "อยู่ในช่วงของห้องใหม่"
        else:
            where = "ผังยังไม่มีช่วง IP ของห้องนี้ จึงตรวจช่วงไม่ได้"
        lines = [f"จาก {was or '?'} ไปที่ {room}", f"IP {old or '?'} → {ip or '?'} ({where})", "ตรวจและยืนยันว่าการย้ายถูกต้อง (ระบบยังไม่ได้แก้ผังหรือการผูก IP ให้)"]
    elif k == "relocated":
        level = "warning"
        advice = suggest()
        if event.get("ip_unknown"):
            subject = f"ย้ายที่ แต่ตรวจ IP ไม่ได้: {what}"
        elif ip and old and ip == old:
            subject = f"ย้ายที่แต่ IP ยังเป็นของเดิม: {what}"
        else:
            subject = f"ย้ายที่ แต่ IP ไม่อยู่ในช่วงของห้องใหม่: {what}"
        now = f"IP ที่ใช้อยู่ {ip}" if ip and not event.get("ip_unknown") else "ไม่ทราบ IP ที่ใช้อยู่ตอนนี้"
        lines = [f"จาก {was or '?'} ไปที่ {room}", f"IP เดิม {old or '?'}; {now}; ช่วงของห้องใหม่คือ {_should(event)}"]
        if advice:
            lines.append(f"IP ว่างที่แนะนำ (คำแนะนำเท่านั้น ระบบไม่ได้ตั้งให้): {advice}")
        lines.append("ก่อนใช้งาน: ตรวจว่าเครื่องควรอยู่ห้องนี้จริง แล้วตรวจซ้ำ" if ot else "ก่อนใช้งาน: ตรวจว่าเครื่องควรอยู่ห้องนี้จริง, เปลี่ยน IP ให้ถูกช่วงหรือแก้ DHCP แล้วตรวจซ้ำ, อัปเดตผัง")
    elif k == "ip_mismatch":
        level = "warning"
        advice = suggest()
        subject = f"IP ไม่ตรงกับช่วงของห้อง: {what}"
        lines = [f"อยู่ที่ {room} ใช้ IP {ip or '?'} แต่ช่วงของห้องนี้คือ {_should(event)}"]
        if advice:
            lines.append(f"IP ว่างที่แนะนำ (คำแนะนำเท่านั้น): {advice}")
    elif k == "zone_cleared":
        subject = f"โซนกลับมาเชื่อถือได้: {what}"
        lines = [f"อยู่ที่ {room}"]
        if event.get("ok") is False:
            level = "warning"
            advice = suggest()
            lines.append(f"แต่ IP {ip or '?'} ไม่อยู่ในช่วงของห้องนี้ ({_should(event)})")
            if advice:
                lines.append(f"IP ว่างที่แนะนำ (คำแนะนำเท่านั้น): {advice}")
    elif k == "lost":
        level = "critical" if ot else "warning"
        subject = f"อุปกรณ์หายจากเครือข่าย: {what}"
        here = clean(event.get("last_room"), 60) or clean(event.get("expected_room"), 60) or "?"
        last = clean(event.get("last_ip"), 60)
        if event.get("why") == "moving_expired":
            first = f"ที่แจ้งว่าย้ายหมดเวลาแล้วและเครื่องยังไม่กลับมา; ที่เดิม {here}"
            tip = "ถ้ายังย้ายอยู่ ให้แจ้งย้ายใหม่พร้อมเวลาที่ต้องการ"
        else:
            first = f"ที่เดิม {here}; ไม่ตอบหลายรอบ (หายไปหรือย้ายไปที่มองไม่เห็น)"
            tip = "ถ้าตั้งใจย้าย ให้แจ้งย้ายล่วงหน้าครั้งหน้าเพื่อไม่ให้เตือนซ้ำ"
        lines = [first + (f"; IP ล่าสุด {last}" if last else ""), tip]
    elif k == "found_unlocated":
        level = "warning"
        subject = f"อุปกรณ์กลับมาแต่ไม่ทราบห้อง: {what}"
        lines = [f"IP {ip or '?'}", "เลือกห้องที่ถูกต้องหรือสแกน QR ที่ปลั๊ก"]
    elif k == "ip_conflict":
        level = "critical"
        subject = f"IP ซ้ำ: {what}"
        lines = [f"IP {ip or '?'} ถูกใช้โดย MAC อื่น", "ตรวจหาเครื่องที่มาใช้ IP นี้ก่อนที่งานจะหยุด"]
    elif k == "zone_breach":
        level = "critical"
        subject = f"อยู่ในโซนที่ไม่เชื่อถือ: {what}"
        if was and was != room:
            lines = [f"จาก {was} ไปที่ {room}", "ตรวจสอบโดยคน: อาจเป็นการย้ายที่ไม่ได้รับอนุญาต"]
        else:
            lines = [f"อยู่ที่ {room or '?'} ซึ่งเป็นโซนที่ไม่เชื่อถือ (ไม่ได้ย้ายห้อง)", "ตรวจสอบโดยคน"]
    elif k == "resolved":
        subject = f"แก้แล้ว: {what}"
        if event.get("via") == "conflict":
            lines = ["IP ซ้ำหายแล้ว: ไม่มีเครื่องอื่นตอบบน IP นี้"]
        else:
            lines = [f"IP {ip or '?'} อยู่ในช่วงที่ถูกต้อง"]
    elif k == "returned":
        subject = f"กลับมาปกติ: {what}"
        lines = [f"IP {ip or '?'}"]
    else:
        return _empty()
    if ot and k in LEVEL_OT:
        lines.append("เป็นอุปกรณ์ควบคุมการผลิต (OT): ระบบไม่เปลี่ยนค่าใดๆ ให้ ต้องให้คนทำเอง")
        level = "critical"
    return {"subject": subject, "lines": lines, "level": level, "advice_ip": advice}
