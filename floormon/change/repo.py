"""Where change records live: memory (tests, the lab) or PostgreSQL (migration 202612050001)."""
from __future__ import annotations

import copy
import json
import threading
from datetime import datetime
from typing import Any


class Conflict(Exception):
    """The record changed since it was read."""


class MemoryRepo:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._docs: dict[str, dict] = {}

    def ready(self) -> bool:
        return True

    def insert(self, doc: dict) -> None:
        with self._lock:
            if doc["change_id"] in self._docs:
                raise Conflict()
            self._docs[doc["change_id"]] = copy.deepcopy(doc)

    def get(self, change_id: str) -> dict | None:
        with self._lock:
            doc = self._docs.get(change_id)
            return copy.deepcopy(doc) if doc else None

    def update(self, doc: dict, expected_rev: int) -> None:
        with self._lock:
            now = self._docs.get(doc["change_id"])
            if now is None or now["rev"] != expected_rev:
                raise Conflict()
            self._docs[doc["change_id"]] = copy.deepcopy(doc)

    def all(self) -> list[dict]:
        with self._lock:
            return [copy.deepcopy(d) for d in self._docs.values()]


class PgRepo:
    def __init__(self, pool: Any) -> None:
        self._pool = pool
        self._ready = False

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._pool.connection() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def ready(self) -> bool:
        if not self._ready:
            self._ready = bool(self._rows("SELECT to_regclass('fm_change') AS t")[0]["t"])
        return self._ready

    def insert(self, doc: dict) -> None:
        from psycopg.errors import UniqueViolation
        try:
            self._rows("INSERT INTO fm_change (change_id, rev, state, requester_sub, doc, created, updated) "
                       "VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s) RETURNING change_id",
                       (doc["change_id"], doc["rev"], doc["state"], doc["requester_sub"], json.dumps(doc),
                        datetime.fromisoformat(doc["created"]), datetime.fromisoformat(doc["updated"])))
        except UniqueViolation:
            raise Conflict() from None

    def get(self, change_id: str) -> dict | None:
        rows = self._rows("SELECT doc FROM fm_change WHERE change_id = %s", (change_id,))
        return rows[0]["doc"] if rows else None

    def update(self, doc: dict, expected_rev: int) -> None:
        done = self._rows("UPDATE fm_change SET rev = %s, state = %s, doc = %s::jsonb, updated = %s "
                          "WHERE change_id = %s AND rev = %s RETURNING change_id",
                          (doc["rev"], doc["state"], json.dumps(doc), datetime.fromisoformat(doc["updated"]),
                           doc["change_id"], expected_rev))
        if not done:
            raise Conflict()

    def all(self) -> list[dict]:
        return [r["doc"] for r in self._rows("SELECT doc FROM fm_change ORDER BY created DESC LIMIT 500")]
