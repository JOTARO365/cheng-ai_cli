"""Tool wrappers for the orchestrator (T-40).  Every tool is a typed function with a fixed argument shape.  A node either reads content that
may be hostile ("reader": read tools only, nothing that writes or sends) or acts ("actor": write tools, and its arguments come from a checked
proposal, never from free text).  A write goes only through the dispatcher, which spends a bound, single-use approval and talks to the doer
over the signed channel; there is no other path here to a change.  The checks are in code, outside the model."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from floormon.work import triage

READ, WRITE = "read", "write"
READER, ACTOR = "reader", "actor"
TEXT_MAX = 2000
_TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


class ToolRefused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Arg:
    kind: str                                    # "token" (short id, no spaces) | "text" (free text: readers only) | "int"
    required: bool = True
    choices: tuple[str, ...] = ()
    low: int = 0
    high: int = 1_000_000


@dataclass(frozen=True)
class Tool:
    name: str
    kind: str                                    # READ | WRITE
    args: dict[str, Arg] = field(default_factory=dict)
    handler: Callable[..., Any] = lambda **kw: None
    action_type: str = ""                        # for a WRITE tool: the row of the approvals table it needs


@dataclass(frozen=True)
class Node:
    name: str
    role: str                                    # READER | ACTOR
    tools: tuple[str, ...]


class Toolbox:
    def __init__(self, tools: list[Tool], dispatcher: Any = None) -> None:
        self._tools = {t.name: t for t in tools}
        if len(self._tools) != len(tools):
            raise ToolRefused("tool_twice")
        for t in tools:
            if t.kind not in (READ, WRITE) or (t.kind == WRITE and not t.action_type):
                raise ToolRefused("tool_badly_defined")
            if t.kind == WRITE and any(a.kind == "text" for a in t.args.values()):
                raise ToolRefused("write_tool_takes_free_text")      # what an actor does is chosen from checked values, not from words
        self._dispatcher = dispatcher

    def node(self, name: str, role: str, tools: list[str]) -> Node:
        """A node is made once, with the tools it may use; a reader cannot be given a write tool."""
        if role not in (READER, ACTOR) or any(t not in self._tools for t in tools):
            raise ToolRefused("node_badly_defined")
        if role == READER and any(self._tools[t].kind == WRITE for t in tools):
            raise ToolRefused("reader_cannot_write")
        return Node(name, role, tuple(tools))

    @staticmethod
    def _check(tool: Tool, args: dict) -> dict:
        if not isinstance(args, dict) or set(args) - set(tool.args):
            raise ToolRefused("bad_arguments")
        clean: dict[str, Any] = {}
        for name, spec in tool.args.items():
            if name not in args:
                if spec.required:
                    raise ToolRefused("bad_arguments")
                continue
            value = args[name]
            if spec.kind == "int":
                if type(value) is not int or not spec.low <= value <= spec.high:
                    raise ToolRefused("bad_arguments")
            elif spec.kind == "token":
                if not isinstance(value, str) or not _TOKEN.fullmatch(value) or (spec.choices and value not in spec.choices):
                    raise ToolRefused("bad_arguments")
            elif spec.kind == "text":
                if not isinstance(value, str) or len(value) > TEXT_MAX:
                    raise ToolRefused("bad_arguments")
                value = triage.redact(value, TEXT_MAX, lines=True)
            else:
                raise ToolRefused("bad_arguments")
            clean[name] = value
        return clean

    def call(self, node: Node, tool_name: object, args: dict, approval_id: str = "") -> Any:
        tool = self._tools.get(tool_name) if isinstance(tool_name, str) else None
        if tool is None or tool.name not in node.tools:
            raise ToolRefused("tool_not_allowed")
        clean = self._check(tool, args)
        if tool.kind == READ:
            if approval_id:
                raise ToolRefused("approval_not_for_a_read")
            return tool.handler(**clean)
        if node.role != ACTOR:
            raise ToolRefused("reader_cannot_write")
        if self._dispatcher is None or not approval_id:
            raise ToolRefused("approval_needed")
        # the approval was asked for exactly these arguments; the dispatcher spends it once and checks them again
        return self._dispatcher.run(approval_id, clean)


def scheduler_status(read: Callable[[], dict]) -> Tool:
    """Reads the queue of the scheduler (§5.12).  Nothing in it can be changed through this tool."""
    return Tool("scheduler.status", READ, {}, lambda: read())


def lane_analyze(submit: Callable[[str, str], str], templates: tuple[str, ...] = ("claude.analyze",)) -> Tool:
    """Starts a read-only analysis job in a lane (§5.13).  Only the listed templates can be named; the text is redacted and cut."""
    return Tool("lane.analyze", READ, {"template": Arg("token", choices=templates), "prompt": Arg("text")}, lambda template, prompt: submit(template, prompt))
