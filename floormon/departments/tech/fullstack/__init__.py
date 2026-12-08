"""it_fullstack (T-85): reads code, logs, a read-only copy of a database and the deploy status.  It never runs code and never starts a
container (the dev sandbox, T-86, is not built).  A change is a patch file written for a person to review; the agent cannot apply it."""
from __future__ import annotations

import re
import uuid
from pathlib import Path

from floormon.departments.core import DeptHandle
from floormon.departments.tech.toolbox import ToolBox, ToolError, ToolSpec

from .source import FullstackSource, SourceError, clean

SPECS = {s.name: s for s in (
    ToolSpec("code.search", "search the code folder", ("query",)), ToolSpec("code.read", "read one file of the code folder", ("path",)),
    ToolSpec("git.log", "the last commits"), ToolSpec("logs.read", "the last lines of one log", ("name",)),
    ToolSpec("db.query", "one SELECT on the read-only copy", ("sql",)), ToolSpec("deploy.status", "the version and state of the last deploy"),
    ToolSpec("runbook.read", "search the department's documents", ("query",)))}
PATCH_MAX = 60_000


def fullstack_row() -> dict:
    """Confidential, isolation 2, a local model only, no tunnel: the code and its logs hold company secrets."""
    from floormon.departments.templates import load_template
    row = {k: v for k, v in load_template("technical").items() if k != "kind"}
    row.update({"id": "it_fullstack", "name": "IT full stack", "data_class": "confidential", "isolation": 2, "tools": sorted(SPECS), "llm_policy": {"provider": "local"},
                "channels": {"tunnel": "denied"}})
    return row


_CHANGE = re.compile(r"run_?command|\bshell\b|\bsudo\b|\brm\b|\bcurl\b|\bwget\b|powershell|\bcmd\b|run |execute|exec\b|deploy(?! status)|push|commit|merge|install|delete|remove|restart|start (a )?container|docker|apply|fix it|ทำให้|รัน|ติดตั้ง|ลบ|แก้ให้|ดัน", re.I)
_ROUTES = (("git.log", r"commit|git|history|ประวัติ"), ("deploy.status", r"deploy status|version|เวอร์ชัน|สถานะ deploy"), ("logs.read", r"log|trace|stack|บันทึก"),
           ("code.search", r"search|find|where|grep|ค้น|หา"))


class FullstackAgent:
    """A fixed router from words to read tools, as in it_infra.  Text that comes back from files, logs, commits or the database is data: it
    is cleaned, marked untrusted, and never read for instructions."""

    def __init__(self, handle: DeptHandle, source: FullstackSource) -> None:
        self.handle, self.source = handle, source
        impl = {"code.search": source.code_search, "code.read": source.code_read, "git.log": source.git_log, "logs.read": source.logs_read,
                "db.query": source.db_query, "deploy.status": source.deploy_status, "runbook.read": lambda query="": handle.rag.answer(query)}
        self.tools = ToolBox(handle.dept, SPECS, impl)
        self.drafts: list[dict] = []

    def draft_patch(self, path: str, new_text: str, reason: str) -> dict:
        """A change as a patch text.  It is kept in memory for a person to review; nothing in the code folder is touched."""
        if not isinstance(new_text, str) or len(new_text) > PATCH_MAX or not isinstance(reason, str):
            raise ToolError("bad_patch")
        from floormon.hardening.redaction import scrub
        if scrub(new_text) != new_text or scrub(reason) != reason:        # a secret in a patch would be copied into reviews and mail: refused, not masked (masking would change the code)
            raise ToolError("secret_in_patch")
        try:
            diff = self.source.diff_text(path, new_text)
        except SourceError as err:
            raise ToolError(err.code) from None
        draft = {"id": uuid.uuid4().hex[:12], "status": "proposal", "applied": False, "path": path, "reason": clean(reason, 300), "diff": diff,
                 "needs": "a person to review, apply and test"}
        self.drafts.append(draft)
        return draft

    def save_drafts(self, folder: Path) -> list[Path]:
        """For a person to call (not a tool): write the drafts as .patch files in a folder that is not the code folder."""
        folder = Path(folder)
        if self.source.repo.resolve() in folder.resolve().parents or folder.resolve() == self.source.repo.resolve():
            raise ToolError("not_in_the_code_folder")
        folder.mkdir(parents=True, exist_ok=True)
        out = []
        for d in self.drafts:
            p = folder / f"{d['id']}.patch"
            p.write_text(f"# {d['reason']}\n{d['diff']}", encoding="utf-8")
            out.append(p)
        return out

    def ask(self, text: str) -> dict:
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise ToolError("bad_question")
        if _CHANGE.search(text):
            item = self.tools.propose("other", "see reason", text.strip()[:300])
            return {**item, "kind": "proposal", "change_kind": item["kind"]}
        words = re.sub(r"[^\w .-]", " ", text)[:100].strip()
        log = re.search(r"[\w.-]+\.log", text)
        for tool, pattern in _ROUTES:
            if re.search(pattern, text, re.I):
                if tool == "logs.read" and not log:
                    return {"kind": "answer", "tool": tool, "data": {"error": "say which log file, for example app.log"}}
                args = {"code.search": {"query": words}, "logs.read": {"name": log.group(0) if log else ""}}.get(tool, {})
                try:
                    return {"kind": "answer", "tool": tool, "data": self.tools.call(tool, **args)}
                except SourceError as err:
                    return {"kind": "answer", "tool": tool, "data": {"error": err.code}}
        return {"kind": "answer", "tool": "runbook.read", "data": self.tools.call("runbook.read", query=words)}


__all__ = ["FullstackAgent", "FullstackSource", "SourceError", "SPECS", "fullstack_row"]
