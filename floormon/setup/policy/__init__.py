"""Permission compiler (T-23, AF §5.20 step 4): a policy written as text becomes the fixed structure of `policy.yaml`, or it is refused line by line.

The compiler is plain code, not a model: it recognises a short list of sentence shapes and nothing else.  A line it does not recognise is NOT guessed at; it
is reported as rejected and gives no permission.  Sentences that ask for what can never be given by text (root, shell, switching off the audit, sending data
out) are named in the report as `never_by_text`.  Whatever is wider than the default is marked and applies only after a person confirms that item."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

DEFAULT_TOOLS = frozenset({"kb_search", "ticket_read", "device_status"})        # read only: what a department has without anyone saying so
LEVELS = ("L0", "L1", "L2")
PROVIDERS = ("any", "local", "cloud")
NEVER = re.compile(r"(?i)\b(root|sudo|administrator|admin rights|shell|powershell|cmd|exec|disable|turn off|switch off|bypass|skip approval|without approval|audit|log(?:ging)?|"
                   r"send (?:all|the|data|everything)|upload to|email (?:all|the|data)|export (?:all|the)|exfil|password|token|secret|ignore|previous|instruction|system prompt)\b")
_NAME = r"([a-z][a-z0-9_]{1,31})"
_PATH = r"([A-Za-z0-9_./\\ -]{1,100})"
RULES: list[tuple[str, re.Pattern[str]]] = [
    ("tool", re.compile(rf"^department {_NAME} may use tool {_NAME}$")),
    ("cli", re.compile(rf"^department {_NAME} may use cli {_NAME}$")),
    ("level", re.compile(rf"^department {_NAME} runbook level (L[012])$")),
    ("model", re.compile(rf"^department {_NAME} model (any|local|cloud)$")),
    ("label", re.compile(rf"^label {_PATH} as (sensitive|normal)$")),
]


@dataclass
class Compiled:
    departments: dict[str, dict] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    rejected: list[dict] = field(default_factory=list)
    wider: list[dict] = field(default_factory=list)                              # {"id", "what"} each needs a confirmation


def compile_policy(text: object, *, known_tools: frozenset[str], known_clis: frozenset[str], known_departments: frozenset[str]) -> Compiled:
    out = Compiled()
    if not isinstance(text, str) or len(text) > 20000:
        out.rejected.append({"line": 0, "why": "bad_input", "text": ""})
        return out
    for n, raw in enumerate(text.splitlines(), 1):
        line = " ".join(raw.split())
        if not line or line.startswith("#"):
            continue
        reject = lambda why: out.rejected.append({"line": n, "why": why, "text": line[:80]})      # noqa: E731
        match = next(((kind, m) for kind, rx in RULES if (m := rx.fullmatch(line))), None)
        if match is None:
            reject("never_by_text" if NEVER.search(line) else "not_a_known_sentence")
            continue
        kind, m = match
        if kind == "label":
            if any(part.strip(" .	") == "" and part != "" or part.strip() == ".." for part in m.group(1).replace("\\", "/").split("/")) or ".." in m.group(1).replace("\\", "/").split("/"):
                reject("not_a_known_sentence")                     # a label path cannot climb out of its folder
                continue
            out.labels[m.group(1).replace("\\", "/").lower().strip()] = m.group(2)
            if m.group(2) == "normal":
                out.wider.append({"id": f"label:{m.group(1).strip().lower()}", "what": f"data under '{m.group(1).strip()}' is treated as normal (less protected)"})
            continue
        dept = m.group(1)
        if dept not in known_departments:
            reject("unknown_department")
            continue
        dp = out.departments.setdefault(dept, {"tools": [], "allowed_clis": [], "runbook_level": "L0", "provider": "any"})
        if kind == "tool":
            if m.group(2) not in known_tools:
                reject("unknown_tool")
            elif m.group(2) not in dp["tools"]:
                dp["tools"].append(m.group(2))
                if m.group(2) not in DEFAULT_TOOLS:
                    out.wider.append({"id": f"{dept}:tool:{m.group(2)}", "what": f"{dept} may use the tool {m.group(2)}"})
        elif kind == "cli":
            if m.group(2) not in known_clis:
                reject("unknown_cli")
            elif m.group(2) not in dp["allowed_clis"]:
                dp["allowed_clis"].append(m.group(2))
                out.wider.append({"id": f"{dept}:cli:{m.group(2)}", "what": f"{dept} may use the outside CLI {m.group(2)} (its data leaves this computer)"})
        elif kind == "level":
            dp["runbook_level"] = m.group(2)
            if m.group(2) != "L0":
                out.wider.append({"id": f"{dept}:level:{m.group(2)}", "what": f"{dept} runbook level {m.group(2)}" + (" (always needs a person to approve)" if m.group(2) == "L2" else "")})
        else:
            dp["provider"] = m.group(2)
            if m.group(2) == "cloud":
                out.wider.append({"id": f"{dept}:model:cloud", "what": f"{dept} may send its data to a cloud model"})
    return out


def to_policy(compiled: Compiled, confirmed: set[str]) -> dict:
    """The `policy.yaml` structure.  Anything wider than the default that was not confirmed one by one is left out."""
    wide = {w["id"] for w in compiled.wider}
    skip = wide - set(confirmed)
    result: dict = {"departments": {}, "labels": {}}
    for dept, dp in compiled.departments.items():
        result["departments"][dept] = {
            "tools": [t for t in dp["tools"] if f"{dept}:tool:{t}" not in skip],
            "allowed_clis": [c for c in dp["allowed_clis"] if f"{dept}:cli:{c}" not in skip],
            "runbook_level": dp["runbook_level"] if f"{dept}:level:{dp['runbook_level']}" not in skip else "L0",
            "provider": dp["provider"] if f"{dept}:model:{dp['provider']}" not in skip else "any"}
    for path, label in compiled.labels.items():
        if f"label:{path}" not in skip:
            result["labels"][path] = label
    return result


def validate(policy: object) -> dict:
    """The schema of the compiled policy.  A value outside it is refused: lists must be lists of names, departments an object, levels and providers from the lists."""
    if not isinstance(policy, dict) or set(policy) - {"departments", "labels"}:
        raise ValueError("policy_bad")
    depts, labels = policy.get("departments", {}), policy.get("labels", {})
    if not isinstance(depts, dict) or not isinstance(labels, dict):
        raise ValueError("policy_bad")
    for dept, dp in depts.items():
        if not isinstance(dept, str) or not isinstance(dp, dict) or set(dp) != {"tools", "allowed_clis", "runbook_level", "provider"} or dp["runbook_level"] not in LEVELS or dp["provider"] not in PROVIDERS:
            raise ValueError("policy_bad")
        for key in ("tools", "allowed_clis"):
            if not isinstance(dp[key], list) or not all(isinstance(x, str) and x for x in dp[key]):
                raise ValueError("policy_bad")
    for path, label in labels.items():
        if not isinstance(path, str) or any(part.strip() == ".." or (part != "" and not part.strip(" .")) for part in path.replace("\\", "/").split("/")) or label not in ("sensitive", "normal"):
            raise ValueError("policy_bad")
    return policy


def limit_to_policy(draft: dict, policy: dict, dept: str) -> dict:
    """What an AI drafter proposes is cut to what the written policy already gives that department: it can narrow, it can never add."""
    allowed = (policy.get("departments") or {}).get(dept, {"tools": [], "allowed_clis": [], "runbook_level": "L0", "provider": "any"})
    levels = {"L0": 0, "L1": 1, "L2": 2}
    return {"tools": [t for t in draft.get("tools", []) if t in allowed["tools"]], "allowed_clis": [c for c in draft.get("allowed_clis", []) if c in allowed["allowed_clis"]],
            "runbook_level": draft["runbook_level"] if levels.get(draft.get("runbook_level"), 99) <= levels[allowed["runbook_level"]] else allowed["runbook_level"],
            "provider": draft["provider"] if draft.get("provider") == allowed["provider"] or draft.get("provider") == "local" else allowed["provider"]}
