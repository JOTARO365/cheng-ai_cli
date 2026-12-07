"""Handoff between it_infra and it_fullstack (T-87), on top of the control plane.  A worker proves who it is with a token that was given to
that department's worker when it started: the department is looked up from the token, never read from the message.  What crosses is a short
summary the sender chose, with no secret in it; nothing from the sender's documents or index goes along.  Every step leaves an audit row.

On this prototype the token stands in for the identity of the peer process on the control channel (a named pipe on Windows); when the
workers are separate processes (T-70) the pipe's own peer identity replaces it."""
from __future__ import annotations

import hmac
import secrets
from typing import Callable

from floormon.departments.core import ControlPlane, DeptConfig, Departments, HandoffError
from floormon.departments.core.handles import DeptHandle
from floormon.work import triage

TECH = ("it_infra", "it_fullstack")
SUMMARY_MAX = 500


def pair_rows() -> list[dict]:
    """The two rows with each accepting handoff from the other (a row alone cannot name a department that is not in the file)."""
    from floormon.departments.tech.fullstack import fullstack_row
    from floormon.departments.tech.infra import infra_row
    infra, full = infra_row(), fullstack_row()
    infra["accepts_handoff_from"], full["accepts_handoff_from"] = ["it_fullstack"], ["it_infra"]
    return [infra, full]


class TechHandoff:
    def __init__(self, config: DeptConfig, departments: Departments, audit: Callable[..., None] = lambda event, **f: None) -> None:
        self._config, self._deps, self._audit = config, departments, audit
        self._plane = ControlPlane(config, audit)
        self._tokens: dict[str, str] = {}

    def enroll(self, dept_id: str) -> str:
        """Called once by whoever starts the worker of this department.  A second call is refused: a token cannot be re-issued by asking."""
        if dept_id not in TECH or self._config.get(dept_id) is None:
            self._audit("handoff_enroll_refused", dept=str(dept_id)[:32])
            raise HandoffError("not_a_technical_department", 403)
        if any(d == dept_id for d in self._tokens.values()):
            self._audit("handoff_enroll_refused", dept=dept_id)
            raise HandoffError("already_enrolled", 409)
        token = secrets.token_hex(24)
        self._tokens[token] = dept_id
        return token

    def _who(self, token: object) -> DeptHandle:
        found = None
        if isinstance(token, str):
            for known, dept in self._tokens.items():
                if hmac.compare_digest(known.encode(), token.encode()):
                    found = dept
        if found is None:
            self._audit("handoff_refused", why="unknown_worker")
            raise HandoffError("unknown_worker", 403)
        return self._deps.handle_for_user({"dept": found})

    def send(self, token: object, to: str, purpose: str, summary: str, requester: str) -> str:
        sender = self._who(token)
        if not isinstance(summary, str) or not summary.strip() or len(summary) > SUMMARY_MAX:
            raise HandoffError("bad_summary")
        if triage._scrub(summary) != summary:                      # a secret in what the sender chose to send: blocked, not masked and sent
            self._audit("handoff_blocked", sender=sender.id, why="secret_in_summary")
            raise HandoffError("secret_in_summary", 422)
        return self._plane.submit(sender, to, purpose, summary, requester)

    def inbox(self, token: object) -> list[dict]:
        return self._plane.queue_for(self._who(token))

    def answer(self, token: object, handoff_id: str, text: str, release: bool) -> None:
        receiver = self._who(token)
        if release and isinstance(text, str) and triage._scrub(text) != text:
            self._audit("handoff_blocked", sender=receiver.id, why="secret_in_answer")
            raise HandoffError("secret_in_summary", 422)
        self._plane.answer(receiver, handoff_id, text, release)

    def result(self, token: object, handoff_id: str) -> dict:
        return self._plane.result(self._who(token), handoff_id)
