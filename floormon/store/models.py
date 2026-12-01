"""floormon/store/models.py — Value objects shared between Store implementations.

These are plain dataclasses; no DB dependency. Import freely from both
the PostgreSQL store and the test suite without pulling in psycopg.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID


@dataclass
class DeviceStatus:
    """Latest known status of one device (fm_status row)."""
    device_id: str
    status: str           # OK | WARN | DOWN | UNKNOWN  (§5.1)
    since: datetime
    detail: str | None = None


@dataclass
class Incident:
    """One incident record (fm_incident row, schema per §5.4)."""
    incident_id: UUID
    status: str           # open | acknowledged | closed
    summary: str
    affected: list[str] = field(default_factory=list)
    root_device_id: str | None = None
    probable_cause: str | None = None
    opened_at: datetime | None = None
    acknowledged_at: datetime | None = None
    closed_at: datetime | None = None
    detail: dict[str, Any] | None = None


@dataclass
class AuditEntry:
    """One fm_audit row (hash chain intact)."""
    id: int
    event_ts: datetime
    actor: str
    action: str
    detail: dict[str, Any] | None
    prev_hash: str | None
    row_hash: str
