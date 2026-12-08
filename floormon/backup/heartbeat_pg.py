"""Keeps the backup heartbeat history in PostgreSQL (T-45).  The logic stays in heartbeat.py; this only reads the last 50 rows per job at start and writes each new
report.  A repeated report of the same moment is ignored by the database (primary key)."""
from __future__ import annotations

from datetime import datetime
from typing import Any


class PgHeartbeatStore:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def ready(self) -> bool:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT to_regclass('fm_backup_heartbeat') AS a, to_regclass('fm_restore_test') AS b").fetchone()
        return bool(row and (row["a"] if isinstance(row, dict) else row[0]) and (row["b"] if isinstance(row, dict) else row[1]))

    def save_run(self, name: str, at: datetime, size: int, ok: bool) -> None:
        with self._pool.connection() as conn:
            conn.execute("INSERT INTO fm_backup_heartbeat (job, at, size, ok) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING", (name, at, size, ok))

    def save_restore(self, at: datetime, passed: bool) -> None:
        with self._pool.connection() as conn:
            conn.execute("INSERT INTO fm_restore_test (at, passed) VALUES (%s, %s) ON CONFLICT DO NOTHING", (at, passed))

    def load_runs(self, name: str) -> list[tuple[datetime, int, bool]]:
        with self._pool.connection() as conn:
            rows = conn.execute("SELECT at, size, ok FROM fm_backup_heartbeat WHERE job = %s ORDER BY at DESC LIMIT 50", (name,)).fetchall()
        return sorted((r["at"], int(r["size"]), bool(r["ok"])) if isinstance(r, dict) else (r[0], int(r[1]), bool(r[2])) for r in rows)

    def load_restores(self) -> list[tuple[datetime, bool]]:
        with self._pool.connection() as conn:
            rows = conn.execute("SELECT at, passed FROM fm_restore_test ORDER BY at DESC LIMIT 50").fetchall()
        return sorted((r["at"], bool(r["passed"])) if isinstance(r, dict) else (r[0], bool(r[1])) for r in rows)
