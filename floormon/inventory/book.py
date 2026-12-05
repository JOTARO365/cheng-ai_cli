"""What is installed on each device, how old it is, what its settings are, and where they differ from the baseline.

Everything is reported by a person or a tool (the API, or later the agent); nothing here reaches into a
device.  Each report is compared with the last one, and every difference is written to that device's
history with who reported it and whether a change request (floormon/change) covers it: a setting that
changed with no change record in that time is shown as *unplanned*.  Kept in one JSON file
(data/inventory/inventory.json); the file is written to a temporary name and renamed.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from floormon.inventory import rules
from floormon.inventory.rules import InventoryError

log = logging.getLogger(__name__)
COVER = timedelta(hours=1)                 # a change counts for a difference seen this long before or after its window
RECENT_DAYS = 7


def _blank() -> dict:
    return {"software": None, "config": None, "lifecycle": {"purchased": "", "stage": "active", "eol_override": ""}, "history": []}


def _empty() -> dict:
    return {"version": 1, "devices": {}, "baselines": {}, "policy": {"version": 0, "allowed": [], "prohibited": [], "by": "", "at": ""}}


class Inventory:
    def __init__(self, path: Path | None, devices: Callable[[], list[dict]], *,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 covering: Callable[[list[str], datetime], list[str]] = lambda labels, moment: [],
                 audit: Callable[..., None] = lambda event, **fields: None) -> None:
        """*devices()* gives the register's rows (device_id, name, kind, warranty_until); *covering(labels, moment)*
        gives the ids of change requests that cover a device (named by any of the labels) at that time."""
        self._path = Path(path) if path else None
        self._devices = devices
        self._now = clock
        self._covering = covering
        self._audit = audit
        self._lock = threading.RLock()
        self._data = _empty()
        self._load()

    # ── storage ────────────────────────────────────────────────────────────
    def _load(self) -> None:
        if self._path is None or not self._path.is_file():
            return
        try:
            loaded = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("devices"), dict):
                self._data = {**_empty(), **loaded}
        except (OSError, ValueError):
            # keep what is there for someone to look at, so the next save does not write over it
            try:
                os.replace(self._path, self._path.with_name(self._path.name + ".unreadable"))
            except OSError:
                pass
            log.warning("inventory: the file could not be read; it was set aside as .unreadable and the inventory starts empty")

    def _save(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temp = self._path.with_name(self._path.name + f".new{os.getpid()}")
        try:
            temp.write_text(json.dumps(self._data, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(temp, self._path)
        finally:
            temp.unlink(missing_ok=True)

    def _known(self, device_id: object) -> dict:
        if not isinstance(device_id, str) or not device_id:          # a spare with no id in the register cannot be reported on
            raise InventoryError("unknown_device", 404)
        for row in self._devices():
            if row.get("device_id") == device_id:
                return row
        raise InventoryError("unknown_device", 404)

    def _entry(self, device_id: str) -> dict:
        return self._data["devices"].setdefault(device_id, _blank())

    def _event(self, entry: dict, kind: str, by: str, source: str, labels: list[str] | None = None, **detail: Any) -> dict:
        moment = self._now()
        covered = self._covering([x for x in (labels or []) if x], moment) if kind in ("config", "software") else []
        event = {"ts": moment.isoformat(timespec="seconds"), "kind": kind, "by": by, "source": source, **detail, "covered_by": covered}
        entry["history"].append(event)
        del entry["history"][:-rules.HISTORY_MAX]
        return event

    # ── reports ────────────────────────────────────────────────────────────
    def report_software(self, device_id: str, items: object, *, by: str, source: str = "manual") -> dict:
        """The full list of what is installed right now.  Returns what differs from the last list."""
        row = self._known(device_id)
        new = rules.software_items(items)
        source = rules.text(source, "source", 30)
        with self._lock:
            entry = self._entry(device_id)
            old = (entry["software"] or {}).get("snapshot")
            before = {s["name"].casefold(): s for s in old or []}
            after = {s["name"].casefold(): s for s in new}
            diff = {"added": sorted(after[k]["name"] for k in after.keys() - before.keys()),
                    "removed": sorted(before[k]["name"] for k in before.keys() - after.keys()),
                    "changed": sorted(f"{after[k]['name']} {before[k]['version']} -> {after[k]['version']}"
                                      for k in after.keys() & before.keys() if after[k]["version"] != before[k]["version"])}
            entry["software"] = {"snapshot": new, "reported_at": self._now().isoformat(timespec="seconds"), "source": source, "by": by}
            if old is not None and any(diff.values()):
                self._event(entry, "software", by, source, labels=[row.get("name", ""), device_id], **{k: v[:20] for k, v in diff.items()})
            self._save()
        self._audit("inventory_software", device=device_id, by=by, added=len(diff["added"]), removed=len(diff["removed"]))
        return {**diff, "first_report": old is None, "flags": rules.software_flags(new, self._data["policy"])}

    def report_config(self, device_id: str, values: object, *, by: str, source: str = "manual") -> dict:
        """The settings reported now (setting -> value).  Returns what changed since the last report and where it differs from the baseline."""
        row = self._known(device_id)
        new = rules.config_values(values)
        source = rules.text(source, "source", 30)
        with self._lock:
            entry = self._entry(device_id)
            old = (entry["config"] or {}).get("values")
            changes = []
            if old is not None:
                for key in sorted(old.keys() | new.keys()):
                    if old.get(key) != new.get(key):
                        changes.append({"key": key, "old": old.get(key), "new": new.get(key)})
            entry["config"] = {"values": new, "reported_at": self._now().isoformat(timespec="seconds"), "source": source, "by": by}
            unplanned = []
            for item in changes:
                event = self._event(entry, "config", by, source, labels=[row.get("name", ""), device_id], **item)
                if not event["covered_by"]:
                    unplanned.append(item["key"])
            self._save()
            found = self._drift(row, new)
        self._audit("inventory_config", device=device_id, by=by, changed=len(changes), unplanned=len(unplanned))
        return {"changes": changes, "unplanned": unplanned, "first_report": old is None, "drift": found}

    # ── lifecycle ──────────────────────────────────────────────────────────
    def set_lifecycle(self, device_id: str, fields: object, *, by: str) -> dict:
        self._known(device_id)
        if not isinstance(fields, dict):
            raise InventoryError("bad_request")
        with self._lock:
            entry = self._entry(device_id)
            life = dict(entry["lifecycle"])
            if "purchased" in fields:
                life["purchased"] = rules.day(fields["purchased"], "purchased")
            if "eol_override" in fields:
                life["eol_override"] = rules.day(fields["eol_override"], "eol_override")
            if "stage" in fields:
                if fields["stage"] not in rules.STAGES:
                    raise InventoryError("bad_stage")
                life["stage"] = fields["stage"]
            if life != entry["lifecycle"]:
                entry["lifecycle"] = life
                self._event(entry, "lifecycle", by, "manual", stage=life["stage"], purchased=life["purchased"], eol_override=life["eol_override"])
                self._save()
        self._audit("inventory_lifecycle", device=device_id, by=by)
        return life

    # ── baselines and the software policy ──────────────────────────────────
    def set_baseline(self, name: object, kinds: object, expected: object, *, by: str) -> dict:
        """A baseline is the settings a kind of device should have.  Each save is a new version; the last few are kept."""
        if not isinstance(name, str) or not rules.BASELINE_NAME.match(name):
            raise InventoryError("bad_name")
        if not isinstance(kinds, list) or not all(isinstance(k, str) and 0 < len(k) <= 20 for k in kinds) or len(kinds) > 20:
            raise InventoryError("bad_kinds")
        wanted = rules.config_values(expected)
        if not wanted:
            raise InventoryError("bad_config")
        with self._lock:
            old = self._data["baselines"].get(name)
            record = {"version": (old["version"] + 1) if old else 1, "kinds": sorted(set(kinds)), "expected": wanted, "by": by,
                      "at": self._now().isoformat(timespec="seconds"),
                      "previous": ([{k: old[k] for k in ("version", "kinds", "expected", "by", "at")}, *old.get("previous", [])][:10]) if old else []}
            if old and all(old[k] == record[k] for k in ("kinds", "expected")):
                return old                                              # nothing changed: no new version
            self._data["baselines"][name] = record
            self._save()
        self._audit("inventory_baseline", name=name, version=record["version"], by=by)
        return record

    def remove_baseline(self, name: object, *, by: str) -> None:
        with self._lock:
            if not isinstance(name, str) or name not in self._data["baselines"]:
                raise InventoryError("no_such_baseline", 404)
            del self._data["baselines"][name]
            self._save()
        self._audit("inventory_baseline_removed", name=name, by=by)

    def set_policy(self, allowed: object, prohibited: object, *, by: str) -> dict:
        allow, forbid = rules.patterns(allowed, "allowed"), rules.patterns(prohibited, "prohibited")
        with self._lock:
            old = self._data["policy"]
            if allow == old["allowed"] and forbid == old["prohibited"]:
                return old
            self._data["policy"] = {"version": old["version"] + 1, "allowed": allow, "prohibited": forbid, "by": by,
                                    "at": self._now().isoformat(timespec="seconds")}
            self._save()
        self._audit("inventory_policy", version=self._data["policy"]["version"], by=by)
        return self._data["policy"]

    # ── looking ────────────────────────────────────────────────────────────
    def _drift(self, row: dict, values: dict[str, str] | None) -> list[dict]:
        found = []
        for name, baseline in sorted(self._data["baselines"].items()):
            if baseline["kinds"] and row.get("kind") not in baseline["kinds"]:
                continue
            found += [{**d, "baseline": name, "baseline_version": baseline["version"]} for d in rules.drift(baseline["expected"], values)]
        return found

    def device(self, device_id: str) -> dict:
        row = self._known(device_id)
        with self._lock:
            entry = json.loads(json.dumps(self._data["devices"].get(device_id) or _blank()))
            policy = dict(self._data["policy"])
        today = self._now().astimezone().date()
        snapshot = (entry["software"] or {}).get("snapshot", [])
        values = (entry["config"] or {}).get("values")
        recent = (self._now() - timedelta(days=RECENT_DAYS)).isoformat()
        unplanned = [e for e in entry["history"] if e["kind"] in ("config", "software") and e["ts"] >= recent and not e["covered_by"]]
        return {"device_id": device_id, "name": row.get("name", ""), "kind": row.get("kind", ""),
                "software": {"reported_at": (entry["software"] or {}).get("reported_at", ""), "count": len(snapshot), "items": snapshot,
                             "flags": rules.software_flags(snapshot, policy)},
                "config": {"reported_at": (entry["config"] or {}).get("reported_at", ""), "values": values or {}, "drift": self._drift(row, values)},
                "lifecycle": rules.lifecycle(row.get("kind", ""), entry["lifecycle"], row.get("warranty_until", ""), today),
                "unplanned_recent": unplanned[-20:], "history": entry["history"][-50:], "rules": rules.RULES}

    def fleet(self) -> dict:
        """One line per device with only the counts, and the baselines and policy in force."""
        out = []
        for row in self._devices():
            if not row.get("device_id"):
                continue
            view = self.device(row["device_id"])
            out.append({"device_id": view["device_id"], "name": view["name"], "kind": view["kind"], "stage": view["lifecycle"]["stage"],
                        "lifecycle_flags": view["lifecycle"]["flags"], "end_of_life": view["lifecycle"]["end_of_life"], "software_reported": bool(view["software"]["reported_at"]),
                        "config_reported": bool(view["config"]["reported_at"]),
                        "software_flags": len(view["software"]["flags"]), "drift": sum(d["state"] == "differs" for d in view["config"]["drift"]),
                        "unplanned_recent": len(view["unplanned_recent"])})
        with self._lock:
            return {"devices": sorted(out, key=lambda d: (-(d["drift"] + d["software_flags"] + d["unplanned_recent"]), d["name"].casefold())),
                    "baselines": json.loads(json.dumps(self._data["baselines"])), "policy": dict(self._data["policy"]), "rules": rules.RULES}
