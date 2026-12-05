"""Where approvals are kept: in memory (tests, the lab) or in PostgreSQL (migration 202612020001).

The one thing both must do the same way: ``claim`` marks an approval used in a single step, so that
of two requests that arrive together only one can win.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Any


class Duplicate(Exception):
    """An id or a nonce was already there."""


FIELDS = ("approval_id", "action_type", "args_canonical", "args_hash", "requester_sub", "requester_kind",
          "risk", "approvers", "target_ref", "created", "expires", "rejected_by", "rejected_ts", "used_ts",
          "nonce")
STATES = ("executing", "done", "failed", "unknown")


class MemoryRepo:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rows: dict[str, dict] = {}
        self._results: list[dict] = []

    def ready(self) -> bool:
        return True

    def insert(self, row: dict) -> dict:
        with self._lock:
            if row["approval_id"] in self._rows or any(r["nonce"] == row["nonce"] for r in self._rows.values()):
                raise Duplicate()
            self._rows[row["approval_id"]] = {**row, "approvers": list(row["approvers"])}
            return self.get(row["approval_id"])

    def get(self, approval_id: str) -> dict | None:
        with self._lock:
            row = self._rows.get(approval_id)
            return {**row, "approvers": [dict(a) for a in row["approvers"]]} if row else None

    def add_approver(self, approval_id: str, approver: dict, now: datetime) -> bool:
        """Append one approver while the approval is open: not used, not rejected, not expired."""
        with self._lock:
            row = self._rows.get(approval_id)
            if (row is None or row["used_ts"] is not None or row["rejected_ts"] is not None
                    or row["expires"] <= now or any(a["sub"] == approver["sub"] for a in row["approvers"])):
                return False
            row["approvers"].append(dict(approver))
            return True

    def reject(self, approval_id: str, who: str, now: datetime) -> bool:
        with self._lock:
            row = self._rows.get(approval_id)
            if row is None or row["used_ts"] is not None or row["rejected_ts"] is not None:
                return False
            row["rejected_by"], row["rejected_ts"] = who, now
            return True

    def claim(self, approval_id: str, now: datetime) -> dict | None:
        """Set ``used_ts`` if, and only if, it is still unset, not rejected and not expired."""
        with self._lock:
            row = self._rows.get(approval_id)
            if row is None or row["used_ts"] is not None or row["rejected_ts"] is not None or row["expires"] <= now:
                return None
            row["used_ts"] = now
            return self.get(approval_id)

    def count_since(self, requester_sub: str, risk: str, since: datetime) -> int:
        with self._lock:
            return sum(r["requester_sub"] == requester_sub and r["risk"] == risk and r["created"] >= since
                       for r in self._rows.values())

    def add_result(self, approval_id: str, state: str, now: datetime, note: str = "") -> None:
        with self._lock:
            self._results.append({"approval_id": approval_id, "state": state, "ts": now, "note": note[:500]})

    def results(self, approval_id: str) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._results if r["approval_id"] == approval_id]

    def recent(self, limit: int) -> list[dict]:
        """Newest first."""
        with self._lock:
            rows = sorted(self._rows.values(), key=lambda r: r["created"], reverse=True)[:limit]
            return [{**r, "approvers": [dict(a) for a in r["approvers"]]} for r in rows]


class PgRepo:
    """The same, on the tables of migration 202612020001.  Written against that file; it has not
    been run against a database yet."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool
        self._ready = False

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._pool.connection() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def ready(self) -> bool:
        if not self._ready:
            self._ready = bool(self._rows("SELECT to_regclass('fm_approval') AS t")[0]["t"])
        return self._ready

    def insert(self, row: dict) -> dict:
        from psycopg.errors import UniqueViolation
        names = ", ".join(FIELDS)                       # our own constants only
        marks = ", ".join(["%s"] * len(FIELDS))
        values = tuple(json.dumps(row[f]) if f == "approvers" else row[f] for f in FIELDS)
        try:
            return self._rows(f"INSERT INTO fm_approval ({names}) VALUES ({marks}) RETURNING *", values)[0]  # column names are the FIELDS constants; values are parameters  # nosec B608
        except UniqueViolation:
            raise Duplicate() from None

    def get(self, approval_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM fm_approval WHERE approval_id = %s", (approval_id,))
        return rows[0] if rows else None

    def add_approver(self, approval_id: str, approver: dict, now: datetime) -> bool:
        return bool(self._rows(
            """UPDATE fm_approval SET approvers = approvers || %s::jsonb
               WHERE approval_id = %s AND used_ts IS NULL AND rejected_ts IS NULL AND expires > %s
                 AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(approvers) a WHERE a->>'sub' = %s)
               RETURNING approval_id""",
            (json.dumps([approver]), approval_id, now, approver["sub"])))

    def reject(self, approval_id: str, who: str, now: datetime) -> bool:
        return bool(self._rows(
            """UPDATE fm_approval SET rejected_by = %s, rejected_ts = %s
               WHERE approval_id = %s AND used_ts IS NULL AND rejected_ts IS NULL RETURNING approval_id""",
            (who, now, approval_id)))

    def claim(self, approval_id: str, now: datetime) -> dict | None:
        rows = self._rows(
            """UPDATE fm_approval SET used_ts = %s
               WHERE approval_id = %s AND used_ts IS NULL AND rejected_ts IS NULL AND expires > %s
               RETURNING *""", (now, approval_id, now))
        return rows[0] if rows else None

    def count_since(self, requester_sub: str, risk: str, since: datetime) -> int:
        return self._rows("SELECT count(*) AS n FROM fm_approval WHERE requester_sub = %s AND risk = %s AND created >= %s",
                          (requester_sub, risk, since))[0]["n"]

    def add_result(self, approval_id: str, state: str, now: datetime, note: str = "") -> None:
        self._rows("INSERT INTO fm_approval_result (approval_id, state, ts, note) VALUES (%s, %s, %s, %s) RETURNING result_id",
                   (approval_id, state, now, note[:500]))

    def results(self, approval_id: str) -> list[dict]:
        return self._rows("SELECT * FROM fm_approval_result WHERE approval_id = %s ORDER BY result_id", (approval_id,))

    def recent(self, limit: int) -> list[dict]:
        return self._rows("SELECT * FROM fm_approval ORDER BY created DESC LIMIT %s", (int(limit),))
