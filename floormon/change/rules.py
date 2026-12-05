"""The rules of change management, in code.  Nothing here is decided by a language model or by the person asking.

Risk: the level (R1, R2, R3, the same levels as the approvals, floormon/approvals) comes from what the
change touches, who it affects, whether it can be undone and how long things are down.  A higher level
needs more approvers.  Maintenance windows: a normal change must happen entirely inside one; one that does
not is raised to R3 (the owner decides).  An emergency change may happen at any time and must be reviewed
afterwards.  Two changes that touch the same thing at the same time are refused.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

R1, R2, R3 = "R1", "R2", "R3"
ORDER = {R1: 1, R2: 2, R3: 3}
CATEGORIES = ("normal", "emergency")
IMPACTS = ("low", "medium", "high")                  # one person or device / a department / the whole company
TOUCHES = ("accounts", "data", "network", "server", "security", "backup", "database", "device", "software")
HEAVY = {"security", "accounts", "database", "backup"}
MIDDLE = {"server", "network", "data"}
TEXT_MAX = 2000
ITEM_MAX = 200
LIST_MAX = 20
MIN_PLAN = 20
REVIEW_DAYS = 3
APPROVAL_DAYS = 14                                   # an approval is good until the planned end, and never longer than this
DEFAULT_WINDOWS = ({"days": [0, 1, 2, 3, 4], "start": "20:00", "end": "06:00"},      # weeknights
                   {"days": [5, 6], "start": "00:00", "end": "24:00"})               # weekends (Monday = 0)
TZ_HOURS = 7                                         # the company's local time, hours from UTC
_BAD = re.compile("[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")


class ChangeError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def text(value: Any, name: str, *, required: bool = True, limit: int = TEXT_MAX) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or _BAD.search(value):
        raise ChangeError(f"bad_{name}")
    value = value.strip()
    if (required and not value) or len(value) > limit:
        raise ChangeError(f"bad_{name}")
    return value


def items(value: Any, name: str, *, required: bool = False) -> list[str]:
    if not isinstance(value, list) or len(value) > LIST_MAX or (required and not value):
        raise ChangeError(f"bad_{name}")
    return [text(v, name, limit=ITEM_MAX) for v in value]


def when(value: Any, name: str) -> datetime:
    if not isinstance(value, str):
        raise ChangeError(f"bad_{name}")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ChangeError(f"bad_{name}") from None
    if moment.tzinfo is None:
        raise ChangeError(f"bad_{name}")                # a time without a zone is a guess
    return moment.astimezone(timezone.utc)


def clean(fields: dict) -> dict:
    """The part of a change that people write; validated, in one fixed shape."""
    category = fields.get("category", "normal")
    impact = fields.get("impact")
    touches = fields.get("touches", [])
    if category not in CATEGORIES or impact not in IMPACTS or not isinstance(touches, list) or not set(touches) <= set(TOUCHES) or len(set(touches)) != len(touches):
        raise ChangeError("bad_fields")
    downtime = fields.get("downtime_minutes", 0)
    if isinstance(downtime, bool) or not isinstance(downtime, int) or not 0 <= downtime <= 10080:
        raise ChangeError("bad_downtime")
    reversible, tested = fields.get("reversible"), fields.get("rollback_tested", False)
    if not isinstance(reversible, bool) or not isinstance(tested, bool):
        raise ChangeError("bad_fields")
    start, end = when(fields.get("planned_start"), "planned_start"), when(fields.get("planned_end"), "planned_end")
    if end <= start or end - start > timedelta(days=7):
        raise ChangeError("bad_window")
    return {
        "title": text(fields.get("title"), "title", limit=120),
        "description": text(fields.get("description"), "description"),
        "category": category, "impact": impact, "touches": sorted(touches),
        "affected": items(fields.get("affected"), "affected", required=True),
        "downtime_minutes": downtime, "reversible": reversible, "rollback_tested": tested,
        "rollback_plan": text(fields.get("rollback_plan", ""), "rollback_plan", required=False),
        "backup_ref": text(fields.get("backup_ref", ""), "backup_ref", required=False, limit=ITEM_MAX),
        "verify_steps": items(fields.get("verify_steps", []), "verify_steps"),
        "planned_start": start.isoformat(), "planned_end": end.isoformat(),
    }


def plan_hash(data: dict) -> str:
    """What an approval is bound to: change any part of the plan and the approval no longer applies."""
    body = {k: data[k] for k in sorted(data) if k in (
        "title", "description", "category", "impact", "touches", "affected", "downtime_minutes", "reversible",
        "rollback_tested", "rollback_plan", "backup_ref", "verify_steps", "planned_start", "planned_end")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def in_window(start: datetime, end: datetime, windows=DEFAULT_WINDOWS, tz_hours: int = TZ_HOURS) -> bool:
    """The whole change lies inside one maintenance window (window times are local; one may cross midnight)."""
    local_start, local_end = start + timedelta(hours=tz_hours), end + timedelta(hours=tz_hours)
    day = (local_start - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    for _ in range(10):
        for window in windows:
            if day.weekday() not in window["days"]:
                continue
            open_at = day + _clock(window["start"])
            close_at = day + _clock(window["end"])
            if close_at <= open_at:
                close_at += timedelta(days=1)
            if open_at <= local_start and local_end <= close_at:
                return True
        day += timedelta(days=1)
    return False


def _clock(text_: str) -> timedelta:
    hours, minutes = text_.split(":")
    return timedelta(hours=int(hours), minutes=int(minutes))


def assess(data: dict, windows=DEFAULT_WINDOWS) -> dict:
    """Level and the reasons for it, plus what the plan still lacks.  ``missing`` must be empty to submit."""
    reasons: list[str] = []
    level = R1
    touches, impact = set(data["touches"]), data["impact"]

    def raise_to(new: str, why: str) -> None:
        nonlocal level
        reasons.append(why)
        if ORDER[new] > ORDER[level]:
            level = new

    if impact == "high":
        raise_to(R3, "affects the whole company")
    if impact == "medium":
        raise_to(R2, "affects a department")
    if touches & HEAVY:
        raise_to(R3 if impact != "low" else R2, "touches " + ", ".join(sorted(touches & HEAVY)))
    if touches & MIDDLE:
        raise_to(R2, "touches " + ", ".join(sorted(touches & MIDDLE)))
    if not data["reversible"]:
        raise_to(R3, "cannot be undone")
    if data["downtime_minutes"] > 60:
        raise_to(R3, "more than an hour of downtime")
    elif data["downtime_minutes"] > 10:
        raise_to(R2, "more than ten minutes of downtime")
    if data["category"] == "emergency":
        raise_to(R2, "emergency")
    start = datetime.fromisoformat(data["planned_start"])
    end = datetime.fromisoformat(data["planned_end"])
    outside = data["category"] == "normal" and not in_window(start, end, windows)
    if outside:
        raise_to(R3, "outside the maintenance window")
    missing: list[str] = []
    if ORDER[level] >= 2 or not data["reversible"]:
        if len(data["rollback_plan"]) < MIN_PLAN:
            missing.append("rollback_plan")
        if not data["verify_steps"]:
            missing.append("verify_steps")
    if not data["reversible"] and not data["backup_ref"]:
        missing.append("backup_ref")
    return {"risk": level, "reasons": reasons, "outside_window": outside, "missing": missing}
