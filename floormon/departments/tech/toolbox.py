from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from floormon.departments.core import Department

READ_LEVEL = "R1"                       # the lowest level in the approvals table: a read; nothing here is higher
FORBIDDEN = frozenset({"shell", "run_command", "exec", "code_run", "web", "web_search", "web_fetch", "write_file", "git.push", "git.commit", "deploy"})
PROPOSAL_KINDS = ("restart_service", "open_port", "close_port", "apply_patch", "change_config", "renew_certificate", "edit_dns", "run_backup", "other")
ARG_MAX = 100
_ARG = re.compile(r"[\w.:/ -]{0,100}")


class ToolError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ToolSpec:
    name: str
    summary: str
    args: tuple[str, ...] = ()
    risk: str = READ_LEVEL
    writes: bool = False


class ToolBox:
    """What one department's agent can call.  Built from the department's tool list and the specs of its kind: a name with no spec is
    refused, a spec that writes or has a level above a read is refused, and so is a name on the forbidden list."""

    def __init__(self, dept: Department, specs: dict[str, ToolSpec], impl: dict[str, Callable[..., Any]]) -> None:
        for spec in specs.values():
            if spec.writes or spec.risk != READ_LEVEL or spec.name in FORBIDDEN:
                raise ToolError("spec_not_read_only")
        for name in dept.tools:
            if name in FORBIDDEN or name not in specs or name not in impl:
                raise ToolError("unknown_tool")
        self.dept = dept
        self._specs = {n: specs[n] for n in dept.tools}
        self._impl = {n: impl[n] for n in dept.tools}
        self.proposals: list[dict] = []

    def names(self) -> list[str]:
        return sorted(self._specs)

    def call(self, tool: object, /, **args: object) -> Any:
        spec = self._specs.get(tool) if isinstance(tool, str) else None
        if spec is None:
            raise ToolError("tool_not_allowed")
        if set(args) - set(spec.args):
            raise ToolError("bad_arguments")
        for value in args.values():
            if not isinstance(value, str) or not _ARG.fullmatch(value):
                raise ToolError("bad_arguments")
        return self._impl[spec.name](**args)

    def propose(self, kind: object, target: object, reason: object) -> dict:
        """A change is written down for a person.  Nothing is called, nothing is changed, and the record says so."""
        if kind not in PROPOSAL_KINDS or not isinstance(target, str) or not _ARG.fullmatch(target) or not isinstance(reason, str):
            raise ToolError("bad_proposal")
        item = {"status": "proposal", "executed": False, "department": self.dept.id, "kind": kind, "target": target, "reason": reason[:300],
                "needs": "a person to approve and do it"}
        self.proposals.append(item)
        return item
