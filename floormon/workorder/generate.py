from __future__ import annotations

import re
import secrets
from typing import Any, Callable

from floormon.work import triage
from floormon.workorder.impact import impact
from floormon.workorder.schema import STEPS_MAX, TEXT_MAX, WorkOrderError, validate

# A step is SAFE only when the WHOLE step is one looking / asking / noting action: it starts with such a verb (as a whole word) and has no second action joined to it
# (no comma, "then", "and", "แล้ว", "และ" ...) and no word of the risky list, also when its letters are spread out ("u n p l u g").  Everything else is risky, and an
# unreviewed risky step is locked until an expert confirms it.  An allow-list, because a list of bad words always misses one more way to say "switch it off".
SAFE_START = re.compile(r"(?i)^\W*(check|look|inspect|verify|note|write down|photograph|take a (photo|picture)|read|ask|observe|count|confirm|see if|find out|listen|"
                        r"ตรวจ|ดู|ถ่าย|จด|สังเกต|สอบถาม|ถาม|ยืนยัน|นับ|อ่าน|เช็ค|เช็ก|บันทึก)(?![A-Za-z]|แล|ดู)")
JOINED = re.compile(r"(?i)[,;:+&/>]|\b(then|and|after|before|also|while|next|or|if)\b|แล้ว|และ|จากนั้น|ต่อไป|ก่อน|หลังจาก|พร้อม|หรือ|->")
# English: a word starting with one of these stems (so "unplugging", "rebooted", "deletes" are caught) or equal to one of the short words.  Thai: the word anywhere in the step.
STEMS = ("unplug", "disconnect", "poweroff", "powerdown", "halt", "dismantl", "shred", "zero", "drop", "truncat", "chmod", "sudo", "nuke", "smash", "hammer", "unseat", "repartition", "wiggl", "jiggl", "shak", "reboot", "restart", "reset", "format", "wip", "delet", "eras", "flash", "replac", "remov", "pull", "kill", "swap", "install", "press", "push", "hold",
         "toggl", "flip", "tighten", "loosen", "turn", "twist", "plug", "insert", "reseat", "move", "drain", "execut", "click", "enter", "open", "clos", "clean", "repair", "updat", "upgrad",
         "disabl", "enabl", "yank", "unscrew", "kick", "disassembl", "stop", "taskkill", "cycl", "switch", "shut", "unplug", "detach", "attach", "connect", "tap", "slide", "lift")
EXACT = frozenset({"by", "via", "using", "use", "rm", "off", "set", "run", "cut", "fix", "type", "net", "sc", "del", "kill", "tap", "hit", "poke", "reconnect"})
THAI_ACTION = ("รื้อ", "แกะ", "ทุบ", "ทำลาย", "ติดตั้ง", "เพาเวอร์", "เคลียร์", "ลงใหม่", "ขยับ", "ถอด", "ตัดไฟ", "ปิด", "ดับ", "รีเซ็ต", "รีบูต", "รีสตาร์ท", "ลบ", "ฟอร์แมต", "เปลี่ยน", "ย้าย", "ดึง", "เสียบ", "กด", "หมุน", "ขัน", "คลาย", "เปิด", "ซ่อม", "แก้", "อัป", "ตั้งค่า",
               "ล้าง", "สั่ง", "เอาออก", "ปลด", "หยุด", "โดย", "ด้วย", "ผ่าน", "ต่อ", "ยก", "งัด", "เคาะ", "เขย่า")
THAI_ACTION = tuple(__import__("unicodedata").normalize("NFKC", t) for t in THAI_ACTION)       # sara am splits in two under NFKC: compare in the same form



def _is_safe(text: str) -> bool:
    import unicodedata
    plain = unicodedata.normalize("NFKC", text)
    # every sentence (split at . ! ? and line breaks) must itself begin like looking/asking/noting: "Check the cable. Smash it" is not one safe step
    sentences = [part for part in re.split(r"[.!?\n\r;]+\s*|(?<=[a-z])\.(?=[A-Z])", plain) if part.strip(" \t-")]
    if not sentences or not all(SAFE_START.match(part) for part in sentences) or JOINED.search(plain):
        return False
    low = plain.casefold()
    words = re.findall(r"[a-z]+", low)
    squeezed = "".join(ch for ch in low if ch.isalnum())                        # letters spread out ("u n p l u g") are put back together
    spread = re.search(r"(?:\b[a-z]\b[\s.\-_]*){4,}", low) is not None           # only when the letters really are spread out, so "information" does not lock a step
    if re.search(r"power\W{0,3}(it\W+)?(off|down|cycle)|factory\W?default", low) or any(w in EXACT or w.startswith(STEMS) for w in words) or any(t in low for t in THAI_ACTION):
        return False
    return not (spread and any(w in squeezed for w in ("unplug", "reboot", "shutdown", "poweroff", "powercycle", "switchoff", "delete", "wipe", "format", "reset", "restart")))


PRIORITY = {"low": "low", "normal": "normal", "high": "high", "urgent": "urgent"}


def from_guide(row: dict) -> dict:
    """A playbook from a guide of the knowledge book: its number, title and steps, and whether IT reviewed that exact text."""
    return {"id": f"guide-{row.get('id', row.get('number', ''))}", "title": row.get("title", ""), "steps": row.get("steps", ""), "reviewed": row.get("status") == "reviewed"}


def _clean(text: object, limit: int = TEXT_MAX) -> str:
    out = triage.clean(text, limit)
    scrubbed = triage._scrub(out)
    return scrubbed if scrubbed == out else triage.clean(scrubbed, limit)


def _steps_from(lines: list[str], *, reviewed: bool) -> list[dict]:
    out = []
    for n, line in enumerate(lines[:STEPS_MAX], 1):
        text = _clean(re.sub(r"^\s*(?:\d+[.)]|[-*•])\s*", "", line))
        if not text:
            continue
        risky = not _is_safe(text)
        step = {"step_id": f"s{len(out) + 1}", "text": text, "why": "From the reviewed guide" if reviewed else "Drafted by a model: check it before you do it",
                "est_min": 5, "photo_required": False, "stop_if": "", "risky": risky}
        if risky and not reviewed:
            step["locked"] = True                                  # an expert has to confirm this one first
        out.append(step)
    return out


def generate(case: dict, floor: dict, *, playbook: dict | None = None, drafter: Callable[[str], list[str]] | None = None,
             new_id: Callable[[], str] = lambda: secrets.token_hex(6)) -> dict:
    """*case*: {id, title, detail, priority, device_id}.  The steps come from the playbook or the drafter; the words of the case are shown as
    context and never turned into steps."""
    device_id = case.get("device_id") if isinstance(case.get("device_id"), str) else ""
    dev = next((d for d in floor.get("devices", []) if d.get("id") == device_id), None)
    if dev is None:
        raise WorkOrderError("unknown_device")
    cut = impact(floor.get("links", []), device_id)
    if playbook is not None:
        reviewed = bool(playbook.get("reviewed"))
        lines = str(playbook.get("steps", "")).splitlines()
        source = {"playbook_id": str(playbook.get("id", ""))[:64], "reviewed": reviewed, "model_drafted": False}
    elif drafter is not None:
        box = triage.ticket_text({"title": case.get("title", ""), "priority": case.get("priority", "normal"), "device_id": device_id, "detail": case.get("detail", "")})
        lines, reviewed = [str(x) for x in drafter(box)][:STEPS_MAX], False
        source = {"playbook_id": "", "reviewed": False, "model_drafted": True}
    else:
        raise WorkOrderError("no_steps_source")
    steps = _steps_from(lines, reviewed=reviewed)
    if not steps:
        raise WorkOrderError("no_steps")
    probe = dev.get("probe") or {}
    wo = {
        "wo_id": "wo-" + new_id(), "case_id": str(case.get("id", ""))[:64], "status": "open", "assignee_ref": "",
        "priority": PRIORITY.get(case.get("priority"), "normal"), "summary": _clean(case.get("title", ""), 120),
        "location": {"level": dev.get("level", ""), "room_id": str(dev.get("room", "")), "device_ids": [device_id], "route": {}},
        "prep": {"tools": ["Laptop", "Spare patch cable"], "spares": [], "access": [], "notify": ([f"Tell the people of {len(cut)} device(s) before switching off"] if cut else []),
                 "window": "", "impact": (f"Switching off {device_id} cuts: " + ", ".join(cut)) if cut else f"Switching off {device_id} cuts nothing else on the map"},
        "safety": ["Do not switch anything off before you have read the impact line"] + (["This work order was drafted by a model: locked steps need an expert"] if source["model_drafted"] or not reviewed else []),
        "diagnosis": [{"step_id": "d1", "check": f"Is {device_id} powered and linked?", "branches": [{"if": "yes", "goto": "s1"}, {"if": "no", "goto": "s1"}]}],
        "fix_steps": steps, "verify": {"probe": {"device_id": device_id, "type": str(probe.get("type", "ping"))[:20]}, "expect": "OK"},
        "source": source, "report": {"photos": [], "notes": "", "step_feedback": []},
    }
    return validate(wo)
