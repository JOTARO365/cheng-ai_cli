"""Handoff between departments, only through the control plane.  A request names a purpose and a short payload; the receiving department
answers from its own data and decides what is released.  The sender gets that text and nothing else: no search result, no context."""
from __future__ import annotations

import secrets
from typing import Callable

from floormon.work.triage import redact

from .config import DeptConfig
from .handles import DeptHandle

PURPOSE_MAX, PAYLOAD_MAX, ANSWER_MAX = 120, 500, 1500
OPEN_MAX = 50


class HandoffError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code, self.status = code, status


class ControlPlane:
    def __init__(self, config: DeptConfig, audit: Callable[..., None] = lambda event, **f: None) -> None:
        self._config, self._audit = config, audit
        self._open: dict[str, dict] = {}

    def submit(self, sender: DeptHandle, to: str, purpose: str, payload_min: str, requester: str) -> str:
        target = self._config.get(to)
        if target is None or sender.id not in target.accepts_from:
            self._audit("handoff_refused", sender=sender.id, to=str(to)[:32])
            raise HandoffError("not_accepted", 403)
        if len([h for h in self._open.values() if h["to"] == to]) >= OPEN_MAX:
            raise HandoffError("queue_full", 429)
        if not isinstance(requester, str) or not requester:
            raise HandoffError("bad_request")
        hid = secrets.token_hex(8)
        # what leaves the sender is cut, cleaned of secrets, and is plain text
        self._open[hid] = {"from": sender.id, "to": to, "requester": requester[:64], "purpose": redact(purpose, PURPOSE_MAX),
                           "payload": redact(payload_min, PAYLOAD_MAX), "answer": None}
        self._audit("handoff_submitted", sender=sender.id, to=to, handoff=hid)
        return hid

    def queue_for(self, receiver: DeptHandle) -> list[dict]:
        """Only the receiving department sees its queue."""
        return [{"id": k, "from": v["from"], "purpose": v["purpose"], "payload": v["payload"]} for k, v in self._open.items()
                if v["to"] == receiver.id and v["answer"] is None]

    def answer(self, receiver: DeptHandle, handoff_id: str, text: str, release: bool) -> None:
        item = self._open.get(handoff_id)
        if item is None or item["to"] != receiver.id:
            raise HandoffError("not_found", 404)
        item["answer"] = redact(text, ANSWER_MAX) if release else ""
        self._audit("handoff_answered", handoff=handoff_id, released=bool(release))

    def result(self, sender: DeptHandle, handoff_id: str) -> dict:
        item = self._open.get(handoff_id)
        if item is None or item["from"] != sender.id:
            raise HandoffError("not_found", 404)
        if item["answer"] is None:
            return {"state": "waiting", "text": ""}
        return {"state": "answered" if item["answer"] else "not_released", "text": item["answer"]}
