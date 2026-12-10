"""The asset register: facts about each device that the floor plan does not hold.

A device on a floor plan keeps its name, kind and address there; this adds who
has it, serial, system, last update and warranty.  Things that are not on a plan
(a spare laptop, a UPS) are entries of their own.  Kept in one JSON file with the
address ranges.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.accounts.service import DEPARTMENTS
from floormon.devices import ip_plan
from floormon.assets import plan
from floormon.assets.plan import AssetError
from floormon.work.triage import clean

log = logging.getLogger(__name__)

ASSETS_MAX = 2000
ROWS_MAX = 1000
CSV_MAX = 200 * 1024
ERRORS_SHOWN = 20
# Changed only here; the version is shown with the page.
RULES = {"version": 1, "warranty_soon_days": 60, "update_days": 90,
         "update_kinds": ("pc", "laptop", "server")}
from floormon.userfloors.model import DEVICE_TYPES as KINDS_KNOWN  # noqa: E402  one list of device kinds for the whole system


def rules_from(data: object) -> dict:
    """The "behind" rules from a config (a dict read from YAML/JSON).  Missing keys keep the default; a wrong type, a number out of range or an unknown kind refuses the
    WHOLE config (AssetError), so a typo cannot silently turn a rule off."""
    if data is None:
        return {**RULES, "update_kinds": tuple(RULES["update_kinds"])}
    if not isinstance(data, dict) or set(data) - {"version", "warranty_soon_days", "update_days", "update_kinds"}:
        raise AssetError("bad_rules")
    out = {**RULES}
    for key, lo, hi in (("warranty_soon_days", 1, 730), ("update_days", 7, 1095)):
        if key in data:
            v = data[key]
            if type(v) is not int or not lo <= v <= hi:
                raise AssetError("bad_rules")
            out[key] = v
    if "update_kinds" in data:
        kinds = data["update_kinds"]
        if not isinstance(kinds, (list, tuple)) or not kinds or not all(isinstance(k, str) and k in KINDS_KNOWN for k in kinds):
            raise AssetError("bad_rules")
        out["update_kinds"] = tuple(dict.fromkeys(kinds))
    if "version" in data:
        if type(data["version"]) is not int or data["version"] < 1:
            raise AssetError("bad_rules")
        out["version"] = data["version"]
    return out


def rules_from_file(path: Path | None) -> tuple[dict, str]:
    """(rules, problem).  No file = the defaults.  A file that cannot be read or fails the checks = the defaults and a problem text for the page (never a crash)."""
    if path is None:
        return rules_from(None), ""
    if not Path(path).is_file():
        return rules_from(None), "missing_rules"            # a path was set but there is no file there (a typo): the person must be told, not left thinking it is in use
    try:
        import yaml

        class _Strict(yaml.SafeLoader):
            pass

        def _no_dup(loader, node, deep=False):
            keys = [loader.construct_object(k, deep=deep) for k, _ in node.value]
            if len(keys) != len(set(map(repr, keys))):
                raise yaml.YAMLError("duplicate key")        # the later value would win silently
            return yaml.SafeLoader.construct_mapping(loader, node, deep)

        _Strict.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_dup)
        data = yaml.load(Path(path).read_text(encoding="utf-8"), Loader=_Strict) if Path(path).stat().st_size <= 4096 else "too_big"  # noqa: S506 - SafeLoader subclass
        return rules_from(data), ""
    except AssetError:
        return rules_from(None), "bad_rules"
    except Exception:  # noqa: BLE001 - a broken file must not stop the register
        return rules_from(None), "unreadable_rules"


TEXT_FIELDS = {"owner": 60, "serial": 60, "model": 80, "os_version": 60, "note": 200}
DATE_FIELDS = ("last_update", "warranty_until")
FIELDS = ("name", "kind", "dept", *TEXT_FIELDS, *DATE_FIELDS)
COLUMNS = ("device_id", *FIELDS)
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _day(value: object) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise AssetError("bad_date") from None


def checked(data: object) -> dict:
    """The fields given, checked.  Absent fields are left out."""
    if not isinstance(data, dict):
        raise AssetError("bad_request")
    found: dict = {}
    for name in FIELDS:
        if name not in data:
            continue
        value = data[name]
        if not isinstance(value, str):
            raise AssetError("bad_request")
        if name in DATE_FIELDS:
            found[name] = _day(value)
        elif name == "dept":
            if value and value not in DEPARTMENTS:
                raise AssetError("bad_dept")
            found[name] = value
        else:
            limit = TEXT_FIELDS.get(name, 60)
            if len(value) > limit:
                raise AssetError("too_long")
            found[name] = clean(value, limit)
    return found


def flags(row: dict, today: date, rules: dict | None = None) -> list[str]:
    rules = {**RULES, **(rules or {})}                 # a partial dict keeps the defaults for the keys it leaves out
    found = []
    until = row.get("warranty_until")
    if until:
        left = (date.fromisoformat(until) - today).days
        if left < 0:
            found.append("warranty_ended")
        elif left <= rules["warranty_soon_days"]:
            found.append("warranty_soon")
    if row.get("kind") in rules["update_kinds"]:
        last = row.get("last_update")
        if not last:
            found.append("update_unknown")
        elif today - date.fromisoformat(last) > timedelta(days=rules["update_days"]):
            found.append("update_old")
    return found


class AssetBook:
    def __init__(self, path: Path | None, rows: Callable[[], list[dict]], *,
                 clock: Callable[[], datetime] | None = None, rules_path: Path | None = None) -> None:
        # Set by the server when there is an IP plan page: (plan, OT marks).  The ranges are then written there only; the ones kept here are what it started from.
        self.ip_plan: Callable[[], tuple[dict, dict]] | None = None
        self.path = path
        self.rules, self.rules_problem = rules_from_file(rules_path)
        self._rows = rows                        # devices on the user's floor plans
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._data: dict = {"devices": {}, "others": [], "ranges": [], "next": 1}
        self._load()

    # ── kept in one file ────────────────────────────────────────────────────

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            devices = {str(k): checked(v) for k, v in data["devices"].items()}
            others = [{**checked(r), "id": int(r["id"])} for r in data["others"]]
            ranges: list[dict] = []
            for item in data["ranges"]:
                kept = plan.new_range({**item, "addresses": f"{item['first']}-{item['last']}"}, ranges)
                ranges.append({**kept, "id": int(item["id"])})
            used = [r["id"] for r in others + ranges]
            self._data = {"devices": devices, "others": others, "ranges": ranges,
                          "next": max([int(data["next"])] + [n + 1 for n in used])}
        except (OSError, ValueError, TypeError, KeyError, AttributeError, AssetError):
            log.error("assets: the register is damaged; it was set aside")
            try:
                os.replace(self.path, self.path.with_name(self.path.name + ".unreadable"))
            except OSError:
                pass

    def _save(self, data: dict) -> None:
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                staging = self.path.with_name(self.path.name + ".tmp")
                staging.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(staging, self.path)
            except OSError:
                raise AssetError("cannot_save", 500) from None
        self._data = data

    def _copy(self) -> dict:
        return json.loads(json.dumps(self._data))

    # ── reading ─────────────────────────────────────────────────────────────

    def _floor_devices(self) -> list[dict]:
        return [r for r in self._rows() if r.get("source") == "user"]

    def assets(self) -> list[dict]:
        with self._lock:
            data = self._copy()
        today = self._clock().astimezone().date()
        found = []
        for device in self._floor_devices():
            facts = data["devices"].pop(device["id"], {})
            row = {**{f: "" for f in FIELDS}, **facts, "key": device["id"], "device_id": device["id"],
                   "name": device["name"], "kind": device["kind"], "ip": device.get("ip", ""),
                   "room": device.get("room", ""), "on_plan": True, "missing": False}
            found.append(row)
        for device_id, facts in data["devices"].items():       # removed from the plan since
            found.append({**{f: "" for f in FIELDS}, **facts, "key": device_id, "device_id": device_id,
                          "name": facts.get("name") or device_id, "ip": "", "room": "",
                          "on_plan": False, "missing": True})
        for other in data["others"]:
            found.append({**{f: "" for f in FIELDS}, **other, "key": f"#{other['id']}", "device_id": "",
                          "ip": "", "room": "", "on_plan": False, "missing": False})
        for row in found:
            row.pop("id", None)
            row["flags"] = flags(row, today, self.rules)
        return sorted(found, key=lambda r: (not r["flags"], r["name"].casefold(), r["key"]))

    def view(self) -> dict:
        rows = self.assets()
        if self.ip_plan is None:
            checked = plan.check(self.old_ranges(), rows)
        else:                                       # one plan, one judge: the same answers as on the IP plan page
            try:
                saved, marked = self.ip_plan()
            except ip_plan.PlanError:                # the register must still open when the plan cannot be read
                checked = {"ranges": [], "problems": [], "from_ip_plan": True, "unreadable": True}
            else:
                judged = [{**r, "id": r["device_id"], "ot": bool(marked.get(r["device_id"]))} for r in rows if r.get("ip")]
                checked = {"ranges": plan.check(ip_plan.as_asset_ranges(saved), rows)["ranges"], "problems": ip_plan.problems(saved, judged), "from_ip_plan": True}
        return {"assets": rows, "plan": checked,
                "rules": {**self.rules, "update_kinds": list(self.rules["update_kinds"])}, "rules_problem": self.rules_problem}

    # ── writing ─────────────────────────────────────────────────────────────

    def save(self, key: object, fields: object) -> str:
        """Facts about one asset; an empty key makes a new one.  Returns its key."""
        found = checked(fields)
        with self._lock:
            data = self._copy()
            on_plan = {d["id"]: d for d in self._floor_devices()}
            if key in on_plan or (isinstance(key, str) and key in data["devices"]):
                if key in on_plan:                 # name and kind live on the floor plan
                    found.pop("name", None)
                    found.pop("kind", None)
                data["devices"][key] = {**data["devices"].get(key, {}), **found}
            elif key in ("", None):
                if not found.get("name"):
                    raise AssetError("name_required")
                if len(data["others"]) >= ASSETS_MAX:
                    raise AssetError("too_many", 409)
                key = f"#{data['next']}"
                data["others"].append({"id": data["next"], **found})
                data["next"] += 1
            else:
                row = next((r for r in data["others"] if f"#{r['id']}" == key), None)
                if row is None:
                    raise AssetError("not_found", 404)
                if "name" in found and not found["name"]:
                    raise AssetError("name_required")
                row.update(found)
            self._save(data)
            return str(key)

    def remove(self, key: object) -> str:
        """Forget an asset of its own, or the facts of a device that left the plans."""
        with self._lock:
            data = self._copy()
            if isinstance(key, str) and key in data["devices"]:
                if any(d["id"] == key for d in self._floor_devices()):
                    raise AssetError("on_plan", 409)
                name = data["devices"].pop(key).get("name") or key
            else:
                row = next((r for r in data["others"] if f"#{r['id']}" == key), None)
                if row is None:
                    raise AssetError("not_found", 404)
                data["others"].remove(row)
                name = row.get("name", "")
            self._save(data)
            return name

    def old_ranges(self) -> list[dict]:
        with self._lock:
            return self._copy()["ranges"]

    def add_range(self, fields: object) -> dict:
        if self.ip_plan is not None:
            raise AssetError("use_ip_plan", 409)
        with self._lock:
            data = self._copy()
            if len(data["ranges"]) >= plan.RANGES_MAX:
                raise AssetError("too_many", 409)
            item = {**plan.new_range(fields, data["ranges"]), "id": data["next"]}
            data["ranges"] = sorted(data["ranges"] + [item],
                                    key=lambda r: tuple(int(p) for p in r["first"].split(".")))
            data["next"] += 1
            self._save(data)
            return item

    def _range(self, data: dict, number: int) -> dict:
        found = next((r for r in data["ranges"] if r["id"] == number), None)
        if found is None:
            raise AssetError("not_found", 404)
        return found

    def remove_range(self, number: int) -> str:
        if self.ip_plan is not None:
            raise AssetError("use_ip_plan", 409)
        with self._lock:
            data = self._copy()
            found = self._range(data, number)
            data["ranges"].remove(found)
            self._save(data)
            return found["name"]

    def suggest(self, number: int, ask: Callable[[str], str | None]) -> dict:
        if self.ip_plan is None:
            with self._lock:
                item = self._range(self._copy(), number)
        else:
            try:
                item = next((r for r in ip_plan.as_asset_ranges(self.ip_plan()[0]) if r["id"] == number), None)
            except ip_plan.PlanError:
                raise AssetError("plan_unreadable", 500) from None
            if item is None:
                raise AssetError("not_found", 404)
        return plan.suggest(item, self.assets(), ask)

    # ── spreadsheets ────────────────────────────────────────────────────────

    def export_csv(self) -> str:
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(COLUMNS)
        for row in self.assets():
            cells = [str(row.get(c, "")) for c in COLUMNS]
            # A cell a spreadsheet would run as a formula is shown as text.
            writer.writerow(["'" + c if c.startswith(_FORMULA) else c for c in cells])
        return "﻿" + out.getvalue()          # the mark Excel needs for Thai

    def import_csv(self, text: object, apply: bool) -> dict:
        """Read a sheet; change nothing unless *apply* and every row is good.

        A row finds its asset by device_id, else by serial; otherwise it is new.  An
        empty cell leaves what is there.
        """
        if not isinstance(text, str) or not text.strip():
            raise AssetError("empty_file")
        if len(text) > CSV_MAX:
            raise AssetError("file_too_large", 413)
        try:
            lines = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
        except csv.Error:
            raise AssetError("bad_csv") from None
        header = [h.strip().lower() for h in lines[0]]
        if not set(header) & {"name", "device_id", "serial"} or any(h and h not in COLUMNS for h in header):
            raise AssetError("bad_columns")
        body = [line for line in lines[1:] if any(c.strip() for c in line)]
        if len(body) > ROWS_MAX:
            raise AssetError("too_many_rows", 413)
        with self._lock:
            data = self._copy()
            on_plan = {d["id"] for d in self._floor_devices()}
            added = changed = 0
            errors: list[dict] = []
            for number, line in enumerate(body, 2):
                cells = {h: c.strip() for h, c in zip(header, line) if h}
                for name, cell in cells.items():       # undo the mark export adds
                    if cell.startswith("'") and cell[1:].startswith(_FORMULA):
                        cells[name] = cell[1:]
                try:
                    given = checked({k: v for k, v in cells.items() if k in FIELDS and v})
                    device_id = cells.get("device_id", "")
                    if device_id:
                        if device_id not in on_plan and device_id not in data["devices"]:
                            raise AssetError("unknown_device")
                        if device_id in on_plan:
                            given.pop("name", None)
                            given.pop("kind", None)
                        data["devices"][device_id] = {**data["devices"].get(device_id, {}), **given}
                        changed += 1
                        continue
                    same = next((r for r in data["others"]
                                 if given.get("serial") and r.get("serial") == given["serial"]), None)
                    if same is not None:
                        same.update(given)
                        changed += 1
                    elif not given.get("name"):
                        raise AssetError("name_required")
                    elif len(data["others"]) >= ASSETS_MAX:
                        raise AssetError("too_many")
                    else:
                        data["others"].append({"id": data["next"], **given})
                        data["next"] += 1
                        added += 1
                except AssetError as exc:
                    errors.append({"line": number, "code": exc.code})
            if apply and errors:
                raise AssetError("has_errors", 409)
            if apply:
                self._save(data)
        return {"added": added, "changed": changed, "errors": errors[:ERRORS_SHOWN],
                "error_count": len(errors), "applied": bool(apply)}
