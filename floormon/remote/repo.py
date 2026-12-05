"""Where computers and jobs are kept: PostgreSQL, or memory for lab mode.

Rows are plain dicts.  Nothing is deleted.  Changes of state are conditional on
the state they start from, so a job is approved once and taken once.
"""
from __future__ import annotations

import threading
from typing import Any

from floormon.work.repo import Duplicate

COMPUTER_FIELDS = ("name", "code_hash", "code_expires", "created_by", "created_at")
COMPUTER_CHANGES = frozenset({"code_hash", "code_expires", "token_hash", "hostname",
                              "enrolled_at", "last_seen", "revoked_at"})
JOB_FIELDS = ("ticket_id", "computer_id", "runbook", "script", "sha256", "reason", "status",
              "requested_by", "created_at", "expires_at")
JOB_CHANGES = frozenset({"status", "expires_at", "decided_by", "decided_at", "decision_note",
                         "self_approved", "claimed_at", "finished_at", "exit_code", "output"})
OPEN_JOB = ("pending", "approved", "running")


class MemoryRepo:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._computers: dict[int, dict] = {}
        self._jobs: dict[int, dict] = {}

    def ready(self) -> bool:
        return True

    # ── computers ───────────────────────────────────────────────────────────

    def add_computer(self, fields: dict) -> dict:
        with self._lock:
            if any(c["name"].lower() == fields["name"].lower() and c["revoked_at"] is None
                   for c in self._computers.values()):
                raise Duplicate()
            number = len(self._computers) + 1
            self._computers[number] = {
                "computer_id": number, "token_hash": "", "hostname": "", "enrolled_at": None,
                "last_seen": None, "revoked_at": None, **{k: fields[k] for k in COMPUTER_FIELDS}}
            return dict(self._computers[number])

    def get_computer(self, computer_id: int) -> dict | None:
        with self._lock:
            row = self._computers.get(computer_id)
            return dict(row) if row else None

    def list_computers(self) -> list[dict]:
        """Those in use, by name."""
        with self._lock:
            rows = [dict(c) for c in self._computers.values() if c["revoked_at"] is None]
        return sorted(rows, key=lambda c: c["name"].lower())

    def computer_by_token(self, token_hash: str) -> dict | None:
        with self._lock:
            return next((dict(c) for c in self._computers.values()
                         if token_hash and c["token_hash"] == token_hash
                         and c["revoked_at"] is None), None)

    def computer_by_code(self, code_hash: str) -> dict | None:
        with self._lock:
            return next((dict(c) for c in self._computers.values()
                         if code_hash and c["code_hash"] == code_hash
                         and c["revoked_at"] is None), None)

    def update_computer(self, computer_id: int, changes: dict,
                        code_was: str | None = None) -> dict | None:
        """With *code_was*, only while that registration code is still the one."""
        if not set(changes) <= COMPUTER_CHANGES:
            raise ValueError("columns_not_allowed")
        with self._lock:
            row = self._computers.get(computer_id)
            if row is None or (code_was is not None and row["code_hash"] != code_was):
                return None
            row.update(changes)
            return dict(row)

    # ── jobs ────────────────────────────────────────────────────────────────

    def add_job(self, fields: dict) -> dict:
        with self._lock:
            if any(j["computer_id"] == fields["computer_id"] and j["runbook"] == fields["runbook"]
                   and j["status"] in OPEN_JOB for j in self._jobs.values()):
                raise Duplicate()
            number = len(self._jobs) + 1
            self._jobs[number] = {
                "job_id": number, "decided_by": "", "decided_at": None, "decision_note": "",
                "self_approved": False, "claimed_at": None, "finished_at": None,
                "exit_code": None, "output": "", **{k: fields[k] for k in JOB_FIELDS}}
            return dict(self._jobs[number])

    def get_job(self, job_id: int) -> dict | None:
        with self._lock:
            row = self._jobs.get(job_id)
            return dict(row) if row else None

    def list_jobs(self, limit: int, *, ticket_id: int | None = None,
                  computer_id: int | None = None, open_only: bool = False) -> list[dict]:
        """Open ones first, then the newest."""
        with self._lock:
            rows = [dict(j) for j in self._jobs.values()
                    if (ticket_id is None or j["ticket_id"] == ticket_id)
                    and (computer_id is None or j["computer_id"] == computer_id)
                    and (not open_only or j["status"] in OPEN_JOB)]
        rows.sort(key=lambda j: (j["status"] not in OPEN_JOB, -j["job_id"]))
        return rows[:limit]

    def update_job(self, job_id: int, was: str, changes: dict) -> dict | None:
        """None unless the job still has the status *was*."""
        if not set(changes) <= JOB_CHANGES:
            raise ValueError("columns_not_allowed")
        with self._lock:
            row = self._jobs.get(job_id)
            if row is None or row["status"] != was:
                return None
            row.update(changes)
            return dict(row)


class PgRepo:
    def __init__(self, pool: Any) -> None:
        self._pool = pool
        self._ready = False

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._pool.connection() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def _one(self, sql: str, params: tuple = ()) -> dict | None:
        rows = self._rows(sql, params)
        return rows[0] if rows else None

    def ready(self) -> bool:
        """Whether migration 202612010008 is applied.  Asked again until it is."""
        if not self._ready:
            self._ready = bool(self._rows("SELECT to_regclass('fm_job') AS t")[0]["t"])
        return self._ready

    def _insert(self, table: str, fields: tuple[str, ...], values: dict) -> dict:
        from psycopg.errors import UniqueViolation
        names = ", ".join(fields)                       # our own constants only
        marks = ", ".join(["%s"] * len(fields))
        try:
            return self._rows(f"INSERT INTO {table} ({names}) VALUES ({marks}) RETURNING *",  # column names are checked against a fixed set just above; values are parameters  # nosec B608
                              tuple(values[f] for f in fields))[0]
        except UniqueViolation:
            raise Duplicate() from None

    def add_computer(self, fields: dict) -> dict:
        return self._insert("fm_computer", COMPUTER_FIELDS, fields)

    def get_computer(self, computer_id: int) -> dict | None:
        return self._one("SELECT * FROM fm_computer WHERE computer_id = %s", (computer_id,))

    def list_computers(self) -> list[dict]:
        return self._rows("SELECT * FROM fm_computer WHERE revoked_at IS NULL ORDER BY lower(name)")

    def computer_by_token(self, token_hash: str) -> dict | None:
        if not token_hash:
            return None
        return self._one("SELECT * FROM fm_computer WHERE token_hash = %s AND revoked_at IS NULL",
                         (token_hash,))

    def computer_by_code(self, code_hash: str) -> dict | None:
        if not code_hash:
            return None
        return self._one("SELECT * FROM fm_computer WHERE code_hash = %s AND revoked_at IS NULL",
                         (code_hash,))

    def update_computer(self, computer_id: int, changes: dict,
                        code_was: str | None = None) -> dict | None:
        if not changes or not set(changes) <= COMPUTER_CHANGES:
            raise ValueError("columns_not_allowed")
        sets = ", ".join(f"{name} = %s" for name in changes)
        guard, extra = (" AND code_hash = %s", (code_was,)) if code_was is not None else ("", ())
        return self._one(f"UPDATE fm_computer SET {sets} WHERE computer_id = %s{guard}"  # column names are checked against a fixed set just above; values are parameters  # nosec B608
                         " RETURNING *", (*changes.values(), computer_id, *extra))

    def add_job(self, fields: dict) -> dict:
        return self._insert("fm_job", JOB_FIELDS, fields)

    def get_job(self, job_id: int) -> dict | None:
        return self._one("SELECT * FROM fm_job WHERE job_id = %s", (job_id,))

    def list_jobs(self, limit: int, *, ticket_id: int | None = None,
                  computer_id: int | None = None, open_only: bool = False) -> list[dict]:
        return self._rows(
            "SELECT * FROM fm_job WHERE (%s::bigint IS NULL OR ticket_id = %s)"
            " AND (%s::bigint IS NULL OR computer_id = %s)"
            " AND (NOT %s OR status IN ('pending', 'approved', 'running'))"
            " ORDER BY status NOT IN ('pending', 'approved', 'running'), job_id DESC LIMIT %s",
            (ticket_id, ticket_id, computer_id, computer_id, open_only, limit))

    def update_job(self, job_id: int, was: str, changes: dict) -> dict | None:
        if not changes or not set(changes) <= JOB_CHANGES:
            raise ValueError("columns_not_allowed")
        sets = ", ".join(f"{name} = %s" for name in changes)
        return self._one(f"UPDATE fm_job SET {sets} WHERE job_id = %s AND status = %s RETURNING *",  # column names are checked against a fixed set just above; values are parameters  # nosec B608
                         (*changes.values(), job_id, was))
