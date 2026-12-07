"""The data the infrastructure tools read.  Here it is made-up data of a small company, kept in one place so a test can replace it.
When the real register, backup, patch and audit stores exist they implement the same few methods; nothing else changes."""
from __future__ import annotations

from typing import Protocol


class InfraSource(Protocol):
    def devices(self) -> list[dict]: ...
    def backups(self) -> list[dict]: ...
    def patches(self) -> list[dict]: ...
    def certificates(self) -> list[dict]: ...
    def dns(self) -> list[dict]: ...
    def capacity(self) -> list[dict]: ...
    def links(self) -> list[dict]: ...
    def audit(self) -> dict: ...


class MockInfra:
    """Made-up data.  It is labelled as such in every answer."""

    def devices(self) -> list[dict]:
        return [{"id": "srv-file", "kind": "server", "room": "server-room", "status": "ok"}, {"id": "srv-db", "kind": "server", "room": "server-room", "status": "ok"},
                {"id": "sw-core", "kind": "switch", "room": "server-room", "status": "ok"}, {"id": "ap-1", "kind": "access_point", "room": "office", "status": "warn"},
                {"id": "cam-gate", "kind": "camera", "room": "gate", "status": "down"}]

    def backups(self) -> list[dict]:
        return [{"job": "files-nightly", "device": "srv-file", "age_hours": 9, "ok": True}, {"job": "db-nightly", "device": "srv-db", "age_hours": 31, "ok": False}]

    def patches(self) -> list[dict]:
        return [{"device": "srv-file", "pending": 3, "critical": 0}, {"device": "srv-db", "pending": 7, "critical": 2}]

    def certificates(self) -> list[dict]:
        return [{"name": "portal", "days_left": 12}, {"name": "mail", "days_left": 140}]

    def dns(self) -> list[dict]:
        return [{"name": "files.office.lan", "answers": True, "on_register": True}, {"name": "old-nas.office.lan", "answers": True, "on_register": False}]

    def capacity(self) -> list[dict]:
        return [{"device": "srv-file", "disk_used_pct": 71}, {"device": "srv-db", "disk_used_pct": 88}]

    def links(self) -> list[dict]:
        return [{"from": "sw-core", "to": "srv-file"}, {"from": "sw-core", "to": "srv-db"}, {"from": "sw-core", "to": "ap-1"}, {"from": "sw-core", "to": "cam-gate"}]

    def audit(self) -> dict:
        return {"findings": 2, "worst": "medium", "note": "made-up sample"}
