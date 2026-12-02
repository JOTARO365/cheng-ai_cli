"""The rules for opening and moving tickets and work orders.

*devices* is a function returning the monitored devices (monitor_api rows) and
*links* one returning the recorded connections, so a work order can say where to
go, what depends on the device and whether it answers right now.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from floormon.work import rules
from floormon.work.repo import Duplicate
from floormon.work.rules import WorkError
from floormon.work.triage import Triage

LIST_MAX = 300


def _now() -> datetime:
    return datetime.now(timezone.utc)


class WorkService:
    def __init__(self, repo: Any, *, devices: Callable[[], list[dict]],
                 links: Callable[[], list[dict]], incident: Callable[[str], Any],
                 people: Callable[[], list[dict]] | None = None,
                 approvers: Callable[[], set[str]] | None = None,
                 clock: Callable[[], datetime] = _now) -> None:
        self.repo = repo
        self._devices = devices
        self._links = links
        self._incident = incident
        self._people = people
        self._approvers = approvers
        self._clock = clock
        self.triage = Triage(self)
        self.knowledge: Any = None            # reviewed guides and past fixes (floormon.kb)
        self.profiles: Any = None             # the reporter's profile (floormon.work.profile)
        self.attachments: Any = None          # files that go with tickets (floormon.work.attachments)
        # What computers were asked to do for a ticket, oldest first (floormon.remote).
        self.jobs_of: Callable[[int], list[dict]] = lambda ticket_id: []

    def now(self) -> datetime:
        return self._clock()

    def _need_tables(self) -> None:
        if not self.repo.ready():
            raise WorkError("db_update_needed", 503)

    def people(self) -> list[dict]:
        return self._people() if self._people else []

    def _assignee(self, value: object) -> str:
        name = rules.text_of(value, 32)
        if name and self._people and name not in {p["username"] for p in self.people()}:
            raise WorkError("unknown_assignee")
        return name

    def _device(self, device_id: str) -> dict | None:
        return next((d for d in self._devices() if d["id"] == device_id), None)

    def device(self, device_id: str) -> dict | None:
        """The monitored device with this id, as the monitor sees it now."""
        return self._device(device_id)

    def device_choices(self) -> list[dict]:
        return [{"id": d["id"], "name": d["name"], "room": d["room"], "source": d["source"]}
                for d in self._devices()]

    # ── tickets ─────────────────────────────────────────────────────────────

    def shown(self, ticket: dict) -> dict:
        return {**ticket, "sla": rules.sla_state(ticket, self._clock())}

    def tickets(self, include_ended: bool) -> list[dict]:
        self._need_tables()
        orders = {}
        for order in self.repo.list_orders(LIST_MAX):
            orders.setdefault(order["ticket_id"], order["wo_id"])     # unfinished come first
        found = self.repo.list_tickets(include_ended, LIST_MAX)
        looked = self.triage.badges([t["ticket_id"] for t in found])
        return [{**self.shown(t), "wo_id": orders.get(t["ticket_id"]),
                 "triage": looked.get(t["ticket_id"])} for t in found]

    def open_ticket(self, actor: str, data: dict) -> tuple[dict, bool]:
        """(ticket, created).  An incident that already has a ticket returns that one."""
        self._need_tables()
        incident_id = rules.text_of(data.get("incident_id"), 64)
        defaults: dict = {}
        if incident_id:
            existing = self.repo.ticket_for_incident(incident_id)
            if existing:
                return self.shown(existing), False
            defaults = self._from_incident(incident_id)
        given = {k: v for k, v in data.items() if v not in (None, "")}
        values = {**defaults, **given}
        priority = values.get("priority") or "P3"
        if priority not in rules.SLA_HOURS:
            raise WorkError("bad_priority")
        device_id = rules.text_of(values.get("device_id"), 64)
        if device_id and not incident_id and self._device(device_id) is None:
            raise WorkError("unknown_device")
        now = self._clock()
        fields = {
            "title": rules.text_of(values.get("title"), rules.TITLE_MAX, required=True),
            "detail": rules.text_of(values.get("detail"), rules.DETAIL_MAX),
            "reporter": rules.text_of(values.get("reporter"), rules.REPORTER_MAX),
            "priority": priority, "status": "open",
            "assignee": self._assignee(values.get("assignee")),
            "device_id": device_id, "incident_id": incident_id,
            "created_at": now, "created_by": actor, "updated_at": now,
            "due_at": rules.due_at(priority, now), "closed_at": None,
        }
        try:
            return self.shown(self.repo.add_ticket(fields)), True
        except Duplicate:                               # opened by someone a moment ago
            return self.shown(self.repo.ticket_for_incident(incident_id)), False

    def _from_incident(self, incident_id: str) -> dict:
        incident = self._incident(incident_id)
        if incident is None:
            raise WorkError("unknown_incident", 404)
        root = incident.root_device_id or (incident.affected[0] if incident.affected else "")
        device = self._device(root)
        return {
            "title": str(incident.summary or f"{root} down")[:rules.TITLE_MAX],
            "device_id": str(root)[:64], "reporter": "monitoring",
            "priority": "P1" if device and device.get("critical") else "P2",
        }

    def change_ticket(self, ticket_id: int, data: dict) -> tuple[dict, list[str]]:
        self._need_tables()
        ticket = self.repo.get_ticket(ticket_id)
        if ticket is None:
            raise WorkError("not_found", 404)
        changes: dict = {}
        if data.get("priority") is not None:
            if data["priority"] not in rules.SLA_HOURS:
                raise WorkError("bad_priority")
            changes["priority"] = data["priority"]
            changes["due_at"] = rules.due_at(data["priority"], ticket["created_at"])
        if data.get("assignee") is not None:
            changes["assignee"] = self._assignee(data["assignee"])
        status = data.get("status")
        if status is not None:
            if status not in rules.TICKET_STATUSES:
                raise WorkError("bad_status")
            unfinished = [o for o in self.repo.list_orders(LIST_MAX, ticket_id)
                          if o["status"] not in rules.ORDER_ENDED]
            if status == "done" and unfinished:
                raise WorkError("work_order_open", 409)
            changes["status"] = status
            ended = status in rules.TICKET_ENDED
            changes["closed_at"] = (ticket["closed_at"] or self._clock()) if ended else None
        changed = sorted(k for k in changes if k in ("priority", "assignee", "status")
                         and changes[k] != ticket[k])
        if not changed:
            return self.shown(ticket), []
        changes["updated_at"] = self._clock()
        restarted = "priority" in changed or (
            "status" in changed and ticket["status"] in rules.TICKET_ENDED)
        if restarted and self.repo.ready_more():
            changes["sla_notified"] = ""
        try:
            after = self.repo.update_ticket(ticket_id, changes)
        except Duplicate:
            raise WorkError("incident_has_ticket", 409) from None
        if status == "cancelled":
            for order in self.repo.list_orders(LIST_MAX, ticket_id):
                if order["status"] not in rules.ORDER_ENDED:
                    self.repo.update_order(order["wo_id"], order["version"], {
                        "status": "cancelled", "closed_at": self._clock(),
                        "updated_at": self._clock()})
                    self._drop_approvals(order["wo_id"])
        return self.shown(after), changed

    # ── work orders ─────────────────────────────────────────────────────────

    def orders(self) -> list[dict]:
        self._need_tables()
        return [{"wo_id": o["wo_id"], "ticket_id": o["ticket_id"], "status": o["status"],
                 "title": o["body"]["title"], "device_id": o["body"]["device_id"],
                 "room": o["body"]["room"], "assignee": o["body"]["assignee"],
                 "steps_done": sum(s["done"] for s in o["body"]["steps"]),
                 "steps": len(o["body"]["steps"])}
                for o in self.repo.list_orders(LIST_MAX)]

    def order(self, wo_id: int) -> dict:
        self._need_tables()
        order = self.repo.get_order(wo_id)
        if order is None:
            raise WorkError("not_found", 404)
        return self._with_state(order)

    def _with_state(self, order: dict) -> dict:
        device = self._device(order["body"]["device_id"])
        asked: dict = {}
        if self.repo.ready_more():
            for row in self.repo.list_approvals(LIST_MAX, order["wo_id"]):
                known = asked.get(row["step_index"])
                if known is None or row["approval_id"] > known["approval_id"]:
                    asked[row["step_index"]] = self._shown_approval(row)
        return {**order, "device_status": device["status"] if device else "",
                "approvals_on": self.repo.ready_more(), "approvals": asked}

    def open_order(self, actor: str, ticket_id: object) -> tuple[dict, bool]:
        self._need_tables()
        if not isinstance(ticket_id, int) or isinstance(ticket_id, bool):
            raise WorkError("bad_request")
        ticket = self.repo.get_ticket(ticket_id)
        if ticket is None:
            raise WorkError("not_found", 404)
        for order in self.repo.list_orders(LIST_MAX, ticket_id):
            if order["status"] not in rules.ORDER_ENDED:
                return self._with_state(order), False
        if ticket["status"] in rules.TICKET_ENDED:
            raise WorkError("ticket_ended", 409)
        device_id = ticket["device_id"]
        device = self._device(device_id) or {}
        kind = rules.device_kind(device_id, device.get("kind", "")) if device_id else "other"
        steps, tools = rules.checklist(kind)
        body = {
            "title": ticket["title"], "assignee": ticket["assignee"], "device_id": device_id,
            "kind": kind, "room": device.get("room", ""), "floor": device.get("floor", ""),
            "steps": steps, "tools": tools, "impact": rules.impact(self._links(), device_id),
            "report": "", "reviewed": False, "closed_despite": [],
        }
        now = self._clock()
        try:
            order = self.repo.add_order({
                "ticket_id": ticket_id, "status": "open", "body": body, "created_at": now,
                "created_by": actor, "updated_at": now, "closed_at": None})
        except Duplicate:
            raise WorkError("changed", 409) from None
        if ticket["status"] == "open":
            self.repo.update_ticket(ticket_id, {"status": "in_progress", "updated_at": now})
        return self._with_state(order), True

    def change_order(self, actor: str, wo_id: int, data: dict) -> tuple[dict, str]:
        """One change per call: a step, a new step, the report or the status."""
        self._need_tables()
        order = self.repo.get_order(wo_id)
        if order is None:
            raise WorkError("not_found", 404)
        if data.get("version") != order["version"]:
            raise WorkError("changed", 409)
        if order["status"] in rules.ORDER_ENDED:
            raise WorkError("order_ended", 409)
        wanted = [k for k in ("step", "add_step", "report", "status") if data.get(k) is not None]
        if len(wanted) != 1:
            raise WorkError("bad_request")
        body = order["body"]
        changes: dict = {"updated_at": self._clock()}
        what = wanted[0]
        spent: dict | None = None
        if what == "step":
            spent = self._tick(actor, wo_id, body, data["step"], data.get("confirm") is True)
        elif what == "add_step":
            if len(body["steps"]) >= rules.STEPS_MAX:
                raise WorkError("too_many_steps")
            text = rules.text_of(data["add_step"], rules.STEP_TEXT_MAX)
            if not text:
                raise WorkError("bad_request")
            body["steps"].append({"key": "", "text": text, "risk": False, "done": False,
                                  "by": "", "at": ""})
        elif what == "report":
            body["report"] = rules.text_of(data["report"], rules.REPORT_MAX)
        else:
            status = data["status"]
            if status not in rules.ORDER_STATUSES or status == "cancelled":
                raise WorkError("bad_status")
            if status == "done":
                body["closed_despite"] = self._finishing(body, data.get("confirm") is True)
                changes["closed_at"] = self._clock()
            changes["status"] = status
        changes["body"] = body
        after = self.repo.update_order(wo_id, order["version"], changes)
        if after is None:
            raise WorkError("changed", 409)
        if spent is not None:                  # one approval, one time
            self.repo.update_approval(spent["approval_id"], "approved", {
                "status": "used", "used_at": self._clock()})
        if after["status"] == "done":
            self.repo.update_ticket(order["ticket_id"], {
                "status": "done", "closed_at": changes["closed_at"],
                "updated_at": changes["updated_at"]})
            self._drop_approvals(wo_id)
        return self._with_state(after), what

    def _tick(self, actor: str, wo_id: int, body: dict, step: object,
              confirmed: bool) -> dict | None:
        """Tick or untick one step.  Returns the approval the tick uses up, if any."""
        if not isinstance(step, dict) or not isinstance(step.get("done"), bool):
            raise WorkError("bad_request")
        index = step.get("index")
        if type(index) is not int or not 0 <= index < len(body["steps"]):
            raise WorkError("bad_request")
        item = body["steps"][index]
        spent = None
        if step["done"] and item["risk"] and not item["done"]:
            if self.repo.ready_more():
                spent = self._approval_for(wo_id, index, item["key"], body["device_id"])
                if spent is None:
                    raise WorkError("approval_needed", 409)
            elif not confirmed:                # before the update: the person confirms
                raise WorkError("approval_needed", 409)
        item.update(done=step["done"], by=actor if step["done"] else "",
                    at=self._clock().isoformat() if step["done"] else "")
        if spent is not None:
            item["approved_by"] = spent["decided_by"]
        elif not step["done"]:
            item.pop("approved_by", None)
        return spent

    def _finishing(self, body: dict, confirmed: bool) -> list[str]:
        """What is not as it should be.  Finishing anyway needs a confirmation and a report."""
        problems = []
        if not all(s["done"] for s in body["steps"]):
            problems.append("steps_left")
        device = self._device(body["device_id"])
        if device and device["status"] != "OK":
            problems.append("device_not_ok")
        if problems:
            if not confirmed:
                raise WorkError(problems[-1], 409)
            if not body["report"]:
                raise WorkError("report_needed", 409)
        return problems

    # ── approvals ───────────────────────────────────────────────────────────

    def _need_more(self) -> None:
        self._need_tables()
        if not self.repo.ready_more():
            raise WorkError("db_update_needed", 503)

    def _lapsed(self, row: dict) -> bool:
        return row["status"] in ("pending", "approved") and self._clock() > row["expires_at"]

    def _shown_approval(self, row: dict) -> dict:
        return {**row, "state": "expired" if self._lapsed(row) else row["status"]}

    def _approval_for(self, wo_id: int, index: int, key: str, device_id: str) -> dict | None:
        """A live approval for exactly this step of this order on this device."""
        return next((a for a in self.repo.list_approvals(LIST_MAX, wo_id)
                     if a["status"] == "approved" and not self._lapsed(a)
                     and a["step_index"] == index and a["step_key"] == key
                     and a["device_id"] == device_id), None)

    def _drop_approvals(self, wo_id: int) -> None:
        if not self.repo.ready_more():
            return
        for row in self.repo.list_approvals(LIST_MAX, wo_id):
            if row["status"] in ("pending", "approved"):
                self.repo.update_approval(row["approval_id"], row["status"], {"status": "cancelled"})

    def request_approval(self, actor: str, wo_id: int, index: object, reason: object) -> dict:
        self._need_more()
        order = self.repo.get_order(wo_id)
        if order is None:
            raise WorkError("not_found", 404)
        if order["status"] in rules.ORDER_ENDED:
            raise WorkError("order_ended", 409)
        steps = order["body"]["steps"]
        if type(index) is not int or not 0 <= index < len(steps) or not steps[index]["risk"]:
            raise WorkError("bad_request")
        if steps[index]["done"]:
            raise WorkError("step_done", 409)
        why = rules.text_of(reason, rules.REASON_MAX)
        for row in self.repo.list_approvals(LIST_MAX, wo_id):
            if row["step_index"] == index and self._lapsed(row):
                self.repo.update_approval(row["approval_id"], row["status"], {"status": "expired"})
        now = self._clock()
        try:
            return self._shown_approval(self.repo.add_approval({
                "wo_id": wo_id, "step_index": index, "step_key": steps[index]["key"],
                "device_id": order["body"]["device_id"],
                "impact": ", ".join(order["body"]["impact"]), "reason": why, "status": "pending",
                "requested_by": actor, "created_at": now,
                "expires_at": now + timedelta(hours=rules.REQUEST_HOURS)}))
        except Duplicate:
            raise WorkError("already_requested", 409) from None

    def other_approvers(self, requester: str) -> bool:
        return bool((self._approvers() if self._approvers else set()) - {requester})

    def _may_decide(self, row: dict, actor: str, role: str, fresh: bool) -> str:
        """"" when *actor* may approve or reject, otherwise why not."""
        if role not in rules.APPROVER_ROLES:
            return "not_an_approver"
        if row["requested_by"] != actor:
            return ""
        if self.other_approvers(actor):
            return "self_not_allowed"
        return "" if fresh else "sign_in_again"

    def approvals(self, actor: str, role: str, fresh: bool) -> list[dict]:
        self._need_more()
        titles = {o["wo_id"]: o["body"]["title"] for o in self.repo.list_orders(LIST_MAX)}
        shown = []
        for row in self.repo.list_approvals(LIST_MAX):
            item = {**self._shown_approval(row), "title": titles.get(row["wo_id"], "")}
            if item["state"] == "pending":
                item["blocked"] = self._may_decide(row, actor, role, fresh)
                item["mine"] = row["requested_by"] == actor
            shown.append(item)
        shown.sort(key=lambda a: a["state"] != "pending")      # what waits comes first
        return shown

    def decide(self, actor: str, role: str, fresh: bool, approval_id: int, decision: object,
               note: object) -> dict:
        self._need_more()
        row = self.repo.get_approval(approval_id)
        if row is None:
            raise WorkError("not_found", 404)
        if decision not in ("approve", "reject", "cancel"):
            raise WorkError("bad_request")
        text = rules.text_of(note, rules.REASON_MAX)
        withdrawing = decision == "cancel" and row["requested_by"] == actor
        if decision == "cancel" and not withdrawing:
            raise WorkError("forbidden", 403)
        if not withdrawing:
            why = self._may_decide(row, actor, role, fresh)
            if why:
                raise WorkError(why, 403)
        if row["status"] != "pending" and not (withdrawing and row["status"] == "approved"):
            raise WorkError("already_decided", 409)
        if self._lapsed(row):
            self.repo.update_approval(approval_id, row["status"], {"status": "expired"})
            raise WorkError("expired", 409)
        now = self._clock()
        changes: dict = {"status": "cancelled", "decision_note": text}
        if not withdrawing:
            changes.update(status="approved" if decision == "approve" else "rejected",
                           decided_by=actor, decided_at=now,
                           self_approved=decision == "approve" and row["requested_by"] == actor)
            if decision == "approve":
                changes["expires_at"] = now + timedelta(hours=rules.APPROVAL_HOURS)
        after = self.repo.update_approval(approval_id, row["status"], changes)
        if after is None:
            raise WorkError("already_decided", 409)
        return self._shown_approval(after)

    # ── staff reporting their own problems ──────────────────────────────────

    @staticmethod
    def _member_view(ticket: dict, answered: dict | None = None) -> dict:
        """Only what the person who reported it needs: no internal notes or devices.
        *answered* is the message IT approved for them, if any."""
        return {"ticket_id": ticket["ticket_id"], "title": ticket["title"],
                "status": ticket["status"], "priority": ticket["priority"],
                "taken": bool(ticket["assignee"]), "created_at": ticket["created_at"],
                "closed_at": ticket["closed_at"],
                "reply": answered["reply"] if answered else "",
                "replied_at": answered["replied_at"] if answered else None}

    def my_tickets(self, actor: str) -> list[dict]:
        self._need_tables()
        mine = self.repo.tickets_by(actor, 50)
        answers = self.triage.replies([t["ticket_id"] for t in mine])
        return [self._member_view(t, answers.get(t["ticket_id"])) for t in mine]

    def report(self, actor: str, name: str, data: dict) -> dict:
        self._need_tables()
        mine = self.repo.tickets_by(actor, LIST_MAX)
        now = self._clock()
        if (sum(t["status"] not in rules.TICKET_ENDED for t in mine) >= rules.MEMBER_OPEN_MAX
                or sum(now - t["created_at"] < timedelta(hours=1) for t in mine) >= rules.MEMBER_PER_HOUR):
            raise WorkError("too_many", 429)
        title = rules.text_of(data.get("title"), rules.TITLE_MAX, required=True)
        place = rules.text_of(data.get("place"), rules.PLACE_MAX)
        detail = rules.text_of(data.get("detail"), rules.MEMBER_DETAIL_MAX)
        priority = "P2" if data.get("urgent") is True else "P3"      # IT may change it
        ticket = self.repo.add_ticket({
            "title": title, "detail": "\n".join(p for p in (place, detail) if p),
            "reporter": rules.text_of(name, 100) or actor, "priority": priority, "status": "open",
            "assignee": "", "device_id": "", "incident_id": "", "created_at": now,
            "created_by": actor, "updated_at": now, "due_at": rules.due_at(priority, now),
            "closed_at": None})
        return self._member_view(ticket)

    # ── SLA warnings ────────────────────────────────────────────────────────

    def sla_due(self) -> list[tuple[str, dict]]:
        """Warnings not sent yet, each marked as sent by this call."""
        if not (self.repo.ready() and self.repo.ready_more()):
            return []
        now = self._clock()
        found = []
        for ticket in self.repo.list_tickets(False, LIST_MAX):
            state = rules.sla_state(ticket, now)
            sent = ticket.get("sla_notified", "")
            if rules.SLA_RANK.get(state, 0) <= rules.SLA_RANK.get(sent, 0):
                continue
            if self.repo.mark_sla(ticket["ticket_id"], sent, state):
                found.append((f"sla_{state}", {
                    "ticket": ticket["ticket_id"], "title": ticket["title"],
                    "priority": ticket["priority"], "assignee": ticket["assignee"],
                    "due": ticket["due_at"].isoformat()}))
        return found
