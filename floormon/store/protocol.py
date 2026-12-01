"""floormon/store/protocol.py — Store Protocol (typing.Protocol).

Defines the minimum interface that RuleEngine and check_node need so either
the existing SQLite Database (storage/db.py) or the new PostgreSQL PgStore
can be passed without changing the callers (§5.27, T-02).

WHY typing.Protocol not ABC: structural subtyping lets storage/db.Database
satisfy the protocol without modifying it (can't touch that file — T-02 scope).
"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from storage.db import NodeState  # re-export so callers import from one place


@runtime_checkable
class Store(Protocol):
    """Minimum storage interface for RuleEngine / check_node compatibility.

    Both ``storage.db.Database`` (SQLite, sync) and ``floormon.store.pg_store.PgStore``
    (PostgreSQL, sync via thread) satisfy this protocol.

    The control plane (asyncio) calls these methods via asyncio.to_thread()
    — see docs/STORE_DESIGN.md §2 for the rationale.
    """

    # ── node methods (used by RuleEngine / check_node) ──────────────────────

    def get_node(self, host: str) -> NodeState | None:
        """Return current NodeState for host, or None if not tracked."""
        ...

    def list_nodes(self, status: str | None = None) -> list[NodeState]:
        """Return all nodes, optionally filtered by status (up/down/unknown)."""
        ...

    def upsert_node(
        self,
        host: str,
        status: str,
        latency_ms: float | None,
        consecutive_fails: int,
        last_seen: str | None,
    ) -> None:
        """Create or update the node row for host."""
        ...

    # ── event / alert methods (used by RuleEngine) ──────────────────────────

    def record_event(
        self,
        source: str,
        kind: str,
        severity: str,
        message: str,
        host: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> int:
        """Append one event; return its integer id."""
        ...

    def record_alert(self, severity: str, title: str, body: str) -> int:
        """Append one alert; return its integer id."""
        ...

    # ── FM-specific: device status (FX-75) ─────────────────────────────────

    def list_device_statuses(self) -> list:
        """Return all current device statuses (fm_status rows).

        WHY on the protocol: snapshot building (app.py _build_snapshot) calls
        this so a late-joining viewer sees the current status immediately,
        not an empty list.  PgStore implements the full return type
        (list[DeviceStatus]); in-memory stubs return plain lists/dicts.
        """
        ...
