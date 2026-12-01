"""What the AI may approve by itself, in levels the owner sets.

    0  nothing (the start, and what a damaged settings file means)
    1  answer the staff member with the advice of a reviewed guide
    2  + read the state of the reporter's computer
    3  + flush its DNS cache, restart its print spooler

Everything else always waits for a person.  The ticket is written by anyone on
the staff, so what it leads to is bounded here, not by the AI:
  * only a ticket a staff member reported, still open and untouched, under a day old;
  * the message sent is a guide a person reviewed, never the AI's own words;
  * work only on the one computer IT assigned to that staff member, only a
    runbook whose text is the one that was there when the owner set the level;
  * once per ticket, a few per computer and per day.
Each use is written down before it happens; if that cannot be saved, nothing is
done.  Lowering the level also stops work not yet collected by a computer.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from floormon.remote import catalogue
from floormon.work import triage
from floormon.work.rules import WorkError

log = logging.getLogger(__name__)

ACTOR = "auto:ai"              # a colon cannot be part of a user name
LEVEL_OF = {"reply": 1, "win_check_basics": 2, "win_flush_dns": 3, "win_restart_spooler": 3}
LEVELS = (0, 1, 2, 3)
TICKET_AGE = timedelta(hours=24)
PER_COMPUTER_DAY = 3
PER_DAY = 20
LOOKS_PER_HOUR = 10
KEPT = 500

REPLY_END = "\n\n(ตอบอัตโนมัติจากคู่มือที่ฝ่าย IT ทบทวนแล้ว ถ้ายังไม่หาย รอฝ่าย IT ติดต่อกลับ)"
WORK_MESSAGE = {
    "win_check_basics": "ระบบกำลังตรวจสถานะคอมพิวเตอร์ของคุณ (อ่านอย่างเดียว) ฝ่าย IT จะดูผลต่อ",
    "win_flush_dns": "ระบบกำลังล้างแคช DNS ในคอมพิวเตอร์ของคุณ ไม่ต้องปิดงาน ถ้ายังไม่หาย รอฝ่าย IT ติดต่อกลับ",
    "win_restart_spooler": "ระบบกำลังรีสตาร์ตบริการพิมพ์ในคอมพิวเตอร์ของคุณ การพิมพ์จะหยุดชั่วครู่ "
                           "ถ้ายังพิมพ์ไม่ออก รอฝ่าย IT ติดต่อกลับ",
}


def _fresh_state() -> dict:
    return {"level": 0, "auto_look": False, "computers": {}, "shas": {}, "changed_by": "",
            "changed_at": "", "used": [], "looked": [], "last_problem": ""}


class AutoApproval:
    def __init__(self, path: Path | None, work: Any, *,
                 is_staff: Callable[[str], bool],
                 remote: Callable[[], Any] = lambda: None,
                 record: Callable[..., None] = lambda *a, **k: None) -> None:
        self.path = path
        self._work = work
        self._is_staff = is_staff
        self._remote = remote
        self._record = record
        self._lock = threading.RLock()
        self._state = _fresh_state()
        self._load()

    # ── settings ────────────────────────────────────────────────────────────

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            state = {**_fresh_state(), **data}
            for key, kind in (("computers", dict), ("shas", dict), ("used", list), ("looked", list)):
                if not isinstance(state[key], kind):
                    raise ValueError(key)
            if type(state["level"]) is not int or state["level"] not in LEVELS:
                raise ValueError("level")
            for entry in state["used"] + state["looked"]:
                datetime.fromisoformat(entry["at"])
                if type(entry["ticket"]) is not int:
                    raise ValueError("ticket")
            self._state = state
        except (OSError, ValueError, TypeError, KeyError):
            log.error("auto approval: the settings are damaged; it is off")
            try:
                os.replace(self.path, self.path.with_name(self.path.name + ".unreadable"))
            except OSError:
                pass

    def _save(self, state: dict) -> None:
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                staging = self.path.with_name(self.path.name + ".tmp")
                staging.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(staging, self.path)
            except OSError:
                raise WorkError("cannot_save", 500) from None
        self._state = state

    def settings(self) -> dict:
        with self._lock:
            state = json.loads(json.dumps(self._state))
        state["stale"] = [name for name, sha in state["shas"].items()
                          if (catalogue.read(name) or {}).get("sha256") != sha]
        return state

    def set_level(self, actor: str, level: object, auto_look: object) -> dict:
        """Setting a level also accepts the runbooks as they are now."""
        if type(level) is not int or level not in LEVELS or type(auto_look) is not bool:
            raise WorkError("bad_request")
        shas = {}
        for name, needed in LEVEL_OF.items():
            found = catalogue.read(name) if needed <= level else None
            if found:
                shas[name] = found["sha256"]
        with self._lock:
            self._save({**self._state, "level": level, "auto_look": auto_look and level > 0,
                        "shas": shas, "changed_by": actor, "changed_at": self._work.now().isoformat(),
                        "last_problem": ""})
        return self.settings()

    def raises(self, level: object, auto_look: object) -> bool:
        """Whether this change lets the AI do more than now."""
        with self._lock:
            now = self._state
            stale = bool(self.settings()["stale"])
        if type(level) is not int:
            return True
        return level > now["level"] or (auto_look is True and not now["auto_look"]) or (stale and level > 0)

    def assign(self, computer_id: object, username: object) -> None:
        """Say whose computer this is; "" for nobody."""
        if type(computer_id) is not int or not isinstance(username, str):
            raise WorkError("bad_request")
        if username and not self._is_staff(username):
            raise WorkError("unknown_staff")
        with self._lock:
            computers = dict(self._state["computers"])
            computers.pop(str(computer_id), None)
            if username:
                computers[str(computer_id)] = username
            self._save({**self._state, "computers": computers})

    # ── one proposal ────────────────────────────────────────────────────────

    def _recent(self, entries: list[dict], span: timedelta) -> list[dict]:
        now = self._work.now()
        return [e for e in entries if now - datetime.fromisoformat(e["at"]) < span]

    def _computer_of(self, reporter: str) -> dict:
        remote = self._remote()
        if remote is None or not remote.ready():
            raise WorkError("no_computer", 409)
        mine = {int(k) for k, v in self._state["computers"].items() if v == reporter}
        found = [c for c in remote.computers() if c["computer_id"] in mine and c["enrolled"]]
        if not found:
            raise WorkError("no_computer", 409)
        if len(found) > 1:
            raise WorkError("which_computer", 409)
        if not found[0]["online"]:
            raise WorkError("computer_offline", 409)
        return found[0]

    def _guide_text(self, ticket: dict, number: object) -> str:
        known = self._work.knowledge
        if known is None:
            raise WorkError("no_guide", 409)
        fitting = known.fitting(ticket["title"] + "\n" + (ticket.get("detail") or ""))["guides"]
        guide = next((g for g in fitting if g["id"] == number), None)
        if guide is None or not guide["staff_message"].strip():
            raise WorkError("no_guide", 409)
        return guide["staff_message"].strip()[:triage.REPLY_MAX - len(REPLY_END)] + REPLY_END

    def _allowed(self, ticket_id: int, row: dict) -> tuple[dict, str, dict | None]:
        """(the ticket, the message for the staff member, the computer) or WorkError."""
        state = self._state
        action = row.get("action", "")
        if state["level"] == 0:
            raise WorkError("off", 409)
        if row.get("verdict") != "ai" or row.get("status") != "proposed":
            raise WorkError("needs_person", 409)
        if action not in LEVEL_OF:
            raise WorkError("never_automatic", 409)
        if LEVEL_OF[action] > state["level"]:
            raise WorkError("above_level", 409)
        ticket = self._work.repo.get_ticket(ticket_id)
        if ticket is None or ticket["status"] != "open":
            raise WorkError("not_open", 409)
        if not self._is_staff(ticket.get("created_by", "")):
            raise WorkError("not_from_staff", 409)
        if self._work.now() - ticket["created_at"] > TICKET_AGE:
            raise WorkError("too_old", 409)
        if any(e["ticket"] == ticket_id for e in state["used"]):
            raise WorkError("once_per_ticket", 409)
        if any(p["status"] in ("approved", "rejected") and p["triage_id"] != row.get("triage_id")
               for p in self._work.repo.rounds_of(ticket_id)):
            raise WorkError("later_round", 409)      # a person has handled it: theirs now
        day = self._recent(state["used"], timedelta(days=1))
        if len(day) >= PER_DAY:
            raise WorkError("day_limit", 429)
        if action == "reply":
            return ticket, self._guide_text(ticket, row.get("body", row).get("guide")), None
        runbook = catalogue.read(action)
        if runbook is None or state["shas"].get(action) != runbook["sha256"]:
            raise WorkError("runbook_changed", 409)
        computer = self._computer_of(ticket["created_by"])
        if sum(e.get("computer") == computer["computer_id"] for e in day) >= PER_COMPUTER_DAY:
            raise WorkError("computer_limit", 429)
        return ticket, WORK_MESSAGE[action], computer

    def consider(self, ticket_id: int, row: dict) -> dict:
        """Approve the proposal if the level allows it.  {"done", "why", ...}."""
        with self._lock:
            try:
                _, message, computer = self._allowed(ticket_id, row)
                action, level = row["action"], self._state["level"]
                used = {"at": self._work.now().isoformat(), "ticket": ticket_id, "action": action,
                        "level": level, "computer": computer["computer_id"] if computer else 0}
                self._save({**self._state, "used": (self._state["used"] + [used])[-KEPT:]})
                job = None
                if computer:
                    remote = self._remote()
                    job = remote.request(ACTOR, ticket_id, computer["computer_id"], action,
                                         f"AI อนุมัติเองตามระดับ {level}")
                try:
                    # The message is fixed text or a reviewed guide: its links were read.
                    self._work.triage.decide(ACTOR, ticket_id, row["triage_id"], "approve", message,
                                             links_ok=True)
                except WorkError:
                    if job:
                        self._remote().decide(ACTOR, "", False, job["job_id"], "cancel", "")
                    raise
                if job:
                    self._remote().approve_automatically(
                        job["job_id"], ACTOR, f"ระดับ {level} ตั้งโดย {self._state['changed_by']}")
            except WorkError as exc:
                return {"done": False, "why": exc.code}
        facts = {"step": action, "level": level, "allowed_by": self._state["changed_by"]}
        if computer:
            facts.update(computer=computer["name"], job=job["job_id"])
        self._record(ACTOR, "auto_approve", str(ticket_id), **facts)
        return {"done": True, "why": "", "action": action}

    def still_allows(self, job: dict) -> bool:
        """Asked when a computer collects work that was approved automatically."""
        with self._lock:
            state = self._state
            action = job["runbook"]
            return (LEVEL_OF.get(action, 99) <= state["level"]
                    and state["shas"].get(action) == job["sha256"]
                    and str(job["computer_id"]) in state["computers"])

    # ── looking at new tickets without being asked ──────────────────────────

    def next_to_look_at(self) -> dict | None:
        """One new staff ticket to send to the AI; it is marked as looked at."""
        with self._lock:
            state = self._state
            if not (state["auto_look"] and state["level"] and self._work.triage.ready()):
                return None
            now = self._work.now()
            if len(self._recent(state["looked"], timedelta(hours=1))) >= LOOKS_PER_HOUR:
                return None
            since = datetime.fromisoformat(state["changed_at"])
            seen = {e["ticket"] for e in state["looked"]}
            waiting = [t for t in self._work.repo.list_tickets(False, 300)
                       if t["status"] == "open" and t["ticket_id"] not in seen
                       and t["created_at"] >= since and now - t["created_at"] <= TICKET_AGE
                       and self._is_staff(t.get("created_by", ""))]
            badges = self._work.triage.badges([t["ticket_id"] for t in waiting])
            waiting = [t for t in waiting if t["ticket_id"] not in badges]
            if not waiting:
                return None
            ticket = min(waiting, key=lambda t: t["ticket_id"])
            entry = {"at": now.isoformat(), "ticket": ticket["ticket_id"]}
            self._save({**state, "looked": (state["looked"] + [entry])[-KEPT:]})
            return ticket

    def look_once(self, ai: Any) -> dict | None:
        """Send one waiting ticket to the AI and use the level on the answer.  Blocking.

        A personal subscription refuses (nobody pressed the button): only an API
        provider or a local model answers here.
        """
        state = ai.active_state(ACTOR)
        if not state["available"]:
            self._problem(state["reason"])
            return None
        ticket = self.next_to_look_at()
        if ticket is None:
            return None
        number = ticket["ticket_id"]
        try:
            text, devices = self._work.triage.prepare(number)
            answer = ai.converse(ACTOR, [{"role": "user", "content": text}],
                                 triage.system_prompt(None, text), "ticket_triage_auto")
            proposal = triage.parse(answer["text"], devices)
            row = self._work.triage.save(ACTOR, number, proposal, answer["provider"],
                                         answer["model"], False)
        except Exception as exc:  # noqa: BLE001 - an AI or store failure leaves it to a person
            self._problem(getattr(exc, "code", "failed"))
            return None
        self._problem("")
        self._record(ACTOR, "ticket_triage", str(number), result="ok", provider=answer["provider"],
                     model=answer["model"], verdict=row["verdict"], step=row["action"])
        return {"ticket_id": number, **self.consider(number, row)}

    def _problem(self, code: str) -> None:
        with self._lock:
            if self._state["auto_look"] and self._state["last_problem"] != code:
                try:
                    self._save({**self._state, "last_problem": code})
                except WorkError:
                    pass


async def watch_tickets(approval: AutoApproval, every: float = 30.0) -> None:
    """Look at one waiting ticket at a time, for as long as the server runs."""
    from floormon.ai import service as ai
    while True:
        await asyncio.sleep(every)
        try:
            await asyncio.to_thread(approval.look_once, ai)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the next round tries again
            log.warning("auto approval: a round failed: %s", type(exc).__name__)


def usable_levels() -> list[dict]:
    return [{"level": level, "actions": [a for a, needed in LEVEL_OF.items() if needed == level]}
            for level in LEVELS[1:]]


def never_automatic() -> list[str]:
    return [a for a in triage.ACTIONS if a not in LEVEL_OF] + ["file_change"]


assert not set(LEVEL_OF) - set(triage.ACTIONS), "levels name unknown actions"