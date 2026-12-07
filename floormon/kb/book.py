"""Guides written and reviewed by IT, and notes on what fixed closed tickets.

A guide is used (shown to the AI) only after IT reviewed that exact text: any
change makes it a draft again.  Case notes are only ever added; a later note on
the same ticket stands beside the earlier one.  Passwords, addresses, mail
addresses and long numbers are taken out before anything is kept.

Finding what fits a new ticket is plain matching, not understanding.  A guide fits
when the ticket contains one of the keywords IT gave it.  A past case fits when
enough runs of three characters are shared, which works for Thai (written without
spaces) as well as English.  Words found in nearly every report count for nothing.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.kb.starter import STARTERS
from floormon.work import triage

log = logging.getLogger(__name__)

TITLE_MAX, KEYWORDS_MAX, SYMPTOMS_MAX, STEPS_MAX, MESSAGE_MAX = 120, 300, 600, 3000, 1500
RESOLUTION_MAX = 1500
GUIDES_MAX, CASES_MAX = 500, 5000
GUIDES_SENT, CASES_SENT = 2, 2
CASE_FITS = 0.3                  # share of a ticket's three-character runs found in a case
# Said in reports about anything: they do not tell one problem from another.
COMMON = ("ไม่ได้", "ไม่", "ได้", "เปิด", "ช้า", "ค้าง", "เครื่อง", "ไฟล์", "เสีย", "ใช้งาน", "ใช้",
          "ครับ", "ค่ะ", "เลย", "มาก", "ตอน", "อยาก", "ช่วย", "not", "open", "file", "slow",
          "cannot", "can't", "the", "and", "please")
_LATIN = re.compile(r"[a-z0-9][a-z0-9._-]*")

_SECRET = re.compile(r"(?i)(password|passwd|pwd|passcode|pin|token|รหัสผ่าน|พาสเวิร์ด|รหัส)"
                     r"(\s*(?:[:=]|คือ|\bis\b)\s*)(\S+)")


class KnowledgeError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def scrub(value: object, limit: int, *, lines: bool = False) -> str:
    """Printable text without secrets written as "password: …", addresses or long numbers."""
    text = triage.clean(value, limit * 2, lines=lines)
    text = _SECRET.sub(lambda m: m.group(1) + m.group(2) + "[secret]", text)
    return triage.redact(text, limit, lines=lines)


def runs(text: str) -> set[str]:
    squeezed = text.casefold()
    for word in COMMON:
        squeezed = (re.sub(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", " ", squeezed)
                    if word.isascii() else squeezed.replace(word, " "))
    # Thai vowels and tone marks are not "word" characters to \w: keep them by range.
    squeezed = " ".join(re.sub(r"[^\w฀-๿ ]+", " ", squeezed).split())
    return {squeezed[i:i + 3] for i in range(len(squeezed) - 2) if " " not in squeezed[i:i + 3]}


def likeness(asked: set[str], text: str) -> float:
    if not asked:
        return 0.0
    return len(asked & runs(text)) / len(asked)


def keyword_hits(text: str, keywords: str) -> int:
    """How many of the keywords the text contains.  English ones as whole words."""
    asked, found = text.casefold(), 0
    for word in set(re.split(r"[\s,;/]+", keywords.casefold())):
        if len(word) < 3 or word in COMMON:
            continue
        if _LATIN.fullmatch(word):
            found += bool(re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", asked))
        else:
            found += word in asked
    return found


def _now() -> datetime:
    return datetime.now(timezone.utc)


class KnowledgeBook:
    def __init__(self, path: Path | None, *, clock: Callable[[], datetime] = _now) -> None:
        self.path = path                      # None keeps everything in memory
        self._clock = clock
        self._lock = threading.RLock()
        self._data: dict | None = None

    # ── what is kept ────────────────────────────────────────────────────────

    def _book(self) -> dict:
        if self._data is None:
            data: Any = None
            if self.path is not None:
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    data = None
                except (OSError, ValueError) as exc:
                    log.error("knowledge: cannot read %s (%s)", self.path, type(exc).__name__)
                    self._keep_aside()
            if isinstance(data, dict) and isinstance(data.get("guides"), list) \
                    and isinstance(data.get("cases"), list):
                self._data = {"guides": [g for g in data["guides"] if _is_guide(g)],
                              "cases": [c for c in data["cases"] if _is_case(c)],
                              "step_feedback": [f for f in data.get("step_feedback", []) if _is_feedback(f)]}
            else:
                if data is not None:
                    self._keep_aside()
                stamp = self._clock().isoformat()
                self._data = {"cases": [], "step_feedback": [], "guides": [
                    {"id": n, **starter, "status": "draft", "edited_by": "system",
                     "edited_at": stamp, "reviewed_by": "", "reviewed_at": ""}
                    for n, starter in enumerate(STARTERS, 1)]}
        return self._data

    def _keep_aside(self) -> None:
        try:
            os.replace(self.path, self.path.with_name(self.path.name + ".unreadable"))
        except OSError:
            pass

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            staging = self.path.with_name(self.path.name + ".new")
            staging.write_text(json.dumps(self._book(), ensure_ascii=False, indent=1),
                               encoding="utf-8")
            os.replace(staging, self.path)
        except OSError as exc:
            log.error("knowledge: cannot save: %s", type(exc).__name__)
            self._data = None                 # what is shown is what was kept
            raise KnowledgeError("cannot_save", 500) from None

    # ── guides ──────────────────────────────────────────────────────────────

    def _guide(self, number: int) -> dict:
        found = next((g for g in self._book()["guides"]
                      if g["id"] == number and g["status"] != "retired"), None)
        if found is None:
            raise KnowledgeError("not_found", 404)
        return found

    @staticmethod
    def _fields(data: object) -> dict:
        if not isinstance(data, dict):
            raise KnowledgeError("bad_request")
        fields = {}
        for key, limit, lines, required in (
                ("title", TITLE_MAX, False, True), ("keywords", KEYWORDS_MAX, False, False),
                ("symptoms", SYMPTOMS_MAX, True, False), ("steps", STEPS_MAX, True, True),
                ("staff_message", MESSAGE_MAX, True, False)):
            value = data.get(key, "")
            if not isinstance(value, str):
                raise KnowledgeError("bad_request")
            if len(value) > limit:
                raise KnowledgeError("too_long")
            fields[key] = scrub(value, limit, lines=lines)
            if required and not fields[key]:
                raise KnowledgeError(key + "_required")
        return fields

    def save_guide(self, actor: str, data: object, number: int | None = None) -> int:
        """A new guide, or new text for one.  Either way it waits for review."""
        fields = self._fields(data)
        with self._lock:
            guides = self._book()["guides"]
            marks = {"status": "draft", "edited_by": actor,
                     "edited_at": self._clock().isoformat(), "reviewed_by": "", "reviewed_at": ""}
            if number is None:
                if len(guides) >= GUIDES_MAX:
                    raise KnowledgeError("too_many", 409)
                number = max((g["id"] for g in guides), default=0) + 1
                guides.append({"id": number, **fields, **marks})
            else:
                self._guide(number).update({**fields, **marks})
            self._save()
            return number

    def review(self, actor: str, number: int, edited_at: object) -> str:
        """IT read this exact text and says it may be used."""
        with self._lock:
            guide = self._guide(number)
            if edited_at != guide["edited_at"]:
                raise KnowledgeError("changed", 409)
            guide.update(status="reviewed", reviewed_by=actor,
                         reviewed_at=self._clock().isoformat())
            self._save()
            return guide["title"]

    def retire(self, number: int) -> str:
        with self._lock:
            guide = self._guide(number)
            guide["status"] = "retired"
            self._save()
            return guide["title"]

    # ── cases ───────────────────────────────────────────────────────────────

    def add_case(self, actor: str, ticket: dict, resolution: object, guide_id: object) -> int:
        """What fixed a finished ticket."""
        if ticket.get("status") != "done":
            raise KnowledgeError("ticket_not_done", 409)
        if not isinstance(resolution, str) or len(resolution) > RESOLUTION_MAX:
            raise KnowledgeError("too_long" if isinstance(resolution, str) else "bad_request")
        text = scrub(resolution, RESOLUTION_MAX, lines=True)
        if not text:
            raise KnowledgeError("resolution_required")
        with self._lock:
            if guide_id not in (None, 0):
                if type(guide_id) is not int:
                    raise KnowledgeError("bad_request")
                self._guide(guide_id)
            cases = self._book()["cases"]
            if len(cases) >= CASES_MAX:
                raise KnowledgeError("too_many", 409)
            number = max((c["id"] for c in cases), default=0) + 1
            closed, created = ticket.get("closed_at"), ticket.get("created_at")
            cases.append({
                "id": number, "ticket_id": ticket["ticket_id"],
                "title": scrub(ticket.get("title"), 200),
                "device_id": triage.clean(ticket.get("device_id"), 64),
                "priority": ticket.get("priority", ""),
                "minutes": (max(0, round((closed - created).total_seconds() / 60))
                            if closed and created else None),
                "resolution": text, "guide_id": guide_id or 0, "by": actor,
                "status": "draft", "reviewed_by": "",
                "at": self._clock().isoformat()})
            self._save()
            return number

    def add_step_feedback(self, actor: str, *, wo_id: str, case_id: str, guide_id: int, device_id: str,
                          step_id: str, verdict: str, note: object) -> int:
        """A person on site said a step of a guide was wrong or missing.  Only added; it never changes a guide (a change goes through review)."""
        if verdict not in ("wrong", "missing"):
            raise KnowledgeError("bad_request")
        with self._lock:
            rows = self._book().setdefault("step_feedback", [])
            if len(rows) >= CASES_MAX:
                raise KnowledgeError("too_many", 409)
            number = max((f["id"] for f in rows), default=0) + 1
            rows.append({"id": number, "wo_id": triage.clean(wo_id, 64), "case_id": triage.clean(case_id, 64),
                         "guide_id": guide_id if type(guide_id) is int else 0, "device_id": triage.clean(device_id, 64),
                         "step_id": triage.clean(step_id, 16), "verdict": verdict, "note": scrub(note, 200),
                         "by": actor, "at": self._clock().isoformat()})
            self._save()
            return number

    def device_history(self, device_id: str, limit: int = 10) -> dict:
        """Past cases and step feedback of one device, newest first, and the guides those cases used."""
        with self._lock:
            book = self._book()
            cases = [c for c in book["cases"] if c["device_id"] == device_id][-limit:][::-1]
            feedback = [f for f in book.get("step_feedback", []) if f["device_id"] == device_id][-limit:][::-1]
            used = {c["guide_id"] for c in cases if c.get("guide_id")}
            guides = [{"id": g["id"], "title": g["title"]} for g in book["guides"] if g["id"] in used and g["status"] == "reviewed"]
            return {"cases": [{k: c.get(k) for k in ("id", "ticket_id", "title", "minutes", "resolution", "status", "at")} for c in cases],
                    "feedback": [dict(f) for f in feedback], "guides": guides}

    def review_case(self, actor: str, number: int, use: bool) -> str:
        """Let a note go to the AI, or stop it.  Returns the ticket's title.  The note
        itself never changes, so what is reviewed is what was read."""
        with self._lock:
            found = next((c for c in self._book()["cases"] if c["id"] == number), None)
            if found is None:
                raise KnowledgeError("not_found", 404)
            found.update(status="reviewed" if use else "draft", reviewed_by=actor if use else "")
            self._save()
            return found["title"]

    def for_staff(self) -> list[dict]:
        """What staff may read: the title and advice of reviewed guides that have advice."""
        with self._lock:
            rows = [{"id": g["id"], "title": g["title"], "advice": g["staff_message"]}
                    for g in self._book()["guides"]
                    if g["status"] == "reviewed" and g["staff_message"].strip()]
        return sorted(rows, key=lambda g: g["title"])

    def staff_keywords(self) -> dict[int, str]:
        """The search words of the guides staff may read."""
        with self._lock:
            return {g["id"]: g["keywords"] for g in self._book()["guides"] if g["status"] == "reviewed"}

    def reviewed_fix(self, ticket_id: int) -> str:
        """The newest reviewed note on what fixed this ticket, or ""."""
        with self._lock:
            return next((c["resolution"] for c in self._book()["cases"][::-1]
                         if c["ticket_id"] == ticket_id and c.get("status") == "reviewed"), "")

    def noted_tickets(self) -> set[int]:
        with self._lock:
            return {c["ticket_id"] for c in self._book()["cases"]}

    # ── reading ─────────────────────────────────────────────────────────────

    def listed(self, query: str = "") -> dict:
        wanted = query.strip().casefold()[:100]

        def has(row: dict, *keys: str) -> bool:
            return not wanted or any(wanted in str(row.get(k, "")).casefold() for k in keys)

        with self._lock:
            guides = [dict(g) for g in self._book()["guides"] if g["status"] != "retired"
                      and has(g, "title", "keywords", "symptoms", "steps")]
            cases = [dict(c) for c in self._book()["cases"]
                     if has(c, "title", "resolution", "device_id")]
        guides.sort(key=lambda g: (g["status"] != "draft", g["title"]))
        return {"guides": guides, "cases": cases[::-1][:100]}

    def fitting(self, title: str, detail: str = "") -> dict:
        """Reviewed guides and past fixes that look like this problem."""
        said = scrub(title, 200) + " " + scrub(detail, 600)
        asked = runs(said)
        with self._lock:
            book = self._book()
            guides = sorted(
                ((keyword_hits(said, g["keywords"]),
                  likeness(asked, f"{g['title']} {g['symptoms']}"), g["id"], g)
                 for g in book["guides"] if g["status"] == "reviewed"),
                key=lambda found: found[:3], reverse=True)
            best = guides[0][0] if guides else 0
            latest = {c["ticket_id"]: c for c in book["cases"]        # the newest note wins
                      if c.get("status") == "reviewed"}
            cases = sorted(
                ((likeness(asked, f"{c['title']} {c['resolution']}"), c["id"], c)
                 for c in latest.values()), reverse=True)
        return {"guides": [dict(g) for hits, _, _, g in guides[:GUIDES_SENT]
                           if hits and hits * 2 >= best],
                "cases": [dict(c) for score, _, c in cases[:CASES_SENT] if score >= CASE_FITS]}

    def context(self, ticket: dict) -> str:
        """The company's knowledge that goes along with a ticket to the AI, or "".

        Guides and past notes travel apart: a note's problem line is the ticket title a
        staff member typed.  Only what an approver reviewed is here.
        """
        found = self.fitting(ticket.get("title", ""), ticket.get("detail", ""))
        guides = [f"Guide #{g['id']} {scrub(g['title'], TITLE_MAX)}\n" + scrub(g["steps"], 900, lines=True)
                  for g in found["guides"]]
        cases = [f"Past case #{c['id']}\nProblem as reported by staff: {scrub(c['title'], 200)}\n"
                 "Fix noted by IT: " + scrub(c["resolution"], 500, lines=True)
                 for c in found["cases"] if c["ticket_id"] != ticket.get("ticket_id")]
        boxes = [f"<{name}>\n" + "\n\n".join(parts) + f"\n</{name}>"
                 for name, parts in (("company_guides", guides), ("past_cases", cases)) if parts]
        return "\n\n".join(boxes)


def _is_guide(row: object) -> bool:
    return isinstance(row, dict) and type(row.get("id")) is int and all(
        isinstance(row.get(k), str) for k in
        ("title", "keywords", "symptoms", "steps", "staff_message", "status", "edited_at",
         "edited_by", "reviewed_by", "reviewed_at"))


def _is_case(row: object) -> bool:
    return isinstance(row, dict) and type(row.get("id")) is int \
        and type(row.get("ticket_id")) is int and all(
            isinstance(row.get(k), str) for k in ("title", "resolution", "at", "by"))


def _is_feedback(row: object) -> bool:
    return isinstance(row, dict) and type(row.get("id")) is int and row.get("verdict") in ("wrong", "missing") and all(
        isinstance(row.get(k), str) for k in ("wo_id", "case_id", "device_id", "step_id", "note", "by", "at"))
