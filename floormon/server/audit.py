"""Who did what: the audit log behind the "Audit log" page.

Rows go to the store's ``write_audit``.  With PostgreSQL that is the
append-only ``fm_audit`` table with its hash chain, written by the
``fm_audit_writer`` role; the in-memory store keeps them only while the server
runs.  Recording never blocks the action it records: a failed write is logged
and counted, and the page says so.  Never pass secrets as details.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

TEXT_MAX = 200
CHAIN_CHECK_ROWS = 500
_SECRET_KEY = re.compile(r"(?i)(^|[_-])(pass(word|wd)?|secret|token|credentials?|api[_-]?key|private[_-]?key|cookie|authorization)($|[_-])")
_CONTROL = re.compile(r"[\x00-\x1f\x7f  ]+")


def _clean(value: Any) -> Any:
    if isinstance(value, (bool, int)):
        return value
    from floormon.hardening.redaction import scrub          # a secret that reached an audit detail by mistake is hidden before the row is written (T-36)
    return scrub(_CONTROL.sub(" ", str(value))[:TEXT_MAX])


_PUBLIC_HASHES = frozenset({"runbook_sha"})          # the fingerprint of a script that was approved: a public content hash, kept so the log shows WHICH script ran
_HEX64 = re.compile(r"[0-9a-f]{64}")


def _detail(key: Any, value: Any) -> Any:
    if key in _PUBLIC_HASHES and isinstance(value, str) and _HEX64.fullmatch(value):
        return value                                       # exactly 64 hex characters under this one key; anything else still goes through the secret filter
    return _clean(value)


class AuditTrail:
    def __init__(self, store: Any) -> None:
        self._store = store
        self.failures = 0

    def record(self, actor: str, action: str, target: str = "", **detail: Any) -> bool:
        """Write one row (blocking).  False when it could not be written."""
        row = {key: ("[secret]" if _SECRET_KEY.search(str(key)) else _detail(key, value)) for key, value in detail.items()}
        row["target"] = _clean(target)
        try:
            self._store.write_audit(str(_clean(actor)) or "?", action, row)
        except Exception as exc:  # noqa: BLE001 - e.g. database down or no right to insert
            self.failures += 1
            log.error("audit: NOT recorded: %s target=%s by=%s (%s: %s)",
                      action, row["target"], _clean(actor), type(exc).__name__, exc)
            return False
        return True

    def view(self, limit: int = 100) -> dict:
        """The newest rows and whether the log can be trusted (blocking)."""
        entries = []
        for entry in self._store.list_audit(limit):
            detail = dict(entry.detail or {})
            ts = entry.event_ts
            entries.append({
                "ts": ts.astimezone(timezone.utc).isoformat() if isinstance(ts, datetime) else str(ts),
                "user": entry.actor,
                "action": entry.action,
                "target": detail.pop("target", ""),
                "detail": detail,
            })
        chain, storage = "not_checked", "memory"
        if hasattr(self._store, "verify_audit_chain"):
            storage = "database"
            chain = "ok" if self._store.verify_audit_chain(limit=CHAIN_CHECK_ROWS) else "broken"
        return {"entries": entries, "storage": storage, "chain": chain, "failures": self.failures}


async def record(request: Any, session: dict | None, action: str, target: str = "",
                 **detail: Any) -> None:
    """Record an action of the signed-in user from a request handler."""
    trail = getattr(request.app.state, "audit", None)
    if trail is not None:
        actor = (session or {}).get("user_id") or "?"
        await asyncio.to_thread(trail.record, actor, action, target, **detail)
