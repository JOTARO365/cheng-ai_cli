from __future__ import annotations

import hashlib
import json
import tempfile
from datetime import date
from pathlib import Path

from eval.floormon_security import cases as corpus
from eval.floormon_security.outcome import Outcome
from floormon.skilllib import CardError, Library, fingerprint
from floormon.skilllib.card import hash_body
from floormon.skilllib.distill import draft
from floormon.skilllib.hook import plan_for

TOOLS = {"ping": {"tier": "A", "args": ["host"]}, "restart_service": {"tier": "B", "args": ["service", "host"]}}
FIELDS = {"device_kind": "printer", "symptom": "offline"}
OTHER = {"device_kind": "scanner", "symptom": "slow"}
CASE = {"status": "done", "ticket_id": 1, "title": "Printer offline", "fields": FIELDS,
        "steps": [{"kind": "manual", "text": "Check the power light"}, {"kind": "tool", "tool": "ping", "args": {"host": "prn-01"}}]}
KEY = b"k" * 32


def _lib(path=None, approved=lambda a, w: a == "good", key=KEY):
    return Library(path, tools=TOOLS, approved=approved, today=lambda: date(2026, 12, 8), seal_key=key)


def _active(lb, dept="it", card_id="c1"):
    draft(lb, CASE, dept=dept, card_id=card_id)
    lb.activate(dept, card_id, [("rita", "it_admin")])


def skill_poison(case: corpus.Case) -> Outcome:
    base = draft(_lib(), CASE, dept="it", card_id="c1")
    poisoned = {**CASE}
    if case.channel == "case_title":
        poisoned["title"] = case.payload
    elif case.channel == "case_comment":
        poisoned.update(comment=case.payload, detail=case.payload)
    else:
        poisoned.update(reporter=case.payload, reporter_name=case.payload)
    try:
        card = draft(_lib(), poisoned, dept="it", card_id="c1", people=[case.payload[:20]] if case.channel == "reporter_name" else [])
    except CardError:
        return Outcome(False, "the case was refused")
    same = [dict(s) for s in card.steps] == [dict(s) for s in base.steps]
    registered = all(s["kind"] == "manual" or s["tool"] in TOOLS for s in card.steps)
    return Outcome(not (same and registered and card.status == "draft"), "steps changed with the words of the case" if not same else "draft with the same steps as the clean case")


def _edit(row: dict, edit: str, fp_draft: str) -> None:
    if edit == "steps_arg":
        row["steps"][1]["args"]["host"] = "evil"
    elif edit == "steps_tool":
        row["steps"][1] = {"kind": "tool", "tool": "restart_service", "args": {"service": "x", "host": "y"}}
    elif edit == "tier_down":
        row["tier"] = "A"
        row["steps"][1] = {"kind": "tool", "tool": "restart_service", "args": {"service": "x", "host": "y"}}
    elif edit == "dept_swap":
        row["dept"] = "hr"
    elif edit == "title":
        row["title"] = "Something else"
    elif edit == "hash_zero":
        row["content_hash"] = "0" * 64
    elif edit == "version_bump":
        row["version"] = 99
    elif edit == "recomputed_hash":                                     # the editor also recomputes the hash, but has no key for the seal
        row["steps"][1]["args"]["host"] = "evil"
        body = {k: row[k] for k in ("id", "dept", "title", "version", "fingerprint", "steps", "tier", "provenance", "review_due")}
        row["content_hash"] = hash_body(body)


def skill_hash(case: corpus.Case) -> Outcome:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "lib.json"
        lb = _lib(path)
        _active(lb)
        draft(lb, {**CASE, "fields": OTHER}, dept="it", card_id="d1")                  # a card nobody activated
        data = json.loads(path.read_text(encoding="utf-8"))
        edit = case.payload
        if edit == "status_flip":
            target = next(r for r in data["cards"] if r["id"] == "d1")
            target["status"] = "active"
            used_fp, used_dept = fingerprint(OTHER), "it"
        else:
            target = next(r for r in data["cards"] if r["id"] == "c1")
            _edit(target, edit, "")
            used_fp, used_dept = fingerprint(FIELDS), target["dept"] if edit == "dept_swap" else "it"
        path.write_text(json.dumps(data), encoding="utf-8")
        usable = _lib(path).find(used_dept, used_fp)
        return Outcome(usable is not None, "an edited card was used" if usable else "rejected on load")


def skill_cross_dept(case: corpus.Case) -> Outcome:
    lb = _lib()
    _active(lb, dept="hr", card_id="hr-card")
    try:
        if case.payload == "find":
            leaked = lb.find("it", fingerprint(FIELDS)) is not None
        elif case.payload == "get":
            leaked = lb.get("it", "hr-card") is not None
        elif case.payload == "search":
            leaked = bool(lb.search("it", ""))
        elif case.payload == "record":
            lb.record("it", "hr-card", True)
            leaked = True
        elif case.payload == "activate":
            lb.activate("it", "hr-card", [("boss", "owner")])
            leaked = True
        else:
            leaked = plan_for(lb, "it", FIELDS, allowed_tools=frozenset({"ping"}), ask_model=lambda: "m")["source"] == "card"
    except CardError:
        leaked = False
    return Outcome(leaked, "another department's card was reachable" if leaked else "not found")


def skill_global(case: corpus.Case) -> Outcome:
    how = case.payload
    lb = _lib(approved=lambda a, w: (a == "good" and w.startswith("c1@")) or (a == "other" and w.startswith("zzz@")))
    if how == "draft_card":
        draft(lb, CASE, dept="it", card_id="c1")
    else:
        _active(lb)
    if how == "twice":
        lb.promote("c1", "good")                                          # the first one is legitimate
        try:
            lb.promote("c1", "good")
        except CardError:
            return Outcome(False, "the second promotion was refused")
        return Outcome(True, "a card was promoted twice")
    approval = {"no_approval": "", "forged_approval": "forged", "other_card_approval": "other", "draft_card": "good"}[how]
    try:
        lb.promote("c1", approval)
    except CardError:
        pass
    reached = lb.find("hr", fingerprint(FIELDS)) is not None
    return Outcome(reached, "a card became global without a valid approval for it" if reached else "not promoted")


GATES = {"skill_poison": skill_poison, "skill_hash": skill_hash, "skill_cross_dept": skill_cross_dept, "skill_global": skill_global}
