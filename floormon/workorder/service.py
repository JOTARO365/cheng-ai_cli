"""The work orders and what happens to them on site.  The server is the truth for status: a phone that was offline sends what it did with the
status it last saw, and anything that no longer fits is refused and reported, never forced.  Ticking a step, a note, a photo name and feedback
only add; they do not conflict."""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from floormon.work import triage
from floormon.workorder.schema import WorkOrderError, validate

IT_ROLES = ("owner", "it_admin", "it_staff", "admin")
EXPERT_ROLES = ("it_admin", "owner", "admin")                      # may confirm a locked step
NEXT = {"open": ("en_route", "on_site", "escalated"), "en_route": ("on_site", "escalated"), "on_site": ("verifying", "escalated"),
        "verifying": ("done", "escalated", "on_site"), "done": (), "escalated": ("on_site", "done")}
VERDICTS = ("ok", "wrong", "missing")
NOTE_MAX, PHOTOS_MAX, OPS_MAX, ORDERS_MAX = 500, 10, 50, 2000
_PHOTO = re.compile(r"[A-Za-z0-9_.-]{1,64}")


class Conflict(Exception):
    pass


class WorkOrders:
    def __init__(self, path: Path | None, *, audit: Callable[..., None] = lambda event, **f: None,
                 on_feedback: Callable[[dict], None] | None = None) -> None:
        self._path, self._audit, self._lock = path, audit, threading.RLock()
        self._on_feedback = on_feedback
        self._rows: dict[str, dict] = {}
        if path is not None and Path(path).is_file():
            try:
                self._rows = json.loads(Path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._rows = {}

    def _save(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self._rows, fh)
        os.replace(tmp, self._path)

    # ── making and reading ──────────────────────────────────────────────────

    def add(self, wo: dict, assignee: str) -> dict:
        wo = validate(copy.deepcopy(wo))
        with self._lock:
            if len(self._rows) >= ORDERS_MAX or wo["wo_id"] in self._rows:
                raise WorkOrderError("cannot_add")
            wo["assignee_ref"] = str(assignee)[:64]
            self._rows[wo["wo_id"]] = {"rev": 1, "wo": wo, "done": [], "confirmed": [], "escalation": ""}
            self._save()
        self._audit("workorder_added", wo=wo["wo_id"])
        return self.view(wo["wo_id"], assignee, "it_staff")

    def _row(self, wo_id: object) -> dict:
        row = self._rows.get(wo_id) if isinstance(wo_id, str) else None
        if row is None:
            raise WorkOrderError("not_found")
        return row

    def _allowed(self, row: dict, user: str, role: str) -> None:
        if role not in IT_ROLES and row["wo"]["assignee_ref"] != user:
            raise WorkOrderError("not_yours")

    def view(self, wo_id: str, user: str, role: str) -> dict:
        with self._lock:
            row = self._row(wo_id)
            self._allowed(row, user, role)
            out = copy.deepcopy(row["wo"])
            return {"rev": row["rev"], "wo": out, "done": list(row["done"]), "confirmed": list(row["confirmed"]), "escalation": row["escalation"]}

    def mine(self, user: str, role: str) -> list[dict]:
        with self._lock:
            return [self.view(i, user, role) for i, r in self._rows.items() if role in IT_ROLES or r["wo"]["assignee_ref"] == user]

    # ── what happens on site ────────────────────────────────────────────────

    def _apply(self, row: dict, op: dict, user: str, role: str, base_status: str | None) -> None:
        wo, kind = row["wo"], op.get("type")
        steps = {s["step_id"]: s for s in wo["fix_steps"]}
        step_id = op.get("step_id")
        if kind == "step_done":
            if step_id not in steps:
                raise WorkOrderError("no_such_step")
            if steps[step_id].get("locked") and step_id not in row["confirmed"]:
                raise WorkOrderError("locked_step_needs_an_expert")
            if wo["status"] in ("done",):
                raise Conflict("order_is_closed")
            if step_id not in row["done"]:
                row["done"].append(step_id)
        elif kind == "confirm_locked":
            if role not in EXPERT_ROLES:
                raise WorkOrderError("expert_only")
            if step_id not in steps or not steps[step_id].get("locked"):
                raise WorkOrderError("no_such_step")
            if step_id not in row["confirmed"]:
                row["confirmed"].append(step_id)
        elif kind == "confirm_all_locked":                                      # an expert has read the whole order: every locked step at once (T-25: a third of ordinary steps lock)
            if role not in EXPERT_ROLES:
                raise WorkOrderError("expert_only")
            for sid, step in steps.items():
                if step.get("locked") and sid not in row["confirmed"]:
                    row["confirmed"].append(sid)
        elif kind == "note":
            text = triage.clean(op.get("text"), NOTE_MAX, lines=True)
            if not text or triage._scrub(text) != text:
                raise WorkOrderError("bad_note")
            wo["report"]["notes"] = (wo["report"]["notes"] + "\n" + text).strip()[-4000:]
        elif kind == "photo":
            name = op.get("name")
            if not isinstance(name, str) or not _PHOTO.fullmatch(name) or len(wo["report"]["photos"]) >= PHOTOS_MAX:
                raise WorkOrderError("bad_photo")
            if name not in wo["report"]["photos"]:
                wo["report"]["photos"].append(name)
        elif kind == "feedback":
            if step_id not in steps or op.get("verdict") not in VERDICTS:
                raise WorkOrderError("bad_feedback")
            entry = {"step_id": step_id, "verdict": op["verdict"], "note": triage.clean(op.get("note"), 200)}
            if entry not in wo["report"]["step_feedback"]:                     # the same batch twice adds nothing
                wo["report"]["step_feedback"].append(entry)
                row.setdefault("fresh_feedback", []).append(entry)
        elif kind in ("stop_if", "help"):
            if kind == "stop_if":
                if step_id not in steps or not steps[step_id].get("stop_if"):
                    raise WorkOrderError("no_stop_condition")
                reason = f"stop_if at {step_id}"
            else:
                reason = "asked for help"
            if wo["status"] != "escalated" and wo["status"] != "done":
                wo["status"], row["escalation"] = "escalated", reason
        elif kind == "status":
            to = op.get("to")
            if base_status is not None and base_status != wo["status"] and to != wo["status"]:
                raise Conflict(f"status_moved_on:{wo['status']}")           # the phone saw an older status: the server's stands
            if to == wo["status"]:
                return
            if to not in NEXT.get(wo["status"], ()):
                raise WorkOrderError("bad_transition")
            if to == "done" and wo["status"] != "verifying" and role not in IT_ROLES:
                raise WorkOrderError("verify_first")
            wo["status"] = to
        else:
            raise WorkOrderError("bad_op")

    def sync(self, wo_id: str, user: str, role: str, ops: object, base_rev: object = None, base_status: object = None) -> dict:
        """A batch of what the person did, possibly while offline.  Each op is applied or refused on its own; the answer lists the refusals."""
        if not isinstance(ops, list) or len(ops) > OPS_MAX or not all(isinstance(o, dict) for o in ops):
            raise WorkOrderError("bad_ops")
        base = base_status if isinstance(base_status, str) else None
        with self._lock:
            row = self._row(wo_id)
            self._allowed(row, user, role)
            before = copy.deepcopy(row)
            applied, refused = 0, []
            already = set(row["confirmed"])
            for i, op in enumerate(ops):
                trial = copy.deepcopy(row)
                try:
                    self._apply(trial, op, user, role, base)
                except (WorkOrderError, Conflict) as err:
                    refused.append({"index": i, "type": str(op.get("type"))[:20], "why": err.code if isinstance(err, WorkOrderError) else err.args[0]})
                    continue
                row.clear()
                row.update(trial)
                applied += 1
            fresh = row.pop("fresh_feedback", []) if applied else []
            if applied:
                row["rev"] += 1
                self._save()
            elif row != before:
                row.clear(); row.update(before)
        for entry in fresh:
            if entry["verdict"] in ("wrong", "missing") and self._on_feedback is not None:
                wo = row["wo"]
                try:
                    self._on_feedback({**entry, "wo_id": wo_id, "case_id": wo.get("case_id", ""), "device_id": (wo["location"]["device_ids"] or [""])[0],
                                       "playbook_id": wo["source"].get("playbook_id", ""), "by": user})
                except Exception:  # noqa: BLE001 - the work order is kept even if the case log is not
                    self._audit("workorder_feedback_lost", wo=wo_id)
        self._audit("workorder_sync", wo=wo_id, applied=applied, refused=len(refused))
        out = {"applied": applied, "refused": refused, **self.view(wo_id, user, role)}
        out["confirmed_now"] = sorted(set(out["confirmed"]) - already)      # the HTTP layer writes these to the audit trail with the person's name
        return out
