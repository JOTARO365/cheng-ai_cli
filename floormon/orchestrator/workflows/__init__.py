"""Workflow tables per department (T-41): which event kind goes through which nodes and tools.  A model may draft one; a draft is only a file
until it is activated, and activating or rolling back is an R3 approval (an IT administrator asks, the owner or another administrator
approves).  Versions are never overwritten.  A department with no active workflow runs nothing."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from floormon.approvals.service import ApprovalError, Approvals
from floormon.orchestrator.tools import Node

KIND = re.compile(r"[a-z][a-z0-9_.]{1,47}")
DEPT = re.compile(r"[a-z][a-z0-9_]{1,31}")
ROUTES_MAX, STEPS_MAX, KEEP_VERSIONS = 32, 12, 200


class WorkflowError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def validate(workflow: object, nodes: dict[str, Node]) -> dict:
    """The draft as a clean table, or a refusal.  Every step names a node that exists and a tool that node was given."""
    if not isinstance(workflow, dict) or set(workflow) != {"routes"} or not isinstance(workflow["routes"], dict):
        raise WorkflowError("bad_workflow")
    routes = workflow["routes"]
    if not routes or len(routes) > ROUTES_MAX:
        raise WorkflowError("bad_workflow")
    clean: dict[str, list[dict]] = {}
    for kind, steps in routes.items():
        if not isinstance(kind, str) or not KIND.fullmatch(kind) or not isinstance(steps, list) or not steps or len(steps) > STEPS_MAX:
            raise WorkflowError("bad_route")
        out = []
        for step in steps:
            if not isinstance(step, dict) or set(step) != {"node", "tool"}:
                raise WorkflowError("bad_step")
            node = nodes.get(step["node"]) if isinstance(step["node"], str) else None
            if node is None or step["tool"] not in node.tools:
                raise WorkflowError("step_outside_the_allowlist")
            out.append({"node": step["node"], "tool": step["tool"]})
        clean[kind] = out
    return {"routes": clean}


def digest(workflow: dict) -> str:
    return hashlib.sha256(json.dumps(workflow, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def _args(dept: str, version: int, workflow: dict) -> dict:
    return {"department": dept, "version": str(version), "digest": digest(workflow)}


class WorkflowStore:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

    def _dept(self, dept: object) -> Path:
        if not isinstance(dept, str) or not DEPT.fullmatch(dept):
            raise WorkflowError("bad_department")
        return self.folder / dept

    def _write(self, path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, path)

    def draft(self, dept: str, workflow: object, nodes: dict[str, Node], author: str = "") -> int:
        """Keeps a checked draft as the next version.  It is not active, and an existing version is never overwritten."""
        clean = validate(workflow, nodes)
        folder = self._dept(dept)
        existing = [int(p.stem[1:]) for p in folder.glob("v*.json") if p.stem[1:].isdigit()] if folder.is_dir() else []
        version = max(existing, default=0) + 1
        if version > KEEP_VERSIONS:
            raise WorkflowError("too_many_versions")
        self._write(folder / f"v{version}.json", {"version": version, "author": str(author)[:64], "workflow": clean})
        return version

    def get(self, dept: str, version: int) -> dict:
        path = self._dept(dept) / f"v{int(version)}.json"
        if not path.is_file():
            raise WorkflowError("no_such_version")
        return json.loads(path.read_text(encoding="utf-8"))["workflow"]

    def _pointer(self, dept: str) -> dict:
        path = self._dept(dept) / "active.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"active": 0, "history": []}

    def active(self, dept: str) -> dict | None:
        """The workflow now in force, or None (then nothing runs for that department).  It is checked against the digest that was approved."""
        pointer = self._pointer(dept)
        if not pointer["active"]:
            return None
        workflow = self.get(dept, pointer["active"])
        if digest(workflow) != pointer.get("digest"):
            raise WorkflowError("changed_after_approval")
        return workflow

    def active_version(self, dept: str) -> int:
        return int(self._pointer(dept)["active"])

    def _set(self, dept: str, version: int, workflow: dict, history: list[int]) -> None:
        self._write(self._dept(dept) / "active.json", {"active": version, "digest": digest(workflow), "history": history[-KEEP_VERSIONS:]})


def request_activation(approvals: Approvals, store: WorkflowStore, *, requester: str, role: str, dept: str, version: int) -> dict:
    workflow = store.get(dept, version)
    return approvals.request(requester_sub=requester, requester_kind="human", requester_role=role, action_type="workflow.activate",
                             args=_args(dept, version, workflow), target_ref=f"department:{dept}")


def activate(approvals: Approvals, store: WorkflowStore, approval_id: str, dept: str, version: int) -> None:
    """After the approval: spends it (it must be for exactly this version with exactly this content) and moves the pointer."""
    workflow = store.get(dept, version)
    approvals.consume(approval_id, _args(dept, version, workflow))
    pointer = store._pointer(dept)
    history = list(pointer["history"]) + ([pointer["active"]] if pointer["active"] else [])
    store._set(dept, version, workflow, history)
    approvals.finish(approval_id, "done", f"workflow v{version} active")


def request_rollback(approvals: Approvals, store: WorkflowStore, *, requester: str, role: str, dept: str) -> dict:
    history = store._pointer(dept)["history"]
    if not history:
        raise WorkflowError("nothing_to_roll_back_to")
    version = history[-1]
    return approvals.request(requester_sub=requester, requester_kind="human", requester_role=role, action_type="workflow.rollback",
                             args=_args(dept, version, store.get(dept, version)), target_ref=f"department:{dept}")


def rollback(approvals: Approvals, store: WorkflowStore, approval_id: str, dept: str) -> int:
    pointer = store._pointer(dept)
    if not pointer["history"]:
        raise WorkflowError("nothing_to_roll_back_to")
    version = pointer["history"][-1]
    workflow = store.get(dept, version)
    approvals.consume(approval_id, _args(dept, version, workflow))
    store._set(dept, version, workflow, pointer["history"][:-1])
    approvals.finish(approval_id, "done", f"workflow rolled back to v{version}")
    return version


def ask_model_for_a_draft(provider: Any, dept: str, nodes: dict[str, Node], event_kinds: list[str]) -> dict:
    """Asks the model for a table and returns it only if it passes validate.  The model sees names, never data."""
    listing = "\n".join(f"{n.name} ({n.role}): {', '.join(n.tools)}" for n in nodes.values())
    prompt = (f"Draft a workflow table for the department {dept}. Answer with one JSON object: "
              '{"routes": {"<event kind>": [{"node": "<node>", "tool": "<tool>"}]}}. Use only these nodes and tools:\n' + listing +
              "\nEvent kinds: " + ", ".join(k for k in event_kinds if KIND.fullmatch(k)))
    result = provider.chat([{"role": "user", "content": prompt}], max_tokens=800, temperature=0.2)
    decoder, text = json.JSONDecoder(), result.text
    start = text.find("{")
    try:
        found, _ = decoder.raw_decode(text, start) if start >= 0 else (None, 0)
    except ValueError:
        found = None
    return validate(found, nodes)
