"""floormon/server/mock_api.py — In-memory mock data store for T-09c API layer.

Loaded once at startup from mock_data/*.json.  All writes stay in process
memory and reset on restart — never touches any real system or database.

WHY separate from api_v1.py: keeping mutable state isolated makes it easy
to inject test state in unit tests without spinning up a full router.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Data directory
# ---------------------------------------------------------------------------

_DATA_DIR = Path(__file__).parent / "mock_data"


def _load(name: str) -> Any:
    """Load a JSON file from mock_data/; return a deep copy (mutable)."""
    p = _DATA_DIR / f"{name}.json"
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# In-memory mock store (one instance, reset by calling reset_all())
# ---------------------------------------------------------------------------

class MockStore:
    """Mutable in-memory store seeded from mock_data JSON files.

    All reads/writes go through this object so tests can inject or inspect data.
    Thread-safety: single-threaded asyncio use only (FastAPI handlers run in
    the asyncio event loop).
    """

    def __init__(self) -> None:
        self.reset_all()

    def reset_all(self) -> None:
        """Reload all collections from JSON files."""
        self.users: list[dict] = _load("users")
        self.departments: list[dict] = _load("departments")
        self.roles: list[dict] = _load("roles")
        self.devices: list[dict] = _load("devices")
        self.approvals: list[dict] = _load("approvals")
        self.chat: list[dict] = _load("chat")
        self.workorders: list[dict] = _load("workorders")
        self.tickets: list[dict] = _load("tickets")
        self.filedoctor_reports: list[dict] = _load("filedoctor_reports")
        self.audit_diff: list[dict] = _load("audit_diff")
        self.backups: list[dict] = _load("backups")
        self.certs: list[dict] = _load("certs")
        self.kb: list[dict] = _load("kb")
        self.alert_channels: list[dict] = _load("alert_channels")
        self.llm_policy: dict = _load("llm_policy")
        self.connectors: list[dict] = _load("connectors")
        self.auditlog: list[dict] = _load("auditlog")
        self._next_ids: dict[str, int] = {}

    # ── id generation ──────────────────────────────────────────────────────

    def _next_id(self, prefix: str) -> str:
        n = self._next_ids.get(prefix, 0) + 1
        self._next_ids[prefix] = n
        return f"{prefix}{n:03d}"

    # ── users ──────────────────────────────────────────────────────────────

    def list_users(self) -> list[dict]:
        return copy.deepcopy(self.users)

    def add_user(self, name: str, email: str, dept: str, role: str) -> dict:
        uid = self._next_id("u")
        user = {"id": uid, "name": name, "email": email, "dept": dept, "role": role, "active": True}
        self.users.append(user)
        return copy.deepcopy(user)

    def delete_user(self, uid: str) -> bool:
        before = len(self.users)
        self.users = [u for u in self.users if u.get("id") != uid]
        return len(self.users) < before

    # ── approvals ──────────────────────────────────────────────────────────

    def list_approvals(self) -> list[dict]:
        return copy.deepcopy(self.approvals)

    def record_decision(self, appr_id: str, decision: str) -> bool:
        """Store the approval decision in memory. Never triggers real actions."""
        for a in self.approvals:
            if a.get("id") == appr_id:
                a["decision"] = decision
                return True
        return False

    # ── chat ───────────────────────────────────────────────────────────────

    def list_chat(self) -> list[dict]:
        return copy.deepcopy(self.chat)

    def add_chat(self, text: str) -> dict:
        """Append a user message and a canned assistant reply; return the reply."""
        mid_user = self._next_id("m")
        mid_reply = self._next_id("m")
        self.chat.append({"id": mid_user, "from": "user", "text": text, "ts": "00:00:00"})
        reply = {"id": mid_reply, "from": "assistant",
                 "text": "รับทราบค่ะ กำลังตรวจสอบ", "ts": "00:00:01"}
        self.chat.append(reply)
        return copy.deepcopy(reply)

    # ── workorders ─────────────────────────────────────────────────────────

    def list_workorders(self) -> list[dict]:
        return copy.deepcopy(self.workorders)

    def update_workorder(self, wo_id: str, status: str) -> bool:
        for w in self.workorders:
            if w.get("id") == wo_id:
                w["status"] = status
                return True
        return False

    # ── generic read-only collections ─────────────────────────────────────

    def list_departments(self) -> list[dict]:
        return copy.deepcopy(self.departments)

    def list_roles(self) -> list[dict]:
        return copy.deepcopy(self.roles)

    def list_devices(self) -> list[dict]:
        return copy.deepcopy(self.devices)

    def list_tickets(self) -> list[dict]:
        return copy.deepcopy(self.tickets)

    def list_filedoctor_reports(self) -> list[dict]:
        return copy.deepcopy(self.filedoctor_reports)

    def list_audit_diff(self) -> list[dict]:
        return copy.deepcopy(self.audit_diff)

    def list_backups(self) -> list[dict]:
        return copy.deepcopy(self.backups)

    def list_certs(self) -> list[dict]:
        return copy.deepcopy(self.certs)

    def list_kb(self) -> list[dict]:
        return copy.deepcopy(self.kb)

    def list_alert_channels(self) -> list[dict]:
        return copy.deepcopy(self.alert_channels)

    def get_llm_policy(self) -> dict:
        return copy.deepcopy(self.llm_policy)

    def list_connectors(self) -> list[dict]:
        return copy.deepcopy(self.connectors)

    def list_auditlog(self) -> list[dict]:
        return copy.deepcopy(self.auditlog)


# Module-level default instance (replaced in tests via dependency injection).
_default_store: MockStore | None = None


def get_mock_store() -> MockStore:
    """Return the module-level mock store, creating it on first call."""
    global _default_store
    if _default_store is None:
        _default_store = MockStore()
    return _default_store


def mock_enabled() -> bool:
    """Return True only when FM_MOCK_API is exactly the string '1'."""
    return os.getenv("FM_MOCK_API") == "1"
