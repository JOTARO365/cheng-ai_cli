"""Where tickets and work orders are kept: PostgreSQL, or memory for lab mode.

Rows are plain dicts.  Nothing is deleted.  Work orders carry a version so two
people editing the same one cannot silently overwrite each other.
"""
from __future__ import annotations

import copy
import threading
from typing import Any

TICKET_FIELDS = ("title", "detail", "reporter", "priority", "status", "assignee", "device_id",
                 "incident_id", "created_at", "created_by", "updated_at", "due_at", "closed_at")
TICKET_CHANGES = frozenset({"priority", "status", "assignee", "updated_at", "due_at", "closed_at",
                           "sla_notified"})
APPROVAL_FIELDS = ("wo_id", "step_index", "step_key", "device_id", "impact", "reason", "status",
                   "requested_by", "created_at", "expires_at")
APPROVAL_CHANGES = frozenset({"status", "expires_at", "decided_by", "decided_at", "decision_note",
                              "self_approved", "used_at"})
_OPEN_APPROVAL = ("pending", "approved")
PROPOSAL_FIELDS = ("ticket_id", "status", "verdict", "action", "body", "provider", "model",
                   "requested_by", "created_at")
PROPOSAL_CHANGES = frozenset({"status", "decided_by", "decided_at", "reply"})
ORDER_FIELDS = ("ticket_id", "status", "body", "created_at", "created_by", "updated_at",
                "closed_at")
ORDER_CHANGES = frozenset({"status", "body", "updated_at", "closed_at"})
_ENDED_ORDER = ("done", "cancelled")


class Duplicate(Exception):
    """The incident has a live ticket, or the ticket an unfinished work order."""


class MemoryRepo:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tickets: dict[int, dict] = {}
        self._orders: dict[int, dict] = {}
        self._approvals: dict[int, dict] = {}
        self._proposals: dict[int, dict] = {}

    def ready_triage(self) -> bool:
        return True

    def add_proposal(self, fields: dict) -> dict:
        with self._lock:
            if fields["status"] == "proposed" and any(
                    p["ticket_id"] == fields["ticket_id"] and p["status"] == "proposed"
                    for p in self._proposals.values()):
                raise Duplicate()
            number = len(self._proposals) + 1
            self._proposals[number] = {
                "triage_id": number, "decided_by": "", "decided_at": None, "reply": "",
                **{k: copy.deepcopy(fields[k]) for k in PROPOSAL_FIELDS}}
            return copy.deepcopy(self._proposals[number])

    def get_proposal(self, triage_id: int) -> dict | None:
        with self._lock:
            return copy.deepcopy(self._proposals.get(triage_id))

    def proposals_of(self, ticket_ids: list[int]) -> list[dict]:
        """Those not replaced by a newer one, newest first."""
        wanted = set(ticket_ids)
        with self._lock:
            rows = [copy.deepcopy(p) for p in self._proposals.values()
                    if p["ticket_id"] in wanted and p["status"] != "superseded"]
        rows.sort(key=lambda p: -p["triage_id"])
        return rows

    def rounds_of(self, ticket_id: int) -> list[dict]:
        """Every look at the ticket, replaced ones too, oldest first."""
        with self._lock:
            rows = [copy.deepcopy(p) for p in self._proposals.values() if p["ticket_id"] == ticket_id]
        rows.sort(key=lambda p: p["triage_id"])
        return rows

    def supersede_proposals(self, ticket_id: int) -> None:
        """A new look replaces the one that still waits; decided ones stay."""
        with self._lock:
            for row in self._proposals.values():
                if row["ticket_id"] == ticket_id and row["status"] == "proposed":
                    row["status"] = "superseded"

    def update_proposal(self, triage_id: int, was: str, changes: dict) -> dict | None:
        """None unless the proposal still has the status *was*."""
        if not set(changes) <= PROPOSAL_CHANGES:
            raise ValueError("columns_not_allowed")
        with self._lock:
            row = self._proposals.get(triage_id)
            if row is None or row["status"] != was:
                return None
            row.update(changes)
            return copy.deepcopy(row)

    def ready(self) -> bool:
        return True

    def ready_more(self) -> bool:
        return True

    def tickets_by(self, creator: str, limit: int) -> list[dict]:
        with self._lock:
            rows = [dict(t) for t in self._tickets.values() if t["created_by"] == creator]
        rows.sort(key=lambda t: -t["ticket_id"])
        return rows[:limit]

    def mark_sla(self, ticket_id: int, old: str, new: str) -> bool:
        """True if this call moved the mark; two watchers cannot both send."""
        with self._lock:
            row = self._tickets.get(ticket_id)
            if row is None or row.get("sla_notified", "") != old:
                return False
            row["sla_notified"] = new
            return True

    def add_approval(self, fields: dict) -> dict:
        with self._lock:
            if any(a["wo_id"] == fields["wo_id"] and a["step_index"] == fields["step_index"]
                   and a["status"] in _OPEN_APPROVAL for a in self._approvals.values()):
                raise Duplicate()
            number = len(self._approvals) + 1
            self._approvals[number] = {
                "approval_id": number, "decided_by": "", "decided_at": None, "decision_note": "",
                "self_approved": False, "used_at": None,
                **{k: fields[k] for k in APPROVAL_FIELDS}}
            return dict(self._approvals[number])

    def get_approval(self, approval_id: int) -> dict | None:
        with self._lock:
            row = self._approvals.get(approval_id)
            return dict(row) if row else None

    def list_approvals(self, limit: int, wo_id: int | None = None) -> list[dict]:
        """Newest first, those still in play before the rest."""
        with self._lock:
            rows = [dict(a) for a in self._approvals.values() if wo_id is None or a["wo_id"] == wo_id]
        rows.sort(key=lambda a: (a["status"] not in _OPEN_APPROVAL, -a["approval_id"]))
        return rows[:limit]

    def update_approval(self, approval_id: int, was: str, changes: dict) -> dict | None:
        """None unless the approval still has the status *was*."""
        if not set(changes) <= APPROVAL_CHANGES:
            raise ValueError("columns_not_allowed")
        with self._lock:
            row = self._approvals.get(approval_id)
            if row is None or row["status"] != was:
                return None
            row.update(changes)
            return dict(row)

    def _clash(self, row: dict, own: int = 0) -> bool:
        return bool(row["incident_id"]) and row["status"] != "cancelled" and any(
            t["incident_id"] == row["incident_id"] and t["status"] != "cancelled"
            and t["ticket_id"] != own for t in self._tickets.values())

    def add_ticket(self, fields: dict) -> dict:
        with self._lock:
            if self._clash(fields):
                raise Duplicate()
            number = len(self._tickets) + 1
            self._tickets[number] = {"ticket_id": number, **{k: fields[k] for k in TICKET_FIELDS}}
            return dict(self._tickets[number])

    def get_ticket(self, ticket_id: int) -> dict | None:
        with self._lock:
            row = self._tickets.get(ticket_id)
            return dict(row) if row else None

    def ticket_for_incident(self, incident_id: str) -> dict | None:
        with self._lock:
            return next((dict(t) for t in self._tickets.values()
                         if t["incident_id"] == incident_id and t["status"] != "cancelled"), None)

    def list_tickets(self, include_ended: bool, limit: int) -> list[dict]:
        with self._lock:
            rows = [dict(t) for t in self._tickets.values()
                    if include_ended or t["status"] not in ("done", "cancelled")]
        rows.sort(key=lambda t: (t["status"] in ("done", "cancelled"), t["due_at"]))
        return rows[:limit]

    def update_ticket(self, ticket_id: int, changes: dict) -> dict | None:
        if not set(changes) <= TICKET_CHANGES:
            raise ValueError("columns_not_allowed")
        with self._lock:
            row = self._tickets.get(ticket_id)
            if row is None:
                return None
            after = {**row, **changes}
            if self._clash(after, ticket_id):
                raise Duplicate()
            self._tickets[ticket_id] = after
            return dict(after)

    def add_order(self, fields: dict) -> dict:
        with self._lock:
            if any(o["ticket_id"] == fields["ticket_id"] and o["status"] not in _ENDED_ORDER
                   for o in self._orders.values()):
                raise Duplicate()
            number = len(self._orders) + 1
            self._orders[number] = {"wo_id": number, "version": 1,
                                    **{k: copy.deepcopy(fields[k]) for k in ORDER_FIELDS}}
            return copy.deepcopy(self._orders[number])

    def get_order(self, wo_id: int) -> dict | None:
        with self._lock:
            return copy.deepcopy(self._orders.get(wo_id))

    def list_orders(self, limit: int, ticket_id: int | None = None) -> list[dict]:
        with self._lock:
            rows = [copy.deepcopy(o) for o in self._orders.values()
                    if ticket_id is None or o["ticket_id"] == ticket_id]
        rows.sort(key=lambda o: (o["status"] in _ENDED_ORDER, -o["wo_id"]))
        return rows[:limit]

    def update_order(self, wo_id: int, version: int, changes: dict) -> dict | None:
        """None if someone else changed it since *version*."""
        if not set(changes) <= ORDER_CHANGES:
            raise ValueError("columns_not_allowed")
        with self._lock:
            row = self._orders.get(wo_id)
            if row is None or row["version"] != version:
                return None
            row.update(copy.deepcopy(changes), version=version + 1)
            return copy.deepcopy(row)


class PgRepo:
    def __init__(self, pool: Any) -> None:
        self._pool = pool
        self._ready = False
        self._ready_more = False
        self._ready_triage = False

    def ready_triage(self) -> bool:
        """Whether migration 202612010007 is applied.  Asked again until it is."""
        if not self._ready_triage:
            self._ready_triage = bool(self._rows(
                "SELECT to_regclass('fm_ticket_triage') AS t")[0]["t"])
        return self._ready_triage

    def add_proposal(self, fields: dict) -> dict:
        return self._insert("fm_ticket_triage", PROPOSAL_FIELDS, fields)

    def get_proposal(self, triage_id: int) -> dict | None:
        rows = self._rows("SELECT * FROM fm_ticket_triage WHERE triage_id = %s", (triage_id,))
        return rows[0] if rows else None

    def proposals_of(self, ticket_ids: list[int]) -> list[dict]:
        return self._rows(
            "SELECT * FROM fm_ticket_triage WHERE ticket_id = ANY(%s)"
            " AND status <> 'superseded' ORDER BY triage_id DESC", (list(ticket_ids),))

    def rounds_of(self, ticket_id: int) -> list[dict]:
        return self._rows("SELECT * FROM fm_ticket_triage WHERE ticket_id = %s ORDER BY triage_id",
                          (ticket_id,))

    def supersede_proposals(self, ticket_id: int) -> None:
        self._rows("UPDATE fm_ticket_triage SET status = 'superseded'"
                   " WHERE ticket_id = %s AND status = 'proposed' RETURNING triage_id",
                   (ticket_id,))

    def update_proposal(self, triage_id: int, was: str, changes: dict) -> dict | None:
        if not changes or not set(changes) <= PROPOSAL_CHANGES:
            raise ValueError("columns_not_allowed")
        sets = ", ".join(f"{name} = %s" for name in changes)
        rows = self._rows(
            f"UPDATE fm_ticket_triage SET {sets} WHERE triage_id = %s AND status = %s"  # column names are checked against a fixed set just above; values are parameters  # nosec B608
            " RETURNING *", (*changes.values(), triage_id, was))
        return rows[0] if rows else None

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._pool.connection() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def ready(self) -> bool:
        """Whether migration 202612010004 is applied.  Asked again until it is."""
        if not self._ready:
            found = self._rows("SELECT to_regclass('fm_ticket') AS t,"
                               " to_regclass('fm_work_order') AS w")[0]
            self._ready = bool(found["t"] and found["w"])
        return self._ready

    def ready_more(self) -> bool:
        """Whether migration 202612010005 is applied.  Asked again until it is."""
        if not self._ready_more:
            found = self._rows(
                "SELECT to_regclass('fm_work_approval') AS a, EXISTS (SELECT 1 FROM"
                " information_schema.columns WHERE table_name = 'fm_ticket'"
                " AND column_name = 'sla_notified') AS c")[0]
            self._ready_more = bool(found["a"] and found["c"])
        return self._ready_more

    def tickets_by(self, creator: str, limit: int) -> list[dict]:
        return self._rows("SELECT * FROM fm_ticket WHERE created_by = %s"
                          " ORDER BY ticket_id DESC LIMIT %s", (creator, limit))

    def mark_sla(self, ticket_id: int, old: str, new: str) -> bool:
        return bool(self._rows(
            "UPDATE fm_ticket SET sla_notified = %s WHERE ticket_id = %s AND sla_notified = %s"
            " RETURNING ticket_id", (new, ticket_id, old)))

    def add_approval(self, fields: dict) -> dict:
        return self._insert("fm_work_approval", APPROVAL_FIELDS, fields)

    def get_approval(self, approval_id: int) -> dict | None:
        rows = self._rows("SELECT * FROM fm_work_approval WHERE approval_id = %s", (approval_id,))
        return rows[0] if rows else None

    def list_approvals(self, limit: int, wo_id: int | None = None) -> list[dict]:
        return self._rows(
            "SELECT * FROM fm_work_approval WHERE %s::bigint IS NULL OR wo_id = %s"
            " ORDER BY status NOT IN ('pending', 'approved'), approval_id DESC LIMIT %s",
            (wo_id, wo_id, limit))

    def update_approval(self, approval_id: int, was: str, changes: dict) -> dict | None:
        if not changes or not set(changes) <= APPROVAL_CHANGES:
            raise ValueError("columns_not_allowed")
        sets = ", ".join(f"{name} = %s" for name in changes)
        rows = self._rows(
            f"UPDATE fm_work_approval SET {sets} WHERE approval_id = %s AND status = %s"  # column names are checked against a fixed set just above; values are parameters  # nosec B608
            " RETURNING *", (*changes.values(), approval_id, was))
        return rows[0] if rows else None

    def _insert(self, table: str, fields: tuple[str, ...], values: dict) -> dict:
        from psycopg.errors import UniqueViolation
        names = ", ".join(fields)                       # our own constants only
        marks = ", ".join(["%s"] * len(fields))
        try:
            return self._rows(f"INSERT INTO {table} ({names}) VALUES ({marks}) RETURNING *",  # column names are checked against a fixed set just above; values are parameters  # nosec B608
                              tuple(_adapt(values[f]) for f in fields))[0]
        except UniqueViolation:
            raise Duplicate() from None

    def add_ticket(self, fields: dict) -> dict:
        return self._insert("fm_ticket", TICKET_FIELDS, fields)

    def get_ticket(self, ticket_id: int) -> dict | None:
        rows = self._rows("SELECT * FROM fm_ticket WHERE ticket_id = %s", (ticket_id,))
        return rows[0] if rows else None

    def ticket_for_incident(self, incident_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM fm_ticket WHERE incident_id = %s"
                          " AND status <> 'cancelled'", (incident_id,))
        return rows[0] if rows else None

    def list_tickets(self, include_ended: bool, limit: int) -> list[dict]:
        return self._rows(
            "SELECT * FROM fm_ticket WHERE %s OR status NOT IN ('done', 'cancelled')"
            " ORDER BY status IN ('done', 'cancelled'), due_at LIMIT %s", (include_ended, limit))

    def update_ticket(self, ticket_id: int, changes: dict) -> dict | None:
        from psycopg.errors import UniqueViolation
        if not changes or not set(changes) <= TICKET_CHANGES:
            raise ValueError("columns_not_allowed")
        sets = ", ".join(f"{name} = %s" for name in changes)
        try:
            rows = self._rows(f"UPDATE fm_ticket SET {sets} WHERE ticket_id = %s RETURNING *",  # column names are checked against a fixed set just above; values are parameters  # nosec B608
                              (*changes.values(), ticket_id))
        except UniqueViolation:
            raise Duplicate() from None
        return rows[0] if rows else None

    def add_order(self, fields: dict) -> dict:
        return self._insert("fm_work_order", ORDER_FIELDS, fields)

    def get_order(self, wo_id: int) -> dict | None:
        rows = self._rows("SELECT * FROM fm_work_order WHERE wo_id = %s", (wo_id,))
        return rows[0] if rows else None

    def list_orders(self, limit: int, ticket_id: int | None = None) -> list[dict]:
        return self._rows(
            "SELECT * FROM fm_work_order WHERE %s::bigint IS NULL OR ticket_id = %s"
            " ORDER BY status IN ('done', 'cancelled'), wo_id DESC LIMIT %s",
            (ticket_id, ticket_id, limit))

    def update_order(self, wo_id: int, version: int, changes: dict) -> dict | None:
        if not changes or not set(changes) <= ORDER_CHANGES:
            raise ValueError("columns_not_allowed")
        sets = ", ".join(f"{name} = %s" for name in changes)
        rows = self._rows(
            f"UPDATE fm_work_order SET {sets}, version = version + 1"  # column names are checked against a fixed set just above; values are parameters  # nosec B608
            " WHERE wo_id = %s AND version = %s RETURNING *",
            (*(_adapt(v) for v in changes.values()), wo_id, version))
        return rows[0] if rows else None


def _adapt(value: Any) -> Any:
    if isinstance(value, dict):
        from psycopg.types.json import Jsonb
        return Jsonb(value)
    return value
