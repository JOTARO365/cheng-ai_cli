"""floormon/store/pg_store.py — PostgreSQL Store (psycopg3, sync).

Implements the Store protocol PLUS FM-specific methods
(device status, incidents, leases, audit hash chain).

Connection: psycopg3 ConnectionPool (psycopg_pool).
Caller passes DSN; pool size is small by default (dev machine has 8 GB RAM).

WHY sync not async: see docs/STORE_DESIGN.md §2.
Callers inside asyncio use asyncio.to_thread() to avoid blocking the event loop.

Usage:
    store = PgStore.from_dsn("postgresql://fm_control:pw@127.0.0.1:5432/vissanix_uat")
    store.upsert_device_status("ap-meeting-1", "DOWN", datetime.now(UTC), "ping timeout")

"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

try:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool
    _PSYCOPG3_AVAILABLE = True
except ImportError:
    _PSYCOPG3_AVAILABLE = False

from storage.db import NodeState  # shared value object
from floormon.store.models import AuditEntry, DeviceStatus, Incident

UTC = timezone.utc

# Device removed from monitoring.  The row is kept and hidden: the application
# role has no DELETE on fm_status and does not need it.
_REMOVED = "REMOVED"

CONNECT_TIMEOUT_SEC = 3          # open one server connection
STATEMENT_TIMEOUT_MS = 3000      # one query
POOL_TIMEOUT_SEC = 3.0           # wait for a free connection

_MISSING_MSG = (
    "psycopg3 is not installed. "
    "Run: .venv\\Scripts\\pip.exe install \"psycopg[binary,pool]\""
)


def _require_psycopg3() -> None:
    """Raise ImportError with a clear message if psycopg3 is absent."""
    if not _PSYCOPG3_AVAILABLE:
        raise ImportError(_MISSING_MSG)


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _hash_audit_row(
    prev_hash: str | None,
    event_ts: str,
    actor: str,
    action: str,
    detail_json: str,
) -> str:
    """SHA-256 of concatenated fields (UTF-8). prev_hash=None → empty string."""
    # WHY concatenate with || separator: makes each field boundary distinct.
    parts = "||".join([prev_hash or "", event_ts, actor, action, detail_json])
    return hashlib.sha256(parts.encode()).hexdigest()


class PgStore:
    """PostgreSQL-backed Store for CHENG Floor Monitor.

    Thread-safe: ConnectionPool manages concurrent access.
    Not re-entrant: do not call from async code directly — use asyncio.to_thread().
    """

    def __init__(
        self, pool: "ConnectionPool", audit_pool: "ConnectionPool | None" = None
    ) -> None:
        _require_psycopg3()
        self._pool = pool
        # fm_audit may only be inserted by its own role (the app role can read it).
        self._audit_pool = audit_pool
        self._audit_lock = threading.Lock()

    @classmethod
    def from_dsn(
        cls, dsn: str, min_size: int = 1, max_size: int = 5, audit_dsn: str | None = None
    ) -> "PgStore":
        """Create a PgStore from a libpq DSN string.

        audit_dsn: connection that inserts into fm_audit (role fm_audit_writer).
        """
        _require_psycopg3()

        def _configure(conn: "psycopg.Connection") -> None:
            # WHY configure callback not kwargs_connect: psycopg_pool's configure
            # callback runs after each new connection is opened, letting us set
            # row_factory on the connection object. Without this, fetchone()/fetchall()
            # return plain tuples; dict_row makes every cursor return {col: value} dicts.
            conn.row_factory = dict_row

        # WHY short timeouts and a check: the analyzer calls the store from the
        # event loop, and a restarted server leaves dead connections in the pool.
        def _pool(conninfo: str, low: int, high: int) -> "ConnectionPool":
            options = f"-c statement_timeout={STATEMENT_TIMEOUT_MS}"
            given = psycopg.conninfo.conninfo_to_dict(conninfo).get("options")
            if given:                       # keep options already in the DSN
                options = f"{given} {options}"
            return ConnectionPool(
                conninfo, min_size=low, max_size=high, open=True, configure=_configure,
                timeout=POOL_TIMEOUT_SEC, check=ConnectionPool.check_connection,
                kwargs={"connect_timeout": CONNECT_TIMEOUT_SEC, "options": options},
            )

        return cls(_pool(dsn, min_size, max_size),
                   _pool(audit_dsn, 1, 2) if audit_dsn else None)

    @property
    def pool(self) -> "ConnectionPool":
        """The app role's pool, for repositories that keep their own tables."""
        return self._pool

    def wait_ready(self, timeout: float = 8.0) -> None:
        """Raise psycopg_pool.PoolTimeout if no connection can be opened."""
        self._pool.wait(timeout=timeout)

    def close(self) -> None:
        """Close the connection pool. Call when shutting down."""
        self._pool.close()
        if self._audit_pool is not None:
            self._audit_pool.close()

    # ── Store protocol: node / event / alert ────────────────────────────────

    def get_node(self, host: str) -> NodeState | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM nodes WHERE host = %s", (host,)
            ).fetchone()
        if row is None:
            return None
        return NodeState(
            host=row["host"],
            status=row["status"],
            latency_ms=row["latency_ms"],
            consecutive_fails=row["consecutive_fails"],
            last_seen=row["last_seen"],
            last_checked=row["last_checked"],
        )

    def list_nodes(self, status: str | None = None) -> list[NodeState]:
        sql = "SELECT * FROM nodes"
        params: tuple[Any, ...] = ()
        if status is not None:
            sql += " WHERE status = %s"
            params = (status,)
        sql += " ORDER BY host"
        with self._pool.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            NodeState(
                host=r["host"],
                status=r["status"],
                latency_ms=r["latency_ms"],
                consecutive_fails=r["consecutive_fails"],
                last_seen=r["last_seen"],
                last_checked=r["last_checked"],
            )
            for r in rows
        ]

    def upsert_node(
        self,
        host: str,
        status: str,
        latency_ms: float | None,
        consecutive_fails: int,
        last_seen: str | None,
    ) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO nodes (host, status, latency_ms, consecutive_fails,
                                   last_seen, last_checked)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (host) DO UPDATE SET
                    status            = EXCLUDED.status,
                    latency_ms        = EXCLUDED.latency_ms,
                    consecutive_fails = EXCLUDED.consecutive_fails,
                    last_seen         = EXCLUDED.last_seen,
                    last_checked      = EXCLUDED.last_checked
                """,
                (host, status, latency_ms, consecutive_fails, last_seen, _utcnow_iso()),
            )

    def record_event(
        self,
        source: str,
        kind: str,
        severity: str,
        message: str,
        host: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> int:
        data_json = json.dumps(data, ensure_ascii=False, default=str) if data else None
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO events (ts, source, kind, severity, host, message, data)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (_utcnow_iso(), source, kind, severity, host, message, data_json),
            ).fetchone()
        return int(row["id"])

    def record_alert(self, severity: str, title: str, body: str) -> int:
        with self._pool.connection() as conn:
            row = conn.execute(
                "INSERT INTO alerts (ts, severity, title, body) VALUES (%s, %s, %s, %s) RETURNING id",
                (_utcnow_iso(), severity, title, body),
            ).fetchone()
        return int(row["id"])

    # ── FM-specific: device status ───────────────────────────────────────────

    def upsert_device_status(
        self, device_id: str, status: str, since: datetime, detail: str | None = None
    ) -> None:
        """Update fm_status and append to fm_status_history."""
        with self._pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO fm_status (device_id, status, since, detail)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (device_id) DO UPDATE SET
                    status = EXCLUDED.status,
                    since  = EXCLUDED.since,
                    detail = EXCLUDED.detail
                """,
                (device_id, status, since, detail),
            )
            conn.execute(
                """
                INSERT INTO fm_status_history (device_id, status, since, detail)
                VALUES (%s, %s, %s, %s)
                """,
                (device_id, status, since, detail),
            )

    def get_device_status(self, device_id: str) -> DeviceStatus | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT device_id, status, since, detail FROM fm_status"
                " WHERE device_id = %s AND status <> %s",
                (device_id, _REMOVED),
            ).fetchone()
        if row is None:
            return None
        return DeviceStatus(
            device_id=row["device_id"],
            status=row["status"],
            since=row["since"],
            detail=row["detail"],
        )

    def list_device_statuses(self) -> list[DeviceStatus]:
        """Return all current device statuses ordered by device_id (FX-75).

        WHY this method: the WS snapshot sent to a new subscriber must carry
        current statuses so a late-joining viewer sees the actual state.
        Without this, snapshot.statuses is always [] and the viewer shows
        green for every device even when outages are ongoing.
        """
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT device_id, status, since, detail FROM fm_status"
                " WHERE status <> %s ORDER BY device_id",
                (_REMOVED,),
            ).fetchall()
        return [
            DeviceStatus(
                device_id=r["device_id"],
                status=r["status"],
                since=r["since"],
                detail=r["detail"],
            )
            for r in rows
        ]

    def delete_device_status(self, device_id: str) -> None:
        """Hide the status of a device that is no longer monitored."""
        with self._pool.connection() as conn:
            conn.execute(
                "UPDATE fm_status SET status = %s, since = now(), detail = NULL"
                " WHERE device_id = %s",
                (_REMOVED, device_id),
            )

    # ── FM-specific: outbox (alerts that must not be lost) ───────────────

    def outbox_add(self, kind: str, payload: dict) -> int:
        with self._pool.connection() as conn:
            row = conn.execute(
                "INSERT INTO fm_outbox (kind, payload) VALUES (%s, %s::jsonb) RETURNING id",
                (kind, json.dumps(payload, ensure_ascii=False, default=str)),
            ).fetchone()
        return int(row["id"])

    def outbox_due(self, kind: str, limit: int = 50) -> list[dict]:
        """Unsent rows whose retry time has come, oldest first."""
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT id, payload, attempts, created_at FROM fm_outbox"
                " WHERE kind = %s AND sent_at IS NULL AND next_retry <= now()"
                " ORDER BY id LIMIT %s",
                (kind, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def outbox_mark_sent(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._pool.connection() as conn:
            conn.execute("UPDATE fm_outbox SET sent_at = now() WHERE id = ANY(%s)", (list(ids),))

    def outbox_retry(self, ids: list[int], delay_sec: float) -> None:
        if not ids:
            return
        with self._pool.connection() as conn:
            conn.execute(
                "UPDATE fm_outbox SET attempts = attempts + 1,"
                " next_retry = now() + make_interval(secs => %s) WHERE id = ANY(%s)",
                (float(delay_sec), list(ids)),
            )

    def outbox_pending(self, kind: str) -> int:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT count(*) AS n FROM fm_outbox WHERE kind = %s AND sent_at IS NULL",
                (kind,),
            ).fetchone()
        return int(row["n"])

    # ── FM-specific: incidents ───────────────────────────────────────────────

    def open_incident(
        self,
        summary: str,
        affected: list[str],
        root_device_id: str | None = None,
        probable_cause: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> UUID:
        """Insert a new open incident; return its UUID."""
        detail_json = json.dumps(detail, ensure_ascii=False) if detail else None
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO fm_incident
                    (root_device_id, affected, status, summary, probable_cause, detail)
                VALUES (%s, %s, 'open', %s, %s, %s)
                RETURNING incident_id
                """,
                (root_device_id, affected, summary, probable_cause, detail_json),
            ).fetchone()
        return row["incident_id"]

    def update_incident(
        self,
        incident_id: UUID,
        *,
        status: str | None = None,
        summary: str | None = None,
        probable_cause: str | None = None,
    ) -> None:
        """Partial update of a mutable incident field."""
        sets: list[str] = []
        params: list[Any] = []
        if status is not None:
            sets.append("status = %s")
            params.append(status)
            if status == "acknowledged":
                sets.append("acknowledged_at = now()")
            elif status == "closed":
                sets.append("closed_at = now()")
        if summary is not None:
            sets.append("summary = %s")
            params.append(summary)
        if probable_cause is not None:
            sets.append("probable_cause = %s")
            params.append(probable_cause)
        if not sets:
            return
        params.append(str(incident_id))
        sql = f"UPDATE fm_incident SET {', '.join(sets)} WHERE incident_id = %s"  # the SET fragments are fixed text built in this function; values are parameters  # nosec B608
        with self._pool.connection() as conn:
            conn.execute(sql, params)

    def get_incident(self, incident_id: UUID) -> Incident | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM fm_incident WHERE incident_id = %s",
                (str(incident_id),),
            ).fetchone()
        if row is None:
            return None
        return Incident(
            incident_id=row["incident_id"],
            root_device_id=row["root_device_id"],
            affected=list(row["affected"] or []),
            status=row["status"],
            summary=row["summary"],
            probable_cause=row["probable_cause"],
            opened_at=row["opened_at"],
            acknowledged_at=row["acknowledged_at"],
            closed_at=row["closed_at"],
            detail=row["detail"],
        )

    def list_incidents(self, status: str | None = None, limit: int = 50) -> list[Incident]:
        sql = "SELECT * FROM fm_incident"
        params: list[Any] = []
        if status is not None:
            sql += " WHERE status = %s"
            params.append(status)
        sql += " ORDER BY opened_at DESC LIMIT %s"
        params.append(limit)
        with self._pool.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            Incident(
                incident_id=r["incident_id"],
                root_device_id=r["root_device_id"],
                affected=list(r["affected"] or []),
                status=r["status"],
                summary=r["summary"],
                probable_cause=r["probable_cause"],
                opened_at=r["opened_at"],
                acknowledged_at=r["acknowledged_at"],
                closed_at=r["closed_at"],
                detail=r["detail"],
            )
            for r in rows
        ]

    # ── FM-specific: lease (compare-and-set) ────────────────────────────────

    def acquire_lease(
        self, resource: str, holder: str, ttl_seconds: int = 60
    ) -> bool:
        """Acquire or renew lease. Returns True on success, False if held by another."""
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO fm_lease (resource, holder, expires_ts)
                VALUES (%s, %s, now() + (%s || ' seconds')::interval)
                ON CONFLICT (resource) DO UPDATE
                    SET holder       = EXCLUDED.holder,
                        expires_ts   = EXCLUDED.expires_ts,
                        heartbeat_ts = now()
                    WHERE fm_lease.expires_ts < now()
                       OR fm_lease.holder = EXCLUDED.holder
                RETURNING resource
                """,
                (resource, holder, str(ttl_seconds)),
            ).fetchone()
        return row is not None

    def release_lease(self, resource: str, holder: str) -> None:
        """Release a lease only if held by holder (safe no-op otherwise)."""
        with self._pool.connection() as conn:
            conn.execute(
                "DELETE FROM fm_lease WHERE resource = %s AND holder = %s",
                (resource, holder),
            )

    # ── FM-specific: audit hash chain ───────────────────────────────────────

    def write_audit(
        self, actor: str, action: str, detail: dict[str, Any] | None = None
    ) -> None:
        """Append one row to fm_audit maintaining the hash chain.

        Reads the current head row_hash inside the same transaction to ensure
        the chain is consistent under sequential writes.
        """
        # WHY sort_keys=True: jsonb roundtrip through PostgreSQL may reorder dict keys;
        # canonical JSON (sorted keys) makes the hash reproducible on verify.
        detail_json = (
            json.dumps(detail, ensure_ascii=False, default=str, sort_keys=True)
            if detail else "null"
        )
        # One writer at a time in this process, or two rows could share a predecessor.
        with self._audit_lock:
            with self._pool.connection() as conn:
                prev = conn.execute(
                    "SELECT row_hash FROM fm_audit ORDER BY id DESC LIMIT 1"
                ).fetchone()
            prev_hash: str | None = prev["row_hash"] if prev else None
            ts = datetime.now(UTC).isoformat(timespec="microseconds")
            row_hash = _hash_audit_row(prev_hash, ts, actor, action, detail_json)
            with (self._audit_pool or self._pool).connection() as conn:
                conn.execute(
                    """
                    INSERT INTO fm_audit (event_ts, actor, action, detail, prev_hash, row_hash)
                    VALUES (%s, %s, %s, %s::jsonb, %s, %s)
                    """,
                    (ts, actor, action, detail_json, prev_hash, row_hash),
                )

    def list_audit(self, limit: int = 100) -> list[AuditEntry]:
        """Newest rows first."""
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT id, event_ts, actor, action, detail, prev_hash, row_hash "
                "FROM fm_audit ORDER BY id DESC LIMIT %s",
                (limit,),
            ).fetchall()
        return [AuditEntry(**r) for r in rows]

    def audit_head(self) -> tuple[int, str] | None:
        """(id, row_hash) of the newest audit row, for pinning outside the database (T-36)."""
        with self._pool.connection() as conn:
            row = conn.execute("SELECT id, row_hash FROM fm_audit ORDER BY id DESC LIMIT 1").fetchone()
        return (int(row["id"]), str(row["row_hash"])) if row else None

    def audit_hash_at(self, row_id: int) -> str | None:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT row_hash FROM fm_audit WHERE id = %s", (int(row_id),)).fetchone()
        return str(row["row_hash"]) if row else None

    def verify_audit_chain(self, limit: int = 1000) -> bool:
        """Walk the last ``limit`` rows and confirm prev_hash linkage. Returns True if intact."""
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT id, event_ts, actor, action, detail, prev_hash, row_hash "
                "FROM fm_audit ORDER BY id DESC LIMIT %s",
                (limit,),
            ).fetchall()
        if not rows:
            return True
        # Walk from oldest to newest (reverse since we fetched DESC).
        ordered = list(reversed(rows))
        for i, row in enumerate(ordered):
            # WHY isoformat not str(): str(datetime) uses a space separator ("2026-11-26 10:30…")
            # but write_audit used isoformat ("2026-11-26T10:30…") — must match exactly.
            # WHY sort_keys=True: must match write_audit's canonical JSON representation.
            # The server session may use another time zone; the hash was made in UTC.
            ts_str = row["event_ts"].astimezone(UTC).isoformat(timespec="microseconds")
            detail_json = (
                json.dumps(row["detail"], ensure_ascii=False, default=str, sort_keys=True)
                if row["detail"] else "null"
            )
            expected_hash = _hash_audit_row(
                # The oldest row fetched may have predecessors outside the window.
                ordered[i - 1]["row_hash"] if i > 0 else row["prev_hash"],
                ts_str,
                row["actor"],
                row["action"],
                detail_json,
            )
            if expected_hash != row["row_hash"]:
                return False
        return True
