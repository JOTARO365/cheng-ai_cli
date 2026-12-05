"""departments.yaml.  A department says what it is, how sensitive its data is, which tools it may use, which model it may use, and
whether a request may reach it through the tunnel.  A confidential department is never at isolation level 1 and never has a shell."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

DATA_CLASSES = ("public", "internal", "confidential")
LLM = ("any", "local", "cloud")
_ID = re.compile(r"[a-z][a-z0-9_]{1,31}")
_TOOL = re.compile(r"[a-z][a-z0-9_.]{1,47}")
CONFIDENTIAL_NEVER = frozenset({"shell", "web", "web_search", "web_fetch", "code_run"})
PERSONA_MAX = 4000
DEPTS_MAX = 64


class DeptError(ValueError):
    pass


@dataclass(frozen=True)
class Department:
    id: str
    name: str
    data_class: str = "internal"
    isolation: int = 2
    tools: tuple[str, ...] = ()
    persona: str = ""
    llm: str = "any"
    tunnel: str = "allowed"                        # allowed | denied (confidential: denied unless said otherwise... see parse)
    accepts_from: frozenset[str] = frozenset()     # departments that may hand a request to this one


@dataclass
class DeptConfig:
    departments: dict[str, Department] = field(default_factory=dict)
    dev_mode: bool = False

    def get(self, dept_id: object) -> Department | None:
        return self.departments.get(dept_id) if isinstance(dept_id, str) else None


def parse_departments(data: object, *, dev_mode: bool = False) -> DeptConfig:
    rows = data.get("departments") if isinstance(data, dict) else data
    if not isinstance(rows, list) or not rows or len(rows) > DEPTS_MAX:
        raise DeptError("departments_bad")
    out: dict[str, Department] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise DeptError("department_not_an_object")
        dept_id = row.get("id")
        if not isinstance(dept_id, str) or not _ID.fullmatch(dept_id) or dept_id in out:
            raise DeptError("id_bad_or_twice")
        name = row.get("name", dept_id)
        if not isinstance(name, str) or not name.strip() or len(name) > 60:
            raise DeptError("name_bad")
        data_class = row.get("data_class", "internal")
        if data_class not in DATA_CLASSES:
            raise DeptError("data_class_bad")
        isolation = row.get("isolation", 2)                                     # level 2 unless a person says otherwise
        if isolation not in (1, 2) or isinstance(isolation, bool):
            raise DeptError("isolation_bad")
        if isolation == 1 and data_class == "confidential" and not dev_mode:
            raise DeptError("confidential_needs_isolation_2")
        tools = row.get("tools", [])
        if not isinstance(tools, list) or len(tools) > 64 or not all(isinstance(t, str) and _TOOL.fullmatch(t) for t in tools):
            raise DeptError("tools_bad")
        if data_class == "confidential" and CONFIDENTIAL_NEVER & set(tools):
            raise DeptError("confidential_tool_forbidden")
        persona = row.get("persona", "")
        if not isinstance(persona, str) or len(persona) > PERSONA_MAX:
            raise DeptError("persona_bad")
        llm = row.get("llm_policy", {}).get("provider", "any") if isinstance(row.get("llm_policy", {}), dict) else None
        if llm not in LLM:
            raise DeptError("llm_policy_bad")
        if data_class == "confidential" and llm == "cloud":
            raise DeptError("confidential_cannot_use_cloud_only")
        channels = row.get("channels", {})
        tunnel = channels.get("tunnel", "denied" if data_class == "confidential" else "allowed") if isinstance(channels, dict) else None
        if tunnel not in ("allowed", "denied"):
            raise DeptError("tunnel_bad")
        accepts = row.get("accepts_handoff_from", [])
        if not isinstance(accepts, list) or not all(isinstance(a, str) and _ID.fullmatch(a) for a in accepts):
            raise DeptError("handoff_list_bad")
        out[dept_id] = Department(dept_id, name.strip(), data_class, isolation, tuple(tools), persona, llm, tunnel, frozenset(accepts))
    for d in out.values():
        if d.id in d.accepts_from or not d.accepts_from <= set(out):
            raise DeptError("handoff_list_bad")
    return DeptConfig(out, dev_mode)


def load_departments(path: str | Path, *, dev_mode: bool = False) -> DeptConfig:
    p = Path(path)
    text = p.read_text(encoding="utf-8")                     # no file: the caller decides; departments are not guessed
    if p.suffix.lower() == ".json":
        return parse_departments(json.loads(text), dev_mode=dev_mode)
    import yaml
    return parse_departments(yaml.safe_load(text), dev_mode=dev_mode)
