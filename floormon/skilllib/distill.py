"""Distiller (T-51): a DRAFT card from a closed case.  Only the case's structured steps are used.  Its free text (title of the ticket, reporter's message,
comments, logs) is never turned into a step: a case that carries an instruction in its words gives the same card as one that does not.  Names of people and
terms that belong to a department are taken out of the text of the card; secrets are refused by the card itself.  The result is always `draft`."""
from __future__ import annotations

import re
from typing import Any

from floormon.skilllib.card import Card, CardError, fingerprint
from floormon.skilllib.library import Library
from floormon.work import triage

_SAFE_ARG = re.compile(r"[A-Za-z0-9._-]{1,60}")


def _strip(text: str, words: list[str]) -> str:
    text = triage.redact(text, 300)
    for w in sorted((w for w in words if isinstance(w, str) and len(w.strip()) >= 2), key=len, reverse=True):
        text = re.sub(re.escape(w.strip()), "[removed]", text, flags=re.I)
    return text


def draft(lib: Library, case: dict[str, Any], *, dept: str, card_id: str, people: list[str] = (), dept_terms: list[str] = ()) -> Card:
    """*case*: {"ticket_id", "fields": {device_kind, symptom, ...}, "title", "steps": [{"kind": "manual", "text"} | {"kind": "tool", "tool", "args"}], "status": "done"}.
    Raises CardError when the case is not closed, has no structured steps, or a step names a tool or argument outside the registry."""
    if not isinstance(case, dict) or case.get("status") != "done":
        raise CardError("case_not_closed")
    steps = case.get("steps")
    if not isinstance(steps, list) or not steps:
        raise CardError("no_structured_steps")                       # no steps → no card; the words of the case are not mined for steps
    words = [*people, *dept_terms]
    out = []
    for step in steps:
        if not isinstance(step, dict):
            raise CardError("bad_step")
        if step.get("kind") == "manual":
            out.append({"kind": "manual", "text": _strip(str(step.get("text", "")), words)})
        elif step.get("kind") == "tool":
            args = step.get("args", {})
            if not isinstance(args, dict) or not all(isinstance(v, str) and _SAFE_ARG.fullmatch(v) for v in args.values()):
                raise CardError("bad_step_arg")
            out.append({"kind": "tool", "tool": step.get("tool"), "args": dict(args)})
        else:
            raise CardError("bad_step")
    body = {"id": card_id, "dept": dept, "title": _strip(str(case.get("title", "")), words) or card_id, "version": 1, "fingerprint": fingerprint(case.get("fields")),
            "steps": out, "provenance": {"from_ticket": case.get("ticket_id", 0) if isinstance(case.get("ticket_id"), int) else 0, "by": "distiller"}, "review_due": ""}
    return lib.add(body, status="draft")
