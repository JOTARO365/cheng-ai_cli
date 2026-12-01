"""floormon/store — PostgreSQL Store layer (T-02).

Public API (import from here):
    Store       typing.Protocol (compatible with storage.db.Database)
    PgStore     PostgreSQL implementation — requires psycopg[binary,pool]
    DeviceStatus, Incident, AuditEntry  value objects

Requires psycopg3 for PgStore:
    .venv\\Scripts\\pip.exe install "psycopg[binary,pool]"
"""
from floormon.store.models import AuditEntry, DeviceStatus, Incident
from floormon.store.pg_store import PgStore
from floormon.store.protocol import Store

__all__ = ["Store", "PgStore", "DeviceStatus", "Incident", "AuditEntry"]
