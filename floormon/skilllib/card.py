"""A skill card (T-50): a reviewed way to fix one kind of problem.  A card is data, never code: its steps are either text for a person (`manual`) or a call
of a registered tool with plain arguments (`tool`).  The hash covers every field that matters; a card whose hash does not match its content is refused."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from floormon.work import triage

STATUSES = ("draft", "active", "deprecated")
TIERS = "ABCD"                                       # A: read only … D: changes accounts/policy/leaves the company (docs/APPROVALS.md)
_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_DEPT = re.compile(r"[a-z][a-z0-9_]{1,31}|global")
_FP_FIELD = re.compile(r"[a-z0-9_.:-]{1,40}")
FP_KEYS = ("device_kind", "symptom", "error_code", "os", "service")        # the only fields a fingerprint is made from; never free text
TEXT_MAX, STEPS_MAX = 300, 20


class CardError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def fingerprint(fields: object) -> str:
    """Same structured fields → same fingerprint, whatever else was written in the ticket."""
    if not isinstance(fields, dict):
        raise CardError("bad_fingerprint")
    parts = []
    for key in FP_KEYS:
        value = fields.get(key, "")
        value = value.strip().lower() if isinstance(value, str) else ""
        if value and not _FP_FIELD.fullmatch(value):
            raise CardError("bad_fingerprint")                      # a sentence is not a field value
        parts.append(f"{key}={value}")
    if not any(p.split("=", 1)[1] for p in parts):
        raise CardError("bad_fingerprint")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:24]


def _clean_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > TEXT_MAX or triage._scrub(value) != value:
        raise CardError(f"bad_{name}")
    return value


@dataclass(frozen=True)
class Card:
    id: str
    dept: str
    title: str
    version: int
    status: str
    fingerprint: str
    steps: tuple[dict, ...]
    tier: str
    provenance: dict
    review_due: str
    content_hash: str

    def body(self) -> dict:
        return {"id": self.id, "dept": self.dept, "title": self.title, "version": self.version, "fingerprint": self.fingerprint,
                "steps": [dict(s) for s in self.steps], "tier": self.tier, "provenance": self.provenance, "review_due": self.review_due}

    def to_dict(self) -> dict:
        return {**self.body(), "status": self.status, "content_hash": self.content_hash}


def hash_body(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def make(body: dict, *, status: str, tools: dict[str, dict]) -> Card:
    """Build a card from fields, checking every one.  *tools*: name → {"tier": "A".."D", "args": [names]} — the registry of tools a step may call."""
    if not isinstance(body, dict) or status not in STATUSES:
        raise CardError("bad_card")
    cid, dept = body.get("id"), body.get("dept")
    if not isinstance(cid, str) or not _ID.fullmatch(cid) or not isinstance(dept, str) or not _DEPT.fullmatch(dept):
        raise CardError("bad_id")
    if type(body.get("version")) is not int or body["version"] < 1:
        raise CardError("bad_version")
    fp = body.get("fingerprint")
    if not isinstance(fp, str) or not re.fullmatch(r"[0-9a-f]{24}", fp):
        raise CardError("bad_fingerprint")
    steps = body.get("steps")
    if not isinstance(steps, list) or not steps or len(steps) > STEPS_MAX:
        raise CardError("bad_steps")
    out, tier = [], "A"
    for step in steps:
        if not isinstance(step, dict):
            raise CardError("bad_step")
        if step.get("kind") == "manual":
            if set(step) != {"kind", "text"}:
                raise CardError("bad_step")
            out.append({"kind": "manual", "text": _clean_text(step["text"], "step_text")})
        elif step.get("kind") == "tool":
            spec = tools.get(step.get("tool")) if isinstance(step.get("tool"), str) else None
            args = step.get("args", {})
            if spec is None or set(step) - {"kind", "tool", "args"} or not isinstance(args, dict) or set(args) - set(spec["args"]):
                raise CardError("tool_not_in_registry")                                   # an unknown tool or argument never becomes a step
            for k, v in args.items():
                if not isinstance(v, (str, int)) or isinstance(v, bool) or (isinstance(v, str) and (len(v) > 100 or triage._scrub(v) != v)):
                    raise CardError("bad_step_arg")
            out.append({"kind": "tool", "tool": step["tool"], "args": dict(args)})
            tier = max(tier, spec["tier"])
        else:
            raise CardError("bad_step")
    prov = body.get("provenance", {})
    if not isinstance(prov, dict) or not all(isinstance(k, str) and isinstance(v, (str, int)) and len(str(v)) <= 100 for k, v in prov.items()):
        raise CardError("bad_provenance")
    due = body.get("review_due", "")
    if not isinstance(due, str) or (due and not re.fullmatch(r"20\d\d-\d\d-\d\d", due)):
        raise CardError("bad_review_due")
    clean = {"id": cid, "dept": dept, "title": _clean_text(body.get("title"), "title"), "version": body["version"], "fingerprint": fp, "steps": out, "tier": tier,
             "provenance": prov, "review_due": due}
    return Card(cid, dept, clean["title"], body["version"], status, fp, tuple(out), tier, prov, due, hash_body(clean))


def load(row: object, *, tools: dict[str, dict]) -> Card:
    """A card read back from storage: rebuilt from its fields, and refused if the stored hash is not the hash of those fields."""
    if not isinstance(row, dict) or not isinstance(row.get("content_hash"), str):
        raise CardError("bad_card")
    card = make({k: row.get(k) for k in ("id", "dept", "title", "version", "fingerprint", "steps", "provenance", "review_due")}, status=row.get("status", ""), tools=tools)
    if card.tier != row.get("tier") or card.content_hash != row["content_hash"]:
        raise CardError("hash_mismatch")
    return card
