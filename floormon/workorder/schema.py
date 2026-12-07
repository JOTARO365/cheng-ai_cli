from __future__ import annotations

import re
from typing import Any

from floormon.work import triage

STATUSES = ("open", "en_route", "on_site", "verifying", "done", "escalated")
PRIORITIES = ("low", "normal", "high", "urgent")
TEXT_MAX, STEPS_MAX, LIST_MAX = 300, 20, 20
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


class WorkOrderError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > TEXT_MAX:
        raise WorkOrderError(f"bad_{name}")
    return value


def validate(wo: object) -> dict:
    """The work order as it is, or a refusal.  Strings may not hold a secret, a step needs its own text and a reason, and the source says
    whether a person reviewed the steps."""
    if not isinstance(wo, dict):
        raise WorkOrderError("bad_work_order")
    for key in ("wo_id", "status", "priority", "location", "prep", "safety", "diagnosis", "fix_steps", "verify", "source", "report"):
        if key not in wo:
            raise WorkOrderError(f"missing_{key}")
    if not isinstance(wo["wo_id"], str) or not _ID.fullmatch(wo["wo_id"]) or wo["status"] not in STATUSES or wo["priority"] not in PRIORITIES:
        raise WorkOrderError("bad_header")
    loc = wo["location"]
    if not isinstance(loc, dict) or not isinstance(loc.get("device_ids"), list) or len(loc["device_ids"]) > LIST_MAX or not all(isinstance(d, str) and _ID.fullmatch(d) for d in loc["device_ids"]):
        raise WorkOrderError("bad_location")
    steps = wo["fix_steps"]
    if not isinstance(steps, list) or not steps or len(steps) > STEPS_MAX:
        raise WorkOrderError("bad_fix_steps")
    seen: set[str] = set()
    for s in steps:
        if not isinstance(s, dict) or not isinstance(s.get("step_id"), str) or s["step_id"] in seen or not isinstance(s.get("photo_required"), bool):
            raise WorkOrderError("bad_step")
        seen.add(s["step_id"])
        _text(s.get("text"), "step_text")
        _text(s.get("why"), "step_why")
        if not isinstance(s.get("est_min"), int) or isinstance(s["est_min"], bool) or not 0 <= s["est_min"] <= 600 or not isinstance(s.get("stop_if", ""), str):
            raise WorkOrderError("bad_step")
    src = wo["source"]
    if not isinstance(src, dict) or not isinstance(src.get("reviewed"), bool) or not isinstance(src.get("model_drafted"), bool):
        raise WorkOrderError("bad_source")
    if not src["reviewed"] and not all(s.get("locked") is True for s in steps if s.get("risky")):
        raise WorkOrderError("risky_step_not_locked")           # a draft's risky step needs an expert before it can be done
    if src["reviewed"] and src["model_drafted"]:
        raise WorkOrderError("bad_source")
    for text in _strings(wo):
        if triage._scrub(text) != text:
            raise WorkOrderError("secret_in_work_order")
    return wo
