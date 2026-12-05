from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from floormon.approvals.service import ApprovalError, Approvals
from floormon.departments.core import DeptConfig

SHOWN = ("department", "kind", "name", "data_class", "isolation")


def _args(row: dict, kind: str) -> dict:
    return {"department": row["id"], "kind": kind, "name": row["name"], "data_class": row["data_class"], "isolation": int(row["isolation"])}


def request_add(approvals: Approvals, *, requester: str, role: str, kind: str, row: dict) -> dict:
    """Asks for the new department.  Everything the approver sees is in the arguments; the tools and the persona come from the template."""
    return approvals.request(requester_sub=requester, requester_kind="human", requester_role=role, action_type="departments.add",
                             args=_args(row, kind), target_ref=f"department:{row['id']}")


def check_of(spec: dict) -> str:
    text = "|".join(str(spec[k]) for k in ("approval", "dept", "kind", "isolation", "data_class"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def command_file(folder: Path, approval_id: str, row: dict, kind: str) -> Path:
    """What a person's script reads to make the folders, the operating-system user and the database role of the department.  It names
    the department and its approval; the script re-checks the name and that the approval is used."""
    spec = {"approval": approval_id, "dept": row["id"], "kind": kind, "isolation": row["isolation"], "data_class": row["data_class"]}
    # the script rebuilds this text from the other fields and compares: approval|dept|kind|isolation|data_class
    spec["sha256"] = check_of(spec)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{row['id']}.json"
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(spec, fh, indent=2)
    os.replace(tmp, path)
    return path


def apply_add(approvals: Approvals, approval_id: str, *, kind: str, row: dict, config_file: Path, commands: Path) -> Path:
    """After the approval: use it once (it must be for exactly this department), add the row to departments.yaml and write the command
    file.  The department's folders, user and role are made by a person running the script."""
    approvals.consume(approval_id, _args(row, kind))
    import yaml
    data: Any = yaml.safe_load(config_file.read_text(encoding="utf-8")) if config_file.is_file() else {}
    rows = list((data or {}).get("departments", []))
    if any(r.get("id") == row["id"] for r in rows):
        approvals.finish(approval_id, "failed", "already there")
        raise ApprovalError("already_exists", 409)
    rows.append(row)
    fd, tmp = tempfile.mkstemp(dir=config_file.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        yaml.safe_dump({"departments": rows}, fh, allow_unicode=True, sort_keys=False)
    os.replace(tmp, config_file)
    path = command_file(commands, approval_id, row, kind)
    approvals.finish(approval_id, "done", "config written; folders await the script")
    return path
