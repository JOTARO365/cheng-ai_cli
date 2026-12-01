"""Which computers may be worked on, and the life of one piece of work.

    pending -> approved -> running -> done | failed
       |          |           '-> unknown (no report came)
       '-> rejected, cancelled, expired

Nothing runs without an approval.  An approval is for one runbook text on one
computer for one ticket, must be picked up soon, and is used once.  Work that was
taken is never handed out again.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Any

from floormon.remote import catalogue
from floormon.work import rules
from floormon.work.repo import Duplicate
from floormon.work.rules import WorkError
from floormon.work.triage import clean

NAME_MAX = 60
CODE_HOURS = 24                 # to install the agent with a registration code
REQUEST_HOURS = 24              # a request nobody answers lapses
PICKUP_MIN = 30                 # an approval the computer does not collect lapses
REPORT_MIN = 10                 # running longer than this without a report: unknown
ONLINE_SEC = 90
SEEN_EVERY_SEC = 20             # how often "last seen" is written
OUTPUT_MAX = 8000
OPEN_PER_TICKET = 5
LIST_MAX = 200


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


class RemoteService:
    def __init__(self, repo: Any, work: Any) -> None:
        self.repo = repo
        self._work = work                    # the ticket service: tickets, approvers, clock
        # Asked again when a computer collects work nobody approved by hand; none: refused.
        self.auto_gate: Any = None

    def ready(self) -> bool:
        return self._work.repo.ready() and self.repo.ready()

    def _need(self) -> None:
        if not self.ready():
            raise WorkError("db_update_needed", 503)

    def _now(self) -> datetime:
        return self._work.now()

    # ── computers ───────────────────────────────────────────────────────────

    def _shown_computer(self, row: dict) -> dict:
        seen = row["last_seen"]
        waiting = bool(row["code_hash"]) and row["code_expires"] > self._now()
        return {"computer_id": row["computer_id"], "name": row["name"],
                "hostname": row["hostname"], "enrolled": bool(row["token_hash"]),
                "code_waiting": waiting, "last_seen": seen,
                "online": bool(seen) and self._now() - seen <= timedelta(seconds=ONLINE_SEC)}

    def computers(self) -> list[dict]:
        self._need()
        return [self._shown_computer(c) for c in self.repo.list_computers()]

    def _computer(self, computer_id: object) -> dict:
        if type(computer_id) is not int:
            raise WorkError("bad_request")
        row = self.repo.get_computer(computer_id)
        if row is None or row["revoked_at"] is not None:
            raise WorkError("unknown_computer", 404)
        return row

    def _new_code(self) -> tuple[str, dict]:
        code = secrets.token_urlsafe(18)
        return code, {"code_hash": _hash(code),
                      "code_expires": self._now() + timedelta(hours=CODE_HOURS)}

    def add_computer(self, actor: str, name: object) -> tuple[dict, str]:
        """(the computer, its one-time registration code)."""
        self._need()
        label = clean(rules.text_of(name, NAME_MAX, required=True), NAME_MAX)
        if not label:
            raise WorkError("title_required")
        code, fields = self._new_code()
        try:
            row = self.repo.add_computer({"name": label, "created_by": actor,
                                          "created_at": self._now(), **fields})
        except Duplicate:
            raise WorkError("name_taken", 409) from None
        return self._shown_computer(row), code

    def new_code(self, computer_id: object) -> tuple[dict, str]:
        """To install again: the old agent key stops working at once."""
        self._need()
        row = self._computer(computer_id)
        code, fields = self._new_code()
        after = self.repo.update_computer(row["computer_id"], {**fields, "token_hash": ""})
        self._cancel_open(row["computer_id"])
        return self._shown_computer(after), code

    def revoke(self, computer_id: object) -> dict:
        self._need()
        row = self._computer(computer_id)
        after = self.repo.update_computer(row["computer_id"], {
            "revoked_at": self._now(), "token_hash": "", "code_hash": ""})
        self._cancel_open(row["computer_id"])
        return self._shown_computer(after)

    def _cancel_open(self, computer_id: int) -> None:
        for job in self.repo.list_jobs(LIST_MAX, computer_id=computer_id, open_only=True):
            if job["status"] in ("pending", "approved"):
                self.repo.update_job(job["job_id"], job["status"], {"status": "cancelled"})

    # ── the agent's side ────────────────────────────────────────────────────

    def enroll(self, code: object, hostname: object) -> tuple[str, dict]:
        """(the agent's key, the computer).  A registration code works once."""
        self._need()
        if not isinstance(code, str) or not 20 <= len(code) <= 100:
            raise WorkError("code_invalid", 403)
        hashed = _hash(code)
        row = self.repo.computer_by_code(hashed)
        if row is None or row["code_expires"] <= self._now():
            raise WorkError("code_invalid", 403)
        token = secrets.token_urlsafe(32)
        after = self.repo.update_computer(row["computer_id"], {
            "code_hash": "", "token_hash": _hash(token), "hostname": clean(hostname, 100),
            "enrolled_at": self._now()}, code_was=hashed)
        if after is None:
            raise WorkError("code_invalid", 403)
        return token, self._shown_computer(after)

    def agent(self, token: object) -> dict:
        """The computer this key belongs to."""
        self._need()
        row = (self.repo.computer_by_token(_hash(token))
               if isinstance(token, str) and 20 <= len(token) <= 100 else None)
        if row is None:
            raise WorkError("unauthorized", 401)
        return row

    def next_job(self, computer: dict) -> dict | None:
        """Hand out the oldest approved work for this computer, once."""
        now, number = self._now(), computer["computer_id"]
        seen = computer["last_seen"]
        if not seen or now - seen >= timedelta(seconds=SEEN_EVERY_SEC):
            self.repo.update_computer(number, {"last_seen": now})
        jobs = [self._settle(j) for j in self.repo.list_jobs(LIST_MAX, computer_id=number,
                                                             open_only=True)]
        if any(j["status"] == "running" for j in jobs):
            return None
        for job in sorted(jobs, key=lambda j: j["job_id"]):
            if job["status"] != "approved":
                continue
            ticket = self._work.repo.get_ticket(job["ticket_id"])
            current = catalogue.read(job["runbook"])
            withdrawn = (job["decided_by"].startswith("auto:")
                         and not (self.auto_gate and self.auto_gate(job)))
            if (ticket is None or ticket["status"] in rules.TICKET_ENDED or withdrawn
                    or current is None or current["sha256"] != job["sha256"]):
                self.repo.update_job(job["job_id"], "approved", {"status": "cancelled"})
                continue
            taken = self.repo.update_job(job["job_id"], "approved",
                                         {"status": "running", "claimed_at": now})
            if taken is not None:
                return {"id": taken["job_id"], "runbook": taken["runbook"],
                        "sha256": taken["sha256"]}
        return None

    def report(self, computer: dict, job_id: object, exit_code: object, output: object,
               refused: object) -> dict:
        if type(job_id) is not int or type(exit_code) is not int or not -2**31 <= exit_code < 2**32:
            raise WorkError("bad_request")
        job = self.repo.get_job(job_id)
        if job is None or job["computer_id"] != computer["computer_id"]:
            raise WorkError("not_found", 404)
        if job["status"] not in ("running", "unknown"):
            raise WorkError("changed", 409)
        ok = exit_code == 0 and refused is not True
        after = self.repo.update_job(job_id, job["status"], {
            "status": "done" if ok else "failed", "finished_at": self._now(),
            "exit_code": exit_code if exit_code < 2**31 else exit_code - 2**32,
            "output": clean(output, OUTPUT_MAX, lines=True)})
        if after is None:
            raise WorkError("changed", 409)
        return after

    # ── asking and deciding ─────────────────────────────────────────────────

    def _settle(self, job: dict) -> dict:
        """Write down that time ran out, when it did."""
        now = self._now()
        if job["status"] in ("pending", "approved") and now > job["expires_at"]:
            return self.repo.update_job(job["job_id"], job["status"], {"status": "expired"}) or job
        if job["status"] == "running" and now - job["claimed_at"] > timedelta(minutes=REPORT_MIN):
            return self.repo.update_job(job["job_id"], "running", {"status": "unknown"}) or job
        return job

    def _may_decide(self, job: dict, actor: str, role: str, fresh: bool) -> str:
        """"" when *actor* may approve or reject, otherwise why not (as work approvals)."""
        if role not in rules.APPROVER_ROLES:
            return "not_an_approver"
        if job["requested_by"] != actor:
            return ""
        if self._work.other_approvers(actor):
            return "self_not_allowed"
        return "" if fresh else "sign_in_again"

    def request(self, actor: str, ticket_id: int, computer_id: object, runbook_id: object,
                reason: object) -> dict:
        self._need()
        ticket = self._work.repo.get_ticket(ticket_id)
        if ticket is None:
            raise WorkError("not_found", 404)
        if ticket["status"] in rules.TICKET_ENDED:
            raise WorkError("ticket_ended", 409)
        computer = self._computer(computer_id)
        if not computer["token_hash"]:
            raise WorkError("not_installed", 409)
        runbook = catalogue.read(runbook_id)
        if runbook is None:
            raise WorkError("unknown_runbook")
        why = clean(rules.text_of(reason, rules.REASON_MAX), rules.REASON_MAX, lines=True)
        open_now = [j for j in map(self._settle, self.repo.list_jobs(LIST_MAX, open_only=True))
                    if j["status"] in ("pending", "approved", "running")]
        if sum(j["ticket_id"] == ticket_id for j in open_now) >= OPEN_PER_TICKET:
            raise WorkError("too_many", 429)
        now = self._now()
        try:
            job = self.repo.add_job({
                "ticket_id": ticket_id, "computer_id": computer["computer_id"],
                "runbook": runbook["id"], "script": runbook["script"],
                "sha256": runbook["sha256"], "reason": why, "status": "pending",
                "requested_by": actor, "created_at": now,
                "expires_at": now + timedelta(hours=REQUEST_HOURS)})
        except Duplicate:
            raise WorkError("already_requested", 409) from None
        return self._shown(job, computer["name"], ticket["title"])

    def decide(self, actor: str, role: str, fresh: bool, job_id: int, decision: object,
               note: object) -> dict:
        self._need()
        job = self.repo.get_job(job_id)
        if job is None:
            raise WorkError("not_found", 404)
        if decision not in ("approve", "reject", "cancel"):
            raise WorkError("bad_request")
        text = clean(rules.text_of(note, rules.REASON_MAX), rules.REASON_MAX)
        if decision == "cancel":
            # Whoever asked, or an approver, may stop what has not started.
            if job["requested_by"] != actor and role not in rules.APPROVER_ROLES:
                raise WorkError("forbidden", 403)
        else:
            why = self._may_decide(job, actor, role, fresh)
            if why:
                raise WorkError(why, 403)
        job = self._settle(job)
        if job["status"] == "expired":
            raise WorkError("expired", 409)
        allowed = ("pending", "approved") if decision == "cancel" else ("pending",)
        if job["status"] not in allowed:
            raise WorkError("already_decided", 409)
        now = self._now()
        changes: dict = {"decision_note": text}
        if decision == "cancel":
            changes["status"] = "cancelled"
        else:
            changes.update(status="approved" if decision == "approve" else "rejected",
                           decided_by=actor, decided_at=now,
                           self_approved=decision == "approve" and job["requested_by"] == actor)
        if decision == "approve":
            ticket = self._work.repo.get_ticket(job["ticket_id"])
            if ticket["status"] in rules.TICKET_ENDED:
                raise WorkError("ticket_ended", 409)
            current = catalogue.read(job["runbook"])
            if current is None or current["sha256"] != job["sha256"]:
                raise WorkError("runbook_changed", 409)
            self._computer(job["computer_id"])
            changes["expires_at"] = now + timedelta(minutes=PICKUP_MIN)
        after = self.repo.update_job(job_id, job["status"], changes)
        if after is None:
            raise WorkError("already_decided", 409)
        if decision == "approve" and ticket["status"] == "open":
            self._work.repo.update_ticket(job["ticket_id"], {"status": "in_progress",
                                                             "updated_at": now})
        return self._named([after])[0]

    def approve_automatically(self, job_id: int, actor: str, note: str) -> dict:
        """The approval of a level the owner set (floormon.work.auto), never a person's:
        only that actor's own request, with the same checks."""
        self._need()
        job = self.repo.get_job(job_id)
        if job is None:
            raise WorkError("not_found", 404)
        job = self._settle(job)
        if not actor.startswith("auto:") or job["requested_by"] != actor or job["status"] != "pending":
            raise WorkError("already_decided", 409)
        ticket = self._work.repo.get_ticket(job["ticket_id"])
        if ticket["status"] in rules.TICKET_ENDED:
            raise WorkError("ticket_ended", 409)
        current = catalogue.read(job["runbook"])
        if current is None or current["sha256"] != job["sha256"]:
            raise WorkError("runbook_changed", 409)
        self._computer(job["computer_id"])
        now = self._now()
        after = self.repo.update_job(job_id, "pending", {
            "status": "approved", "decided_by": actor, "decided_at": now, "self_approved": False,
            "decision_note": clean(note, rules.REASON_MAX),
            "expires_at": now + timedelta(minutes=PICKUP_MIN)})
        if after is None:
            raise WorkError("already_decided", 409)
        return self._named([after])[0]

    def _shown(self, job: dict, computer: str, title: str) -> dict:
        return {**job, "computer": computer, "title": title,
                "disturbs": catalogue.RUNBOOKS.get(job["runbook"], "work")}

    def _named(self, jobs: list[dict]) -> list[dict]:
        computers: dict = {}
        titles: dict = {}
        for job in jobs:
            number, ticket = job["computer_id"], job["ticket_id"]
            if number not in computers:
                computers[number] = (self.repo.get_computer(number) or {}).get("name", "?")
            if ticket not in titles:
                titles[ticket] = (self._work.repo.get_ticket(ticket) or {}).get("title", "")
        return [self._shown(j, computers[j["computer_id"]], titles[j["ticket_id"]]) for j in jobs]

    def history(self, ticket_id: int) -> list[dict]:
        """A ticket's work, oldest first, with the names to keep out of what leaves."""
        if not self.ready():
            return []
        found = [self._settle(j) for j in self.repo.list_jobs(LIST_MAX, ticket_id=ticket_id)]
        computers = {n: self.repo.get_computer(n) or {} for n in {j["computer_id"] for j in found}}
        return [{**j, "hide": [computers[j["computer_id"]].get(k) or "" for k in ("hostname", "name")]}
                for j in sorted(found, key=lambda j: j["job_id"])]

    def jobs(self, actor: str, role: str, fresh: bool, ticket_id: int | None = None) -> list[dict]:
        self._need()
        found = [self._settle(j) for j in self.repo.list_jobs(LIST_MAX, ticket_id=ticket_id)]
        shown = self._named(found)
        for job in shown:
            job["mine"] = job["requested_by"] == actor
            if job["status"] == "pending":
                job["blocked"] = self._may_decide(job, actor, role, fresh)
        shown.sort(key=lambda j: j["status"] != "pending")         # what waits comes first
        return shown
