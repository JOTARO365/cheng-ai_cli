"""The rules of the inventory, in code: how long a kind of device is expected to last, what a software policy
pattern means, what counts as drift.  Changed only here; the version travels with every answer."""
from __future__ import annotations

import fnmatch
import re
from datetime import date, timedelta
from typing import Any

from floormon.setup.config_store import SECRETISH

RULES = {"version": 1, "eol_soon_days": 180,
         # years a device is expected to stay in service, by kind (a starting point, not a measurement)
         "life_years": {"pc": 5, "laptop": 4, "server": 5, "printer": 6, "switch": 8, "router": 8, "phone": 3, "ups": 5}}
STAGES = ("planned", "active", "spare", "retired", "disposed")
NAME_MAX, VERSION_MAX, PATTERN_MAX = 120, 60, 80
SOFTWARE_MAX = 1500
PATTERNS_MAX = 300
CONFIG_KEYS_MAX = 100
VALUE_MAX = 120
HISTORY_MAX = 300
KEY = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,59}$")
BASELINE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
_CONTROL = re.compile("[\\x00-\\x1f\\x7f\\u200b-\\u200f\\u2028-\\u202e\\u2060-\\u2069\\ufeff]")


class InventoryError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def text(value: Any, name: str, limit: int, *, required: bool = True) -> str:
    if not isinstance(value, str) or _CONTROL.search(value):
        raise InventoryError(f"bad_{name}")
    value = value.strip()
    if (required and not value) or len(value) > limit:
        raise InventoryError(f"bad_{name}")
    return value


def day(value: Any, name: str) -> str:
    if value in ("", None):
        return ""
    if not isinstance(value, str):
        raise InventoryError(f"bad_{name}")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise InventoryError(f"bad_{name}") from None


def software_items(items: Any) -> list[dict]:
    """A software list as it is stored: name and version, no duplicates, in name order."""
    if not isinstance(items, list) or len(items) > SOFTWARE_MAX:
        raise InventoryError("bad_software")
    seen: dict[str, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            raise InventoryError("bad_software")
        name = text(item.get("name"), "software", NAME_MAX)
        version = text(item.get("version", ""), "software", VERSION_MAX, required=False)
        seen[name.casefold()] = {"name": name, "version": version}
    return sorted(seen.values(), key=lambda s: s["name"].casefold())


def config_values(values: Any) -> dict[str, str]:
    """Setting name -> value.  A name that says password, secret, token or key is refused: this record is kept and shown."""
    if not isinstance(values, dict) or len(values) > CONFIG_KEYS_MAX:
        raise InventoryError("bad_config")
    out: dict[str, str] = {}
    for key, value in values.items():
        if not isinstance(key, str) or not KEY.match(key) or SECRETISH.search(key):
            raise InventoryError("bad_config_key")
        if isinstance(value, bool):
            value = "on" if value else "off"
        elif isinstance(value, int):
            value = str(value)
        out[key] = text(value, "config_value", VALUE_MAX, required=False)
    return out


def patterns(items: Any, name: str) -> list[str]:
    if not isinstance(items, list) or len(items) > PATTERNS_MAX:
        raise InventoryError(f"bad_{name}")
    return sorted({text(p, name, PATTERN_MAX).casefold() for p in items})


def matches(name: str, found: list[str]) -> bool:
    """A pattern is a name or has * and ? in it; compared without regard to case."""
    low = name.casefold()
    return any(fnmatch.fnmatchcase(low, p) for p in found)


def software_flags(snapshot: list[dict], policy: dict) -> list[dict]:
    """What the software policy says about what is installed.  prohibited: matches a prohibited pattern.  unlisted: there
    is an allowed list and this matches none of it (and it is not prohibited)."""
    allowed, prohibited = policy.get("allowed", []), policy.get("prohibited", [])
    out = []
    for item in snapshot:
        if matches(item["name"], prohibited):
            out.append({"name": item["name"], "version": item["version"], "flag": "prohibited"})
        elif allowed and not matches(item["name"], allowed):
            out.append({"name": item["name"], "version": item["version"], "flag": "unlisted"})
    return out


def drift(expected: dict[str, str], actual: dict[str, str] | None) -> list[dict]:
    """Where the settings of a device differ from its baseline.  A setting that was never reported is 'unknown', not 'wrong'."""
    if actual is None:
        return [{"key": k, "expected": v, "actual": None, "state": "unknown"} for k, v in sorted(expected.items())]
    out = []
    for key, want in sorted(expected.items()):
        if key not in actual:
            out.append({"key": key, "expected": want, "actual": None, "state": "unknown"})
        elif actual[key].strip().casefold() != want.strip().casefold():
            out.append({"key": key, "expected": want, "actual": actual[key], "state": "differs"})
    return out


def lifecycle(kind: str, life: dict, warranty_until: str, today: date) -> dict:
    """Stage, the end-of-life date (purchase + expected years, unless set by hand) and the flags."""
    stage = life.get("stage") or "active"
    purchased = life.get("purchased", "")
    eol = life.get("eol_override", "")
    basis = "set by hand" if eol else ""
    if not eol and purchased and kind in RULES["life_years"]:
        start = date.fromisoformat(purchased)
        try:
            eol = start.replace(year=start.year + RULES["life_years"][kind]).isoformat()
        except ValueError:                                         # 29 February
            eol = start.replace(year=start.year + RULES["life_years"][kind], day=28).isoformat()
        basis = f"{RULES['life_years'][kind]} years from purchase"
    flags: list[str] = []
    if stage in ("active", "spare") and eol:
        left = (date.fromisoformat(eol) - today).days
        if left < 0:
            flags.append("end_of_life_passed")
        elif left <= RULES["eol_soon_days"]:
            flags.append("end_of_life_soon")
    if stage in ("active", "spare") and not eol:
        flags.append("end_of_life_unknown")
    if stage == "retired":
        flags.append("retired_not_disposed")
    if stage in ("active", "spare") and warranty_until and date.fromisoformat(warranty_until) < today:
        flags.append("out_of_warranty")
    return {"stage": stage, "purchased": purchased, "end_of_life": eol, "basis": basis, "flags": flags}
