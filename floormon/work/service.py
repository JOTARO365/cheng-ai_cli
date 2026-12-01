"""The rules for opening and moving tickets and work orders.

*devices* is a function returning the monitored devices (monitor_api rows) and
*links* one returning the recorded connections, so a work order can say where to
go, what depends on the device and whether it answers right now.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from floormon.work import rules
from floormon.work.repo import Duplicate
from floormon.work.rules import WorkError

LIST_MAX = 300


def _now() -> datetime:
    return datetime.now(timezone.utc)


class WorkService:
    def __init__(self, repo: Any, *, devices: Callable[[], list[dict]],
                 links: Callable[[], list[dict]], incident: Callable[[str], Any],
                 people: Callable[[], list[dict]] | None = None,
                 clock: Callable[[], datetime] = _now) -> None:
        self.repo = repo
        self._devices = devices
        self._links = links
        self._incident = incident
        self._people = people
        self._clock = clock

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
        return [{**self.shown(t), "wo_id": orders.get(t["ticket_id"])}
                for t in self.repo.list_tickets(include_ended, LIST_MAX)]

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
        return {**order, "device_status": device["status"] if device else ""}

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
        if what == "step":
            self._tick(actor, body, data["step"], data.get("confirm") is True)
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
        if after["status"] == "done":
            self.repo.update_ticket(order["ticket_id"], {
                "status": "done", "closed_at": changes["closed_at"],
                "updated_at": changes["updated_at"]})
        return self._with_state(after), what

    def _tick(self, actor: str, body: dict, step: object, confirmed: bool) -> None:
        if not isinstance(step, dict) or not isinstance(step.get("done"), bool):
            raise WorkError("bad_request")
        index = step.get("index")
        if type(index) is not int or not 0 <= index < len(body["steps"]):
            raise WorkError("bad_request")
        item = body["steps"][index]
        if step["done"] and item["risk"] and not confirmed:
            raise WorkError("approval_needed", 409)
        item.update(done=step["done"], by=actor if step["done"] else "",
                    at=self._clock().isoformat() if step["done"] else "")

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
