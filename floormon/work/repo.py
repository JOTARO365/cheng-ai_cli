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
TICKET_CHANGES = frozenset({"priority", "status", "assignee", "updated_at", "due_at", "closed_at"})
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

    def ready(self) -> bool:
        return True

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
        assert set(changes) <= TICKET_CHANGES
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
        assert set(changes) <= ORDER_CHANGES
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

    def _insert(self, table: str, fields: tuple[str, ...], values: dict) -> dict:
        from psycopg.errors import UniqueViolation
        names = ", ".join(fields)                       # our own constants only
        marks = ", ".join(["%s"] * len(fields))
        try:
            return self._rows(f"INSERT INTO {table} ({names}) VALUES ({marks}) RETURNING *",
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
        assert changes and set(changes) <= TICKET_CHANGES
        sets = ", ".join(f"{name} = %s" for name in changes)
        try:
            rows = self._rows(f"UPDATE fm_ticket SET {sets} WHERE ticket_id = %s RETURNING *",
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
        assert changes and set(changes) <= ORDER_CHANGES
        sets = ", ".join(f"{name} = %s" for name in changes)
        rows = self._rows(
            f"UPDATE fm_work_order SET {sets}, version = version + 1"
            " WHERE wo_id = %s AND version = %s RETURNING *",
            (*(_adapt(v) for v in changes.values()), wo_id, version))
        return rows[0] if rows else None


def _adapt(value: Any) -> Any:
    if isinstance(value, dict):
        from psycopg.types.json import Jsonb
        return Jsonb(value)
    return value
